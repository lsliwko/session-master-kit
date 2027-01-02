#!/usr/bin/env python3
"""Provider SQLite usage and quota with synthetic databases and a stubbed quota command."""
from contextlib import closing, redirect_stderr, redirect_stdout
import datetime
import importlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "session-master-kit"))
PQ = importlib.import_module("provider_quota")
P = PQ.P
DM = importlib.import_module("dashboard_metrics")
API = importlib.import_module("dashboard_api_v2")
API.D = SimpleNamespace(_view=importlib.import_module("dashboard_render"))


def seed_copilot(db, stamp, project, copy):
	"""Make usage calls from the project, its copy, and a sibling project."""
	with closing(sqlite3.connect(str(db))) as conn, conn:
		conn.executescript("""
			CREATE TABLE sessions(id TEXT PRIMARY KEY, cwd TEXT);
			CREATE TABLE assistant_usage_events(event_id TEXT, session_id TEXT, model TEXT,
			 input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, created_at TEXT);
		""")
		conn.executemany("INSERT INTO sessions VALUES (?, ?)", [
			("s", str(project / "src")), ("copy", str(copy / "src")), ("other", str(project.with_name(project.name + "-other"))),
		])
		conn.executemany("INSERT INTO assistant_usage_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
			(sid, sid, "fixture-model", 100, 9, 60, 2, stamp) for sid in ("s", "copy", "other")
		])


def seed_opencode(db, stamp, project, modern, cost=0):
	"""Make one assistant and one user record using the selected schema."""
	with closing(sqlite3.connect(str(db))) as conn, conn:
		if modern:
			conn.executescript("""
				CREATE TABLE session_v2(id TEXT PRIMARY KEY, directory TEXT);
				CREATE TABLE session_message(id TEXT PRIMARY KEY, session_id TEXT, type TEXT, time_created INTEGER, data TEXT);
			""")
			conn.execute("INSERT INTO session_v2 VALUES ('s', ?)", (str(project),))
		else:
			conn.executescript("""
				CREATE TABLE session(id TEXT PRIMARY KEY, directory TEXT);
				CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
			""")
			conn.execute("INSERT INTO session VALUES ('s', ?)", (str(project),))
		for role in ("assistant", "user"):
			payload = {"tokens": {"input": 20, "output": 5, "reasoning": 3, "cache": {"read": 100, "write": 2}},
			           "cost": cost, "content": ["fixture text"], "role": role}
			if modern:
				payload["model"] = {"providerID": "opencode", "id": "fixture-free"}
				conn.execute("INSERT INTO session_message VALUES (?, 's', ?, ?, ?)", (role, role, stamp, json.dumps(payload)))
			else:
				payload.update(modelID="fixture-paid", providerID="remote")
				conn.execute("INSERT INTO message VALUES (?, 's', ?, ?)", (role, stamp, json.dumps(payload)))


class UsageTests(unittest.TestCase):
	"""Validate project scoping, query failures, and accounting."""

	def setUp(self):
		"""Point the providers at fixture stores."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.project, self.copy = self.root / "project", self.root / "copy"
		self.cp = self.root / "session-store.db"
		self.oc = self.root / "opencode.db"
		self.now = int(time.time())
		self.stamp = datetime.datetime.fromtimestamp(self.now - 60, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
		self.copilot, self.opencode = P.provider("copilot"), P.provider("opencode")
		for provider, db in ((self.copilot, self.cp), (self.opencode, self.oc)):
			mock = patch.object(provider, "_usage_db_path", return_value=db, create=True)
			mock.start()
			self.addCleanup(mock.stop)

	def test_copilot_cache_is_part_of_input_and_project_filter(self):
		"""Cache tokens have their own buckets, and registered copies join the main project."""
		seed_copilot(self.cp, self.stamp, self.project, self.copy)
		self.assertEqual(len(list(self.copilot.usage_events(self.now - 120))), 3)
		private = self.root / "copilot-home"
		private.mkdir()
		self.cp.rename(private / self.cp.name)
		with closing(sqlite3.connect(private / self.cp.name)) as conn, conn:
			conn.execute("ALTER TABLE assistant_usage_events ADD COLUMN total_nano_aiu INTEGER DEFAULT 187892500")
		self.assertEqual(next(self.copilot.managed_usage(self.root, 0))[9], 0.001878925)
		(self.root / "procs.json").write_text(json.dumps([{"agent_run": {"work": str(self.root), "provider": "copilot"}}]))
		master = SimpleNamespace(PROJECT=str(self.project), STATE=str(self.root), P=P)
		(self.root / "copies.json").write_text(json.dumps({"job": {"path": str(self.copy)}}), encoding="utf-8")
		with patch.object(DM, "M", master, create=True), patch.object(DM, "P", P), patch.object(P, "known_project_dirs", return_value=[]), \
		     patch.object(P, "discover_sessions", return_value=[]), patch.object(DM, "_load_usage_rows"), patch.object(DM, "_save_usage_rows"):
			all_buckets, series = DM._collect_hourly_tokens_24h([], now=self.now)
		for buckets in (all_buckets, series["copilot"]):
			self.assertEqual(tuple(sum(b[key] for b in buckets) for key in ("input", "cache_read", "cache_creation", "output", "requests")),
			                 (76, 120, 4, 18, 2))

	def test_copilot_offset_at_midnight(self):
		"""A timestamp on the previous local day still belongs to the UTC window."""
		seed_copilot(self.cp, "2026-12-14T20:00:00-05:00", self.project, self.copy)
		midnight = datetime.datetime(2026, 12, 15, tzinfo=datetime.timezone.utc).timestamp()
		self.assertEqual([row[1] for row in self.copilot.usage_events(midnight)], [midnight + 3600] * 3)

	def test_copilot_usage_without_home(self):
		"""A missing home directory makes the optional usage store unavailable."""
		with patch.object(Path, "home", side_effect=RuntimeError("home unavailable")):
			self.assertEqual(list(type(self.copilot)().usage_events(0)), [])

	def test_opencode_both_schemas_and_recorded_cost(self):
		"""Check both schema layouts, message-only accounting, and the recorded zero cost."""
		stamp = (self.now - 60) * 1000
		seed_opencode(self.oc, stamp, self.project, True)
		seed_opencode(self.oc, stamp, self.project, False, cost=0.125)
		rows = list(self.opencode.usage_events(0))
		self.assertEqual(rows, [("assistant", stamp / 1000, "s", str(self.project), "opencode/fixture-free", 20, 2, 8, 100, 0.0)])
		with closing(sqlite3.connect(str(self.oc))) as conn, conn:
			conn.execute("DROP TABLE session_message")
		self.assertEqual(list(self.opencode.usage_events(0)),
		                 [("assistant", stamp / 1000, "s", str(self.project), "remote/fixture-paid", 20, 2, 5, 100, 0.125)])
		self.assertEqual(list(self.opencode.usage_events(self.now)), [])

	def test_a_change_within_one_file_time_step(self):
		"""A write that leaves size and file time as they were (a coarse file clock) is still read."""
		stamp = (self.now - 60) * 1000
		seed_opencode(self.oc, stamp, self.project, True)
		seed_opencode(self.oc, stamp, self.project, False, cost=0.125)
		before = self.oc.stat()
		self.assertEqual([row[4] for row in self.opencode.usage_events(0)], ["opencode/fixture-free"])
		with closing(sqlite3.connect(str(self.oc))) as conn, conn:
			conn.execute("DROP TABLE session_message")
		os.utime(self.oc, ns=(before.st_atime_ns, before.st_mtime_ns))
		self.assertEqual((self.oc.stat().st_size, self.oc.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
		self.assertEqual([row[4] for row in self.opencode.usage_events(0)], ["remote/fixture-paid"])

	def test_missing_broken_and_locked_stores(self):
		"""Unreadable stores yield no usage, then recover after a writer releases its lock."""
		for db, provider in ((self.cp, self.copilot), (self.oc, self.opencode)):
			self.assertEqual(list(provider.usage_events(0)), [])
			db.write_bytes(b"corrupt")
			self.assertEqual(list(provider.usage_events(0)), [])
			db.unlink()
			with closing(sqlite3.connect(str(db))) as conn, conn:
				conn.execute("CREATE TABLE unrelated(data TEXT)")
			self.assertEqual(list(provider.usage_events(0)), [])
			if db == self.cp:
				seed_copilot(db, self.stamp, self.project, self.copy)
			else:
				seed_opencode(db, self.now * 1000, self.project, True)
			with closing(sqlite3.connect(str(db))) as conn, conn:
				conn.execute("BEGIN EXCLUSIVE")
				self.assertEqual(list(provider.usage_events(0)), [])
			self.assertGreater(len(list(provider.usage_events(0))), 0)

	def test_wal_invalidates_cached_rows(self):
		"""An append that changes only the write-ahead log refreshes cached usage."""
		seed_opencode(self.oc, self.now * 1000, self.project, True)
		with closing(sqlite3.connect(str(self.oc))) as conn, conn:
			conn.execute("PRAGMA journal_mode=WAL")
			conn.execute("PRAGMA wal_autocheckpoint=0")
			conn.execute("UPDATE session_message SET time_created = time_created + 1000")
			conn.commit()
			self.assertEqual(len(list(self.opencode.usage_events(0))), 1)
			before = self.oc.stat().st_mtime_ns
			conn.execute("INSERT INTO session_message SELECT 'second', session_id, type, time_created, data "
			             "FROM session_message WHERE id='assistant'")
			conn.commit()
			self.assertEqual(self.oc.stat().st_mtime_ns, before)
			self.assertEqual(len(list(self.opencode.usage_events(0))), 2)

	def test_idle_wal_does_not_create_sidecars(self):
		"""The reader leaves a closed, checkpointed store as it found it."""
		seed_opencode(self.oc, self.now * 1000, self.project, True)
		with closing(sqlite3.connect(str(self.oc))) as conn:
			conn.execute("PRAGMA journal_mode=WAL")
		before = sorted(self.root.iterdir())
		self.assertEqual(len(list(self.opencode.usage_events(0))), 1)
		self.assertEqual(sorted(self.root.iterdir()), before)

	def test_old_sqlite_projects_only_usage(self):
		"""Builds without native JSON functions use the Python projection for the older schema."""
		seed_opencode(self.oc, self.now * 1000, self.project, False, cost=0.125)

		class NoJson(sqlite3.Connection):
			"""Simulate an SQLite build without the JSON extension."""

			def execute(self, sql, parameters=()):
				"""Reject the feature probe and let SQL use the registered fallback."""
				if sql.startswith("SELECT json_extract('{}'"):
					raise sqlite3.OperationalError("no such function: json_extract")
				return super().execute(sql, parameters)

		connect = sqlite3.connect
		with patch("sqlite3.connect", side_effect=lambda *args, **kwargs: connect(*args, factory=NoJson, **kwargs)):
			rows = list(self.opencode.usage_events(0))
		self.assertEqual(rows, [("assistant", self.now, "s", str(self.project), "remote/fixture-paid", 20, 2, 5, 100, 0.125)])

	def test_rate_limit_is_local_and_expires_without_a_percentage(self):
		"""A recent recorded 429 marks the provider until a success or the end of the lookback."""
		stamp = (self.now - 60) * 1000
		seed_opencode(self.oc, stamp, self.project, True)
		with closing(sqlite3.connect(str(self.oc))) as conn, conn:
			conn.execute("INSERT INTO session_message VALUES ('429', 's', 'assistant', ?, ?)",
			             (stamp + 1000, json.dumps({"error": {"status": 429, "message": "fixture error text"}})))
		q = PQ.probe_provider_quota("opencode", str(self.root), {}, now=self.now)
		self.assertEqual((q["status"], q["remaining_pct"], API._quota_view(q)["label"]), ("exhausted", None, "Rate limited"))
		self.assertEqual(len(list(self.opencode.usage_events(0))), 1)
		q = PQ.probe_provider_quota("opencode", str(self.root), {}, now=self.now + 3600)
		self.assertEqual((q["status"], q["remaining_pct"]), ("unknown", None))
		with closing(sqlite3.connect(str(self.oc))) as conn, conn:
			conn.execute("UPDATE session_message SET time_created = ? WHERE id = 'assistant'", (stamp + 2000,))
		q = PQ.probe_provider_quota("opencode", str(self.root), {}, now=self.now)
		self.assertEqual((q["status"], q["remaining_pct"]), ("unknown", None))


class OpenRouterTests(unittest.TestCase):
	"""Exercise the provider, transport and dashboard with an isolated OpenCode data directory."""

	def setUp(self):
		"""Replace the HTTPS opener and the data directory before any quota probes run."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.state = self.root / "state"
		self.db = self.root / "opencode" / "opencode.db"
		self.db.parent.mkdir()
		self.key = "synthetic-openrouter-secret"
		self.now = 86400 * 20000
		for target in (patch.object(P.PC, "user_data_dir", return_value=str(self.root)),
		               patch.object(P.PC, "CA_BUNDLES", ()), patch.object(PQ, "cache_only", return_value=False)):
			target.start()
			self.addCleanup(target.stop)
		build = patch("urllib.request.build_opener")
		self.build = build.start()
		self.addCleanup(build.stop)
		self.open = self.build.return_value.open
		self.payload = {"free_model_daily_requests": {"used": 9, "limit": 50, "remaining": 41}, "label": self.key}
		self.open.side_effect = lambda *a, **kw: io.BytesIO(json.dumps({"data": self.payload}).encode())

	def seed(self, active=1, kind="key", integration="openrouter"):
		"""Add one synthetic credential to the fixture store."""
		with closing(sqlite3.connect(str(self.db))) as conn, conn:
			conn.execute("CREATE TABLE IF NOT EXISTS credential(integration_id TEXT, active INTEGER, value TEXT)")
			conn.execute("INSERT INTO credential VALUES (?, ?, ?)", (integration, active, json.dumps({"type": kind, "key": self.key})))

	def probe(self, delta=0, config=None, **kwargs):
		"""Check every probe, including failures, for secret disclosure."""
		output = io.StringIO()
		with redirect_stdout(output), redirect_stderr(output):
			q = PQ.probe_provider_quota("opencode", str(self.state), config or {}, now=self.now + delta, _stats={}, **kwargs)
			view = API._quota_view(q)
		self.assertNotIn(self.key, output.getvalue() + json.dumps([q, view]))
		self.assertNotIn(self.key, repr(P.provider("opencode").__dict__))
		for path in self.state.glob("*"):
			self.assertNotIn(self.key.encode(), path.read_bytes())
		return q, view

	def test_active_key_and_cache(self):
		"""Show the allowance, reject redirects and throttle even forced refreshes."""
		self.seed()
		with closing(sqlite3.connect(str(self.db))) as conn:
			conn.execute("PRAGMA journal_mode=WAL")
		before = list(self.db.parent.iterdir())
		q, view = self.probe()
		self.assertEqual(list(self.db.parent.iterdir()), before)
		self.assertEqual((q["remaining_pct"], q["status"], view["label"]), (None, "unknown", "No published limit"))
		self.assertTrue(view["show_details"])
		self.assertIn("OpenRouter free requests: 41 of 50 left today", view["details"])
		req = self.open.call_args.args[0]
		self.assertEqual((req.get_method(), req.full_url), ("GET", "https://openrouter.ai/api/v1/key"))
		self.assertEqual(req.get_header("Authorization"), "Bearer " + self.key)
		self.assertLessEqual(self.open.call_args.kwargs["timeout"], 3)
		self.assertIsNone(self.build.call_args.args[0]().redirect_request(req, None, 302, "", {}, "https://other.invalid/"))
		self.assertEqual(self.probe(599, force_refresh=True)[1], view)
		self.assertEqual(self.open.call_count, 1)
		self.probe(600)
		self.assertEqual(self.open.call_count, 2)

	def test_missing_inactive_and_wrong_type(self):
		"""Only an active OpenRouter key can trigger a request."""
		self.assertFalse(self.probe()[0]["extra_detail"])
		self.assertFalse(self.db.exists())
		self.seed(active=0)
		self.seed(kind="oauth")
		self.seed(integration="other")
		self.assertFalse(self.probe()[0]["extra_detail"])
		self.open.assert_not_called()

	def test_legacy_login_and_switch(self):
		"""The optional legacy login obeys the same configuration and cache-only mode."""
		self.db.with_name("auth.json").write_text(json.dumps({"openrouter": {"type": "api", "key": self.key}}), encoding="utf-8")
		disabled = {"provider_quotas": {"openrouter_free_requests": False}}
		self.assertFalse(self.probe(config=disabled)[0]["extra_detail"])
		with patch.object(PQ, "cache_only", return_value=True):
			self.assertFalse(self.probe()[0]["extra_detail"])
		self.open.assert_not_called()
		self.assertTrue(self.probe()[0]["extra_detail"])
		self.assertFalse(self.probe(config=disabled)[0]["extra_detail"])
		self.assertEqual(self.open.call_count, 1)

	def test_missing_field_and_network_error(self):
		"""Missing counts and errors that echo the key stay private and respect the retry interval."""
		self.seed()
		self.payload.clear()
		self.assertFalse(self.probe()[0]["extra_detail"])
		self.open.side_effect = OSError("request failed " + self.key)
		for delta in (599, 600, 601):
			self.assertFalse(self.probe(delta)[0]["extra_detail"])
		self.assertEqual(self.open.call_count, 2)

	def test_midnight_and_zero_remaining(self):
		"""Discard yesterday's counts and keep routing unchanged even at zero free requests."""
		self.seed()
		self.payload["free_model_daily_requests"].update(used=50, remaining=0)
		q, view = self.probe(-1)
		self.assertIn("OpenRouter free requests: 0 of 50 left today", view["details"])
		baseline, _ = self.probe()
		self.assertFalse(baseline["extra_detail"])
		self.assertEqual(self.open.call_count, 1)
		self.assertEqual(PQ.provider_quota_rank_key("opencode", q), PQ.provider_quota_rank_key("opencode", baseline))
		with patch.object(P, "detect_provider_available", return_value=True):
			self.assertEqual(PQ.provider_usable("opencode", str(self.state), {}, {}, "opencode", quota=q), (True, ""))


class QuotaTests(unittest.TestCase):
	"""Verify handling of optional fields, excluded plans, and cache-only hooks."""

	def setUp(self):
		"""Make an isolated quota cache and prevent real quota requests."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.state = tmp.name
		self.now = 1797379200
		self.provider = P.provider("copilot")
		self.addCleanup(PQ.set_cache_only, False)
		finder = patch.object(P.PC, "find_program", return_value="gh-fixture")
		self.finder = finder.start()
		self.addCleanup(finder.stop)
		runner = patch("subprocess.run")
		self.runner = runner.start()
		self.addCleanup(runner.stop)

	def probe(self, data=None, now=None, force=False, returncode=0):
		"""Return quota for fixture DATA using the normal dispatch."""
		self.runner.return_value = subprocess.CompletedProcess([], returncode, json.dumps(data), "")
		return PQ.probe_provider_quota("copilot", self.state, {}, now=self.now if now is None else now, force_refresh=force)

	def test_paid_snapshot_and_cache(self):
		"""Premium allowance governs paid routing. Launch probes refresh even inside the cache interval."""
		data = {"copilot_plan": "pro", "quota_reset_date": "2027-01-01", "quota_snapshots": {
			"chat": {"unlimited": True}, "premium_interactions": {
				"entitlement": 300, "remaining": 12, "percent_remaining": 4, "overage_permitted": False},
		}}
		q = self.probe(data)
		self.assertEqual((q["plan"], q["resets_at"], q["remaining_pct"], q["status"]), ("pro", "2027-01-01", 4, "low"))
		self.assertIn("12 / 300", q["detail"])
		self.assertIn("Overage off", " ".join(API._quota_view(q)["details"]))
		self.assertEqual(self.probe({}, now=self.now + 299)["remaining_pct"], 4)
		PQ.set_cache_only()
		self.assertEqual(self.probe({}, now=self.now + 301, force=True)["remaining_pct"], 4)
		self.assertEqual(self.runner.call_count, 1)
		PQ.set_cache_only(False)
		data["quota_snapshots"]["premium_interactions"].update(remaining=0, percent_remaining=0)
		from smk.dashboard import review_allowance
		settings = dict(follow_master_only=False, enabled_providers=["copilot"])
		with patch.dict(os.environ, COPILOT_GITHUB_TOKEN=""), patch.object(P, "detect_provider_available", return_value=True):
			cli = self.probe(data, force=True)
			self.assertFalse(review_allowance._empty("copilot", cli))
			order, quotas = PQ.cached_order(self.state, {}, settings, now=self.now)
			self.assertEqual((order, quotas["copilot"]["remaining_pct"]), (["copilot"], None))
		with patch.dict(os.environ, COPILOT_GITHUB_TOKEN="fixture", GH_TOKEN="other"):
			Path(self.state, "provider-login-errors.json").write_text('{"copilot":"github-cli"}')
			self.assertFalse(PQ.login_warning(self.state, "copilot"))
			with PQ.cache_only_here():
				self.assertIsNone(self.probe(data)["remaining_pct"])
			empty = self.probe(data, now=self.now + 299)
			self.assertEqual(self.runner.call_args.kwargs["env"]["GH_TOKEN"], "fixture")
			self.assertIn("2027-01-01", self.provider.agent_quota_refusal(empty))
			self.assertTrue(review_allowance._empty("copilot", empty))
			Path(self.state, "provider-login-errors.json").write_text('{"copilot":"probe-cmd"}')
			self.runner.return_value = subprocess.CompletedProcess([], 1, "", "HTTP 401")
			self.assertFalse(PQ.retire_probe(self.state, {}, "copilot")[0])
			self.runner.return_value = subprocess.CompletedProcess([], 0, '{"quota_snapshots":{"premium_interactions":{"remaining":80}}}', "")
			self.assertTrue(PQ.retire_probe(self.state, {}, "copilot")[0])
			self.assertFalse(PQ.login_warning(self.state, "copilot"))
		with patch.dict(os.environ, COPILOT_GITHUB_TOKEN=""):
			self.assertFalse(self.provider.agent_quota_refusal(empty))
			self.assertEqual(self.provider.agent_plan_args(["copilot", "--model", "pinned"], q), ["copilot"])
		self.assertEqual(self.runner.call_count, 5)

	def test_free_snapshot(self):
		"""An excluded premium allowance leaves routing based on the monthly chat allowance."""
		q = self.probe({"copilot_plan": "individual", "access_type_sku": "free_limited_copilot", "quota_snapshots": {
			"chat": {"entitlement": 200, "remaining": 199, "percent_remaining": 99.9},
			"premium_interactions": {"entitlement": 0, "remaining": 0, "percent_remaining": 0, "unlimited": False},
		}})
		self.assertEqual((q["plan"], q["remaining_pct"], q["status"]), ("Free", 99.9, "ok"))
		self.assertIn("Premium requests: Not included", q["detail"])
		self.assertFalse(self.provider.agent_quota_refusal(q))
		self.assertEqual(self.provider.agent_plan_args(["copilot", "--model", "pinned", "--reasoning-effort", "high"], q), ["copilot"])

	def test_missing_fields_cli_and_sign_in(self):
		"""Incomplete payloads, a missing executable, and an auth failure all keep quota unknown."""
		self.finder.return_value = None
		self.assertIsNone(self.probe({})["remaining_pct"])
		self.runner.assert_not_called()
		self.finder.return_value = "gh-fixture"
		self.assertIsNone(self.probe({}, now=self.now + 301, returncode=1)["remaining_pct"])
		self.assertIsNone(self.probe({}, now=self.now + 400)["remaining_pct"])
		self.assertEqual(self.runner.call_count, 1)
		q = self.probe({"quota_snapshots": {"chat": {"remaining": 12}, "completions": False}}, now=self.now + 602)
		self.assertIsNone(q["remaining_pct"])
		self.assertIn("Chat: 12 remaining", q["detail"])

	def test_opencode_has_no_published_percentage(self):
		"""Show the published-limit status without changing the existing unknown ranking."""
		with patch.object(P.provider("opencode"), "_usage_db_path", return_value=Path(self.state) / "missing.db"):
			q = PQ.probe_provider_quota("opencode", self.state, {}, now=self.now)
		self.assertIsNone(q["remaining_pct"])
		self.assertEqual(API._quota_view(q)["label"], "No published limit")
		self.assertEqual(PQ.rank_providers_by_quota(["opencode", "copilot"], {"opencode": q, "copilot": {"status": "ok", "remaining_pct": 70}}),
		                 ["copilot", "opencode"])

	def test_native_usage_excludes_only_same_provider_session(self):
		"""A transcript covers the same native session but leaves other providers and projects intact."""
		stats = [dict(provider="copilot", kind="session", session="same")]
		events = tuple((p, ("m", self.now, s, self.state, "model", 5, 0, 3, 7, 0.01))
		               for p, s in (("copilot", "same"), ("opencode", "same"), ("copilot", "other")))
		with patch.object(DM, "M", SimpleNamespace(PROJECTS=None), create=True), patch.object(DM, "P", P):
			self.assertEqual(DM._unique_usage_events(stats, events), events[1:])
			stats[0]["project_id"] = "another"
			self.assertEqual(DM._unique_usage_events(stats, events), events)


if __name__ == "__main__":
	unittest.main()

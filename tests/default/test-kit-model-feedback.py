"""Offline integration checks for quota routing, verdicts and maintenance."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


def _kit_loader():
	"""Load the kit bootstrap without modifying the import path."""
	path = Path(tkit.kit_path("kit_loader", root=ROOT))
	return tkit.kit_loader(path)


class Feedback(unittest.TestCase):
	"""Use a clean project, local snapshots and no provider processes."""

	def setUp(self):
		"""Install an isolated kit with a configured Codex model and two enabled providers."""
		modules = patch.dict(sys.modules)
		modules.start()
		self.addCleanup(modules.stop)
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name).resolve()
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, tkit.kit_dir(root=ROOT), skip=(".state", "plugins", "briefs", "__pycache__", ))
		self.state = self.root / "state"
		self.state.mkdir()
		self.docs = self.root / "docs"
		(self.docs / "agent-status").mkdir(parents=True)
		self.codex = self.root / ".codex"
		self.codex.mkdir()
		(self.root / ".claude").mkdir()
		(self.codex / "config.toml").write_text('model = "gpt-test" # root\n[profiles.other]\nmodel="other"\n')
		self.env = dict(os.environ, HOME=str(self.root), MASTER_TEST_LOAD="1", USERPROFILE=str(self.root), CODEX_HOME=str(self.codex),
		                SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state),
		                MASTER_LEDGER_FILE=str(self.docs / "ledger.jsonl"),
		                SESSION_MASTER_PROVIDER="claude", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
		                CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_PLUGINS="1")
		self.settings = dict(follow_master_only=False, enabled_providers=["claude", "gpt"])
		(self.state / "general-settings.json").write_text(json.dumps(self.settings))
		self.ledger = self.docs / "ledger.jsonl"
		self.notes = self.docs / "master-improvement-ledger.jsonl"
		self.quota(45, 90)

	def quota(self, claude, gpt, reset=None):
		"""Set two local snapshots."""
		(self.state / "provider-quotas.json").write_text(json.dumps(dict(
			claude=dict(remaining_pct=claude), gpt=dict(remaining_pct=gpt, resets_epoch=reset))))

	def cmd(self, *args, fails=False):
		"""Run master.py and assert success or expected refusal."""
		p = subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), *args], cwd=self.root,
		                   capture_output=True, text=True, env=self.env, timeout=150)
		self.assertEqual(p.returncode != 0, fails, p.stdout + p.stderr)
		return p.stdout + p.stderr

	def seed(self, model, *results):
		"""Append historical rows including old unjudged records."""
		rows = []
		for i, result in enumerate(results):
			row = dict(agent=str(i), model=model, kind="code", tokens=i*100, seconds=i*10)
			if result:
				row["result"] = result
			rows.append(row)
		lf.add_runs(self.ledger, rows)

	def test_brief(self):
		"""Highest known quota wins until enough judgements exist. Explicit choices and premium gates stay effective."""
		def brief(job, *args, **kwargs):
			"""Request an ordinary code brief."""
			return self.cmd("brief", job, "--no-register", "--kind", "code", *args, **kwargs)
		self.assertIn("90% remaining", brief("first"))
		self.assertIn("MODEL: gpt-test", (self.kit / "briefs/first.md").read_text())
		brief("pinned", "--provider", "claude")
		self.assertIn("MODEL: sonnet", (self.kit / "briefs/pinned.md").read_text())
		self.seed("sonnet", "good", "good", None)
		self.assertIn("too few runs", brief("second"))
		self.seed("sonnet", "good")
		self.seed("gpt-test", "bad", "bad", "fixed")
		self.assertIn("recommend claude / sonnet", brief("third"))
		self.quota(0, 85)
		self.assertIn("recommend gpt", brief("fourth"))
		self.quota(0, 0)
		self.assertIn("no eligible", brief("none", fails=True))
		self.quota(70, None)
		self.assertIn("recommend claude", brief("known"))
		self.assertIn("--model-reason", brief("premium", "--model", "top", fails=True))
		(self.codex / "config.toml").write_text('[profiles.one]\nmodel="ignored"\n')
		self.quota(10, 95)
		self.assertIn("recommend claude", brief("quality"))
		self.quota(0, 95)
		self.assertIn("gpt-6.2-sol", brief("fallback", "--model", "mid"))

	def test_capability(self):
		"""Higher quota cannot demote a design job or bypass task restrictions."""
		self.settings["provider_rules"] = {"gpt": {"complexity": "low"}}
		(self.state / "general-settings.json").write_text(json.dumps(self.settings))
		args = ("--no-register", "--kind", "design", "--model-reason", "Design a new storage interface", "--context-limit", "150000")
		self.assertIn("recommend claude / opus", self.cmd("brief", "design", *args))
		self.assertIn("require a top", self.cmd("brief", "small", *args, "--model", "light", fails=True))
		self.assertIn("no eligible", self.cmd("brief", "low", *args, "--provider", "gpt", fails=True))
		self.assertIn("no eligible", self.cmd("brief", "only", "--no-register", "--model", "gemini-flash", fails=True))
		self.assertIn("recommend gpt", self.cmd("brief", "match", "--model", "gpt-test", "--no-register"))

	def test_reset(self):
		"""A cached block lasts until its reset even if the default cache lifetime has elapsed."""
		with patch.dict(os.environ, self.env):
			pq = _kit_loader().load("reset_quota", str(self.kit / "provider_quota.py"))
			now = time.time()
			self.quota(10, None)
			path = self.state / pq.P.provider("gpt").QUOTA_CACHE[0]
			path.write_text(json.dumps(dict(fetched_at=now-4000, probe=dict(remaining_pct=0, resets_at=now+50))))
			with patch.object(pq, "_run_probe_command") as live:
				order, _ = pq.cached_order(str(self.state), {}, self.settings, "claude", now=now)
				self.assertEqual(order, ["claude"])
				order, _ = pq.cached_order(str(self.state), {}, self.settings, "claude", now=now+51)
				self.assertIn("gpt", order)
				live.assert_not_called()
			sessions = self.codex / "sessions" / "day"
			sessions.mkdir(parents=True)
			limit = dict(rate_limit_reached_type="limit", primary=dict(used_percent=100, resets_at=now+60))
			(sessions / "rollout-test.jsonl").write_text(json.dumps(dict(payload=dict(rate_limits=limit))))
			gpt = pq.P.provider("gpt")
			self.assertEqual(gpt._probe_codex_native(pq, now)["remaining_pct"], 0)
			self.assertIsNone(gpt._probe_codex_native(pq, now+60))

	def test_configured_price(self):
		"""An unnamed Codex request uses configured model pricing, while a recorded id wins."""
		with patch.dict(os.environ, self.env):
			providers = _kit_loader().load("price_providers", str(self.kit / "providers/__init__.py"))
			usage = dict(type="token_count", info=dict(last_token_usage=dict(input_tokens=1000)))
			path = self.root / "session.jsonl"
			path.write_text(json.dumps(dict(type="event_msg", payload=usage)))
			row, = providers.provider("gpt")._parse_codex(path)
			self.assertEqual(row["model"], "gpt-test")
			self.assertEqual(providers.estimate_usd(row, {"gpt-test": [3, 0, 0, 0]}), 0.003)
			usage["model"] = "gpt-recorded"
			path.write_text(json.dumps(dict(type="event_msg", payload=usage)))
			self.assertEqual(providers.provider("gpt")._parse_codex(path)[0]["model"], "gpt-recorded")

	def test_helper(self):
		"""Auto ranks cached quotas, explicit lists keep order and exhausted entries return after reset."""
		with patch.dict(os.environ, self.env):
			h = _kit_loader().load("feedback_helper", str(self.kit / "helper_llm.py"))
			with patch.object(h, "cli_path", return_value="stub"):
				auto = h.helper_config({"helper_llm": {"backends": "auto"}})
				fixed = dict(auto, backends=["claude", "gpt"])
				self.assertLess(h.backend_list(auto, self.state).index("gpt"), h.backend_list(auto, self.state).index("claude"))
				self.assertEqual(h.backend_list(fixed, self.state), ["claude", "gpt"])
				conf = {"helper_llm": {"enabled": True, "backends": fixed["backends"]}}
				with patch.object(h, "cli_chat", return_value="ok"), contextlib.redirect_stdout(io.StringIO()) as out:
					self.assertEqual(h.cli(["ask", "--backend", "auto", "--json", "query"], conf, str(self.state), str(self.root)), 0)
					self.assertEqual(json.loads(out.getvalue())["backend"], "gpt")
				self.quota(60, 0, time.time()+100)
				self.assertEqual(h.backend_list(fixed, self.state), ["claude"])
				self.quota(60, 0, time.time()-100)
				self.assertIn("gpt", h.backend_list(fixed, self.state))

	def test_verdict(self):
		"""Legacy and new records share a group. A late verdict appends without increasing the run count."""
		self.seed("gpt-test", None, "good", "bad")
		self.cmd("agent-done", "run", "--model", "gpt-test", "--kind", "code", "--tokens", "300", "--seconds", "30",
		         "--result", "fixed", "--rework", "2", "--note", "adjusted tests")
		before = self.ledger.read_bytes()
		self.assertEqual(lf.runs(self.ledger)[-1]["rework"], 2)
		row, = json.loads(self.cmd("models", "--kind", "code", "--json"))
		self.assertEqual((row["runs"], row["judged"], row["median_tokens"], row["median_seconds"]), (4, 3, 150, 15))
		self.assertEqual(row["shares"]["fixed"], 1/3)
		self.assertIn("adjusted tests", self.cmd("models"))
		api = _kit_loader().load("feedback_api", str(self.kit / "dashboard_api_v2.py"))
		self.assertEqual(api.panel_data({"model_feedback": [row]}, "models")["rows"], [row])
		self.cmd("agent-done", "run", "--result", "partial")
		self.assertTrue(self.ledger.read_bytes().startswith(before))
		self.assertIn("TOTAL agents=4 tokens=600", self.cmd("tokens"))
		self.assertEqual(json.loads(self.cmd("models", "--json"))[0]["counts"]["partial"], 1)
		self.cmd("agent-done", "invalid", "--result", "invalid", fails=True)
		self.cmd("agent-done", "invalid", "--rework", "-1", fails=True)
		self.cmd("agent-done", "missing", "--model", "sonnet", "--kind", "docs", "--result", "good")
		self.assertIsNone(json.loads(self.cmd("models", "--json", "--kind", "docs"))[0]["median_tokens"])
		self.cmd("agent-done", "missing", "--tokens", "12")
		self.assertEqual(json.loads(self.cmd("models", "--json", "--kind", "docs"))[0]["median_tokens"], 12)
		self.cmd("models", "--unknown", fails=True)

	def test_metadata(self):
		"""Recover old metadata and persist metadata on registration and completion."""
		self.settings["model_tiers"] = {"gpt": {"top": "gpt-fixture"}}
		(self.state / "general-settings.json").write_text(json.dumps(self.settings))
		(self.kit / "briefs").mkdir()
		(self.kit / "briefs/legacy.md").write_text("PROVIDER: gpt\nMODEL: top\n")
		status = self.docs / "agent-status"
		(status / "legacy.md").write_text("Kind: review\nSTATUS: DONE\n")
		(self.state / "procs.json").write_text(json.dumps([
			dict(kind="agent", agent="t42-worker", agent_id="child-42", done=True)]))
		lf.append(self.ledger, dict(kind="t", id=42, event="add", category="code"))
		(self.state / "session-stats.jsonl").write_text(json.dumps(
			dict(kind="agent:T42 Worker", file="logs/agent-child-42.jsonl", model="claude-sonnet-fixture",
			     provider="claude", fresh=101)) + "\n")
		rows = []
		for agent, tokens in (("legacy", 100), ("t42-worker", 101), ("missing", 102)):
			row = dict(agent=agent, provider="?", model="?", kind="?", tokens=tokens)
			if agent == "t42-worker":
				row.update(model="mid", model_id="sonnet")
			rows.append(row)
		lf.add_runs(self.ledger, rows)
		before = self.ledger.read_bytes()
		rows = json.loads(self.cmd("models", "--json"))
		self.assertEqual({(r["provider"], r["model"], r["kind"]) for r in rows}, {
			("gpt", "gpt-fixture", "review"), ("claude", "claude-sonnet-fixture", "code"),
			("not recorded", "not recorded", "not recorded")})
		self.assertEqual(self.ledger.read_bytes(), before)

		(status / "new.md").write_text("Provider: gpt\nModel: top\nKind: review\n")
		self.cmd("agent-add", "--from", "owner", "new", "review changes", "--status", "docs/agent-status/new.md")
		entry = json.loads((self.state / "procs.json").read_text())[-1]
		self.assertEqual((entry["provider"], entry["brief_model"], entry["job_kind"]), ("gpt", "gpt-fixture", "review"))
		self.cmd("agent-done", "new", "--tokens", "12")
		record = lf.runs(self.ledger)[-1]
		self.assertEqual((record["provider"], record["model"], record["kind"]), ("gpt", "gpt-fixture", "review"))
		self.cmd("agent-done", "new", "--result", "good")
		row, = json.loads(self.cmd("models", "--kind", "review", "--json"))
		self.assertEqual((row["runs"], row["judged"], row["counts"]["good"]), (2, 1, 1))
		self.assertIn("master.py agent-done JOB --result good|fixed|partial|bad",
		              (self.kit / "assets/v2/index.html").read_text(encoding="utf-8"))

	def test_loop(self):
		"""Start hints show available providers in order without any live quota probe."""
		with patch.dict(os.environ, self.env):
			loader = _kit_loader()
			m = loader.load("loop_master", str(self.kit / "master.py"), shared=True)
			tp = loader.load("loop_plugin", str(ROOT / "examples/plugins/task_progress.py"))
			api = SimpleNamespace(project_dir=str(self.root), state_dir=str(self.state), state_path=self.state.joinpath)
			pq = m._submod("provider_quota")
			m.CONFIG["provider_quotas"] = {"probe_commands": {"gpt": ["unused"]}}
			with patch.object(tp, "_loop_quota", return_value=True), patch.object(tp, "_load_ledger_titles", return_value={1: {"open": True}}), \
			     patch.object(pq, "_run_probe_command") as probe, patch.object(m, "watchdog_lines", return_value=[]):
				def hint():
					"""Read the first start line for one free slot."""
					return tp._loop_snapshot(api, m, {"provider": "claude"})[1][0]
				self.assertIn("(order gpt, claude).", hint())
				self.assertNotIn("%", hint(), "names only: a moving percentage never makes the line new")
				self.quota(80, 0)
				self.assertNotIn("gpt", hint())
				self.quota(80, None)
				self.assertIn("(order claude, gpt).", hint(), "a provider with an unknown quota stays in the order, after the known one")
				probe.assert_not_called()
				self.assertFalse(pq.CACHE_ONLY[0])
				self.quota(0, 0)
				self.assertNotIn("Start T1", hint())

	def test_handoff(self):
		"""Continue from a brief saved only in the work folder. The hand-off is no verdict."""
		job = "handoff-20261215"
		work = self.root / "work"
		self.cmd("brief", job, "--work-dir", str(work), "--write", str(work / "brief.md"), "--kind", "code")
		job = "t1-" + job
		(self.docs / "agent-status" / (job + ".md")).write_text("STATUS: HANDOFF\n")
		self.cmd("agent-done", job, "--tokens", "90")
		self.cmd("agent-done", job, "--tokens", "90")
		row = lf.runs(self.ledger)[0]
		self.assertEqual((row.get("result"), row.get("verdict"), row["handover"]), (None, None, "handed off"))
		self.cmd("brief", job, "--continue")
		text = (self.kit / "briefs" / (job + "-continue.md")).read_text()
		self.assertIn("work/brief.md", text)
		self.assertIn("MODEL: gpt-test", text)
		(self.docs / "agent-status" / (job + ".md")).write_text("Hard rules read: docs/hard-rules.md\nSTATUS: DONE\n")
		self.cmd("agent-done", job, "--tokens", "12", "--result", "good")
		group, = json.loads(self.cmd("models", "--json"))
		self.assertEqual((group["runs"], group["judged"], group["median_tokens"]), (2, 1, 51))

	def registry(self, *entries):
		"""Write the process registry: agent entries whose status files lie in the project."""
		(self.state / "procs.json").write_text(json.dumps([dict(kind="agent", done=True, **e) for e in entries]))

	def status(self, job, text):
		"""Write the status file of JOB and return its path inside the project."""
		(self.docs / "agent-status" / (job + ".md")).write_text(text)
		return "docs/agent-status/" + job + ".md"

	def group(self):
		"""The only group of the models summary."""
		group, = json.loads(self.cmd("models", "--json"))
		return group

	def test_handover_records(self):
		"""Closing a handed-off job records no verdict and names the successor; a given verdict counts."""
		first = self.status("first", "STATUS: HANDOFF\n")
		self.registry(dict(agent="first", status=first), dict(agent="second", status=self.status("second", "x\n"), continues=[first]))
		known = ("--model", "sonnet", "--kind", "code", "--tokens", "5")
		self.cmd("agent-done", "first", *known)
		row = lf.runs(self.ledger)[-1]
		self.assertEqual((row.get("result"), row["handover"], row["note"]), (None, "continued", "continued by second"))
		self.cmd("agent-done", "other", *known, "--result", "partial", "--note", "continued by next")
		row = lf.runs(self.ledger)[-1]
		self.assertEqual((row.get("result"), row["handover"], row["note"]), (None, "continued", "continued by next"))
		self.assertEqual((self.group()["judged"], self.group()["handovers"]), (0, 2))
		self.registry(dict(agent="third", status=self.status("third", "STATUS: HANDOFF\n")))
		self.cmd("agent-done", "third", *known, "--result", "partial")
		row = lf.runs(self.ledger)[-1]
		self.assertEqual((row["result"], row["verdict"], row.get("handover")), ("partial", "given", None))
		self.assertEqual((self.group()["judged"], self.group()["counts"]["partial"], self.group()["handovers"]), (1, 1, 2))

	def test_old_handover_rows(self):
		"""Old partial rows of a handover are recognised when read, without a change of the ledger."""
		base = dict(model="sonnet", kind="code", result="partial")
		lf.add_runs(self.ledger, [dict(base, agent="noted", note="continued by next"), dict(base, agent="filed"),
		                          dict(base, agent="finished"), dict(base, agent="reasoned", note="tests were wrong"),
		                          dict(base, agent="unknown"), dict(base, agent="moved", project_id="other")])
		self.registry(*(dict(agent=name, status=self.status(name, text)) for name, text in (
			("filed", "STATUS: HANDOFF\nnext agent\nSTATUS: DONE\n"), ("finished", "no STATUS: HANDOFF here\nSTATUS: DONE\n"),
			("reasoned", "STATUS: HANDOFF\n"), ("moved", "STATUS: HANDOFF\n"))))
		before = self.ledger.read_bytes()
		group = self.group()
		self.assertEqual((group["runs"], group["judged"], group["handovers"]), (6, 3, 3))
		self.assertEqual(self.ledger.read_bytes(), before)

	def test_handover_closes_note(self):
		"""A note whose figures rested on handovers closes by itself; a note with real verdicts stays."""
		with patch.dict(os.environ, self.env):
			m = _kit_loader().load("feedback_master", str(self.kit / "master.py"), shared=True)
			feedback = m._submod("model_feedback")
			self.seed("sonnet", "partial", "partial", "partial")
			feedback.maintain(False, time.time())
			def last():
				"""The newest note event."""
				return json.loads(self.notes.read_text().splitlines()[-1])
			self.assertEqual(last()["event"], "add")
			self.assertTrue(feedback.maintain(True, time.time()) == [])
			self.registry(*(dict(agent=str(i), status=self.status(str(i), "STATUS: HANDOFF\n")) for i in range(3)))
			before = self.notes.read_bytes()
			self.assertTrue(feedback.maintain(True, time.time()))
			self.assertEqual(self.notes.read_bytes(), before)
			feedback.maintain(False, time.time())
			self.assertEqual((last()["event"], last()["status"]), ("done", "done"))
			self.assertEqual(feedback.maintain(False, time.time()), [])

	def test_foreign_model(self):
		"""A model of another provider counts for neither the recommendation nor the note, unless the tiers serve it."""
		with patch.dict(os.environ, self.env):
			m = _kit_loader().load("feedback_master", str(self.kit / "master.py"), shared=True)
			feedback = m._submod("model_feedback")
			def row(provider, model):
				"""One judged group."""
				return dict(provider=provider, model=model, kind="code", judged=3)
			rows = [row("gpt", "claude-sonnet-5-5"), row("claude", "claude-sonnet-5-5"), row("gpt", "my-model"), row("claude", "gpt-test")]
			self.assertEqual(feedback.supported(rows), rows[1:3])
			m.CONFIG["model_tiers"] = {"gpt": {"mid": "claude-sonnet-5-5"}}
			self.assertEqual(feedback.supported(rows[:1]), rows[:1])
			del m.CONFIG["model_tiers"]
			(self.state / "general-settings.json").write_text(json.dumps({"model_tiers": {"gpt": {"mid": "claude-sonnet-5-5"}}}))
			self.assertEqual(feedback.supported(rows[:1]), rows[:1])	# tiers saved in the dashboard count too

	def test_patterns(self):
		"""Maintenance previews, adds, updates, closes and reopens one MI id, including a stronger alternative."""
		with patch.dict(os.environ, self.env):
			m = _kit_loader().load("feedback_master", str(self.kit / "master.py"), shared=True)
		maintenance = m._submod("maintenance")
		def check(dry=False):
			"""Run the maintenance part with isolated file checks."""
			indexes = m._submod("maintenance_indexes")
			with patch.object(indexes, "check_indexes", return_value=([], [])), patch.object(indexes, "check_watcher", return_value=([], [])):
				maintenance.part_health(maintenance.settings(), dry, time.time())
			return [json.loads(s) for s in self.notes.read_text().splitlines()] if self.notes.exists() else []
		self.seed("sonnet", "partial", "bad", "good")
		self.assertFalse(check(True))
		self.assertEqual(check()[0]["event"], "add")
		self.assertEqual(len(check()), 1)
		self.seed("sonnet", "fixed")
		self.assertIn("2/4", check()[-1]["details"])
		self.seed("sonnet", "good")
		self.assertEqual(check()[-1]["status"], "done")
		self.seed("gpt-test", "good", "good", "good")
		self.seed("sonnet", "fixed")
		events = check()
		self.assertEqual([e["event"] for e in events], ["add", "update", "done", "reopen"])
		self.assertEqual(len({e["note_id"] for e in events}), 1)
		self.assertIn("gpt-test", events[-1]["recommendation"])
		m.CONFIG["folders"] = {"tasks": "docs/tasks"}
		(self.docs / "tasks").mkdir()
		self.notes = self.notes.rename(self.docs / "tasks" / self.notes.name)	# moved by hand to the place of the folder table
		m.CONFIG["model_feedback"] = {"quality_gap": 0.9, "min_judged": 2, "failure_share": 0.8}
		self.assertEqual(check()[-1]["status"], "done")
		m.CONFIG["model_feedback"] = {"enabled": False}
		self.assertEqual(len(check()), 5)


if __name__ == "__main__":
	unittest.main()

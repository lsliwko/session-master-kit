"""Offline checks for reserved allowance, project-local verdicts and quota notes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


def _kit_loader():
	"""Load the kit bootstrap without modifying the import path."""
	path = Path(tkit.kit_path("kit_loader", root=ROOT))
	return tkit.kit_loader(path)


class Reserve(unittest.TestCase):
	"""An isolated project with two enabled providers and local quota snapshots."""

	def setUp(self):
		"""Copy the kit, write the settings and one snapshot per provider."""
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
		(self.root / "docs" / "agent-status").mkdir(parents=True)
		self.codex = self.root / ".codex"
		self.codex.mkdir()
		(self.root / ".claude").mkdir()
		(self.codex / "config.toml").write_text('model = "gpt-test"\n')
		self.env = dict(os.environ, HOME=str(self.root), MASTER_TEST_LOAD="1", USERPROFILE=str(self.root), CODEX_HOME=str(self.codex),
		                SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state),
		                MASTER_LEDGER_FILE=str(self.root / "docs" / "ledger.jsonl"), SESSION_MASTER_PROVIDER="claude",
		                MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1", CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_PLUGINS="1")
		(self.state / "general-settings.json").write_text(json.dumps(dict(follow_master_only=False, enabled_providers=["claude", "gpt"])))
		self.now = time.time()
		self.quota(60, 13)

	def quota(self, claude, gpt, reset_days=5, updated=None):
		"""Write snapshots; GPT resets in RESET_DAYS days and was read at UPDATED (default now)."""
		stamp = self.now if updated is None else updated
		(self.state / "provider-quotas.json").write_text(json.dumps(dict(
			claude=dict(remaining_pct=claude, updated_epoch=self.now),
			gpt=dict(remaining_pct=gpt, resets_epoch=self.now + reset_days * 86400, updated_epoch=stamp))))

	def reserve(self, **rule):
		"""Configure a reserve for gpt."""
		rule = dict(dict(floor_pct=20, kinds=["art"]), **rule)
		(self.kit / "session-master.json").write_text(json.dumps({"provider_quotas": {"reserve": {"gpt": rule}}}))

	def cmd(self, *args, fails=False):
		"""Run master.py and assert success or refusal."""
		p = subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), *args], cwd=self.root,
		                   capture_output=True, text=True, env=self.env, timeout=150)
		self.assertEqual(p.returncode != 0, fails, p.stdout + p.stderr)
		return p.stdout + p.stderr

	def brief(self, job, kind, *args, fails=False):
		"""Request a brief of KIND."""
		return self.cmd("brief", job, "--no-register", "--kind", kind, *args, fails=fails)

	def test_unconfigured(self):
		"""Without a reserve the best quota wins, whatever the remaining share."""
		self.quota(10, 13)
		self.assertIn("recommend gpt", self.brief("plain", "code"))
		self.quota(10, 90)
		self.assertIn("recommend gpt", self.brief("plain2", "code"))

	def test_very_low_goes_last(self):
		"""A very_low provider is named after all others for general work, alone when nothing else is usable; helpers keep their order."""
		with patch.dict(os.environ, self.env):
			m = tkit.kit_loader(Path(tkit.kit_path("kit_loader", root=ROOT))).load("very_low_master", str(self.kit / "master.py"), shared=True)
		pq = m._submod("provider_quota")
		def order(rule, enabled=("ollama", "claude", "gpt"), **kwargs):
			"""The order with ollama rated RULE."""
			settings = dict(follow_master_only=False, enabled_providers=list(enabled), provider_rules={"ollama": {"complexity": rule}})
			with patch.dict(os.environ, self.env), patch.object(pq, "provider_usable", lambda *a, **k: (True, "")):
				return pq.cached_order(str(self.state), {}, settings, "claude", now=self.now, **kwargs)[0]
		self.assertEqual(order("very_low")[-1], "ollama")
		self.assertEqual(order("medium")[0], "ollama")
		self.assertEqual(order("very_low", enabled=["ollama"]), ["ollama"])
		self.assertEqual(order("very_low", backends=["ollama", "claude"])[0], "ollama")
		with patch.dict(os.environ, self.env), patch.object(pq, "provider_usable", lambda *a, **k: (True, "")):
			shipped = dict(follow_master_only=False, enabled_providers=["ollama", "claude"])	# no saved rating: ollama's own
			self.assertEqual(pq.cached_order(str(self.state), {}, shipped, "claude", now=self.now)[0], ["claude", "ollama"])
			self.assertEqual(pq.cached_order(str(self.state), {}, {}, "copilot", now=self.now)[0], [])
			self.assertEqual(order("medium", enabled=["copilot"]), ["copilot"])

	def test_route_and_designated_kind(self):
		"""Code goes elsewhere at 13 percent; art may still use the reserved provider; the note says why."""
		self.quota(10, 13)
		self.reserve()
		out = self.brief("code", "code")
		self.assertIn("recommend claude", out)
		self.assertIn("gpt: 13% reserved for art, resets in 5 days; next eligible: claude", out)
		self.assertIn("recommend gpt", self.brief("art", "art"))
		self.quota(10, 4)
		self.assertIn("recommend claude", self.brief("art2", "art"))

	def test_stale_and_missing(self):
		"""A stale reading never excludes silently, a reset releases the reserve."""
		self.quota(10, 13, updated=self.now - 30 * 3600)
		self.reserve()
		out = self.brief("old", "code")
		self.assertIn("recommend gpt", out)
		self.assertIn("gpt: reading is 30 hours old, reserve not applied", out)
		self.quota(10, 13, reset_days=-1)
		self.assertNotIn("reserved", self.brief("reset", "code"))
		(self.state / "provider-quotas.json").write_text(json.dumps(dict(claude=dict(remaining_pct=10))))
		self.assertNotIn("reserved", self.brief("missing", "code"))

	def test_pinned_task(self):
		"""A task bound to the reserved provider is held for general work and runs when its kind may pass."""
		self.quota(60, 13)
		self.reserve()
		with patch.dict(os.environ, self.env):
			pq = _kit_loader().load("reserve_quota", str(self.kit / "provider_quota.py"))
			cfg = {"provider_quotas": {"reserve": {"gpt": {"floor_pct": 20, "kinds": ["art"]}}}}
			ok, why = pq.provider_usable("gpt", str(self.state), cfg, dict(follow_master_only=False, enabled_providers=["gpt"]), kind="code",
			                              quota=dict(remaining_pct=13, status="ok", resets_epoch=self.now + 86400 * 5))
			if "not installed" not in why:
				self.assertFalse(ok)
				self.assertIn("13% reserved for art, resets in 5 days", why)
			self.assertEqual(pq.reserve_check("gpt", dict(remaining_pct=13), cfg, "art", self.now), (True, ""))
			self.assertEqual(pq.reserve_check("gpt", dict(remaining_pct=2), cfg, "art", self.now)[0], False)
			self.assertEqual(pq.reserve_check("claude", dict(remaining_pct=1), cfg, "code", self.now), (True, ""))
			self.assertEqual(pq.reserve_check("gpt", dict(remaining_pct=20), cfg, "code", self.now), (True, ""))

	def test_pinned_tasks_by_kind_in_handover(self):
		"""The handover preview holds back a task pinned to the reserved provider unless its kind may pass the reserve."""
		self.quota(60, 13)
		self.reserve()
		self.cmd("t-add", "--title", "Art pinned", "--category", "art", "--only-provider", "gpt", "paint")
		self.cmd("t-add", "--title", "Code pinned", "--category", "code", "--only-provider", "gpt", "type")
		out = self.cmd("handover-refresh", "--preview")
		self.assertRegex(out, r"Code pinned \([^)]*reserved for art")
		self.assertNotRegex(out, r"Art pinned \([^)]*reserved")
		self.assertIn("Art pinned", out)

	def test_helpers_use_the_rule(self):
		"""Helper backends below the floor are left out of the quota order."""
		self.quota(60, 13)
		self.reserve()
		with patch.dict(os.environ, self.env):
			pq = _kit_loader().load("reserve_helper", str(self.kit / "provider_quota.py"))
			cfg = {"provider_quotas": {"reserve": {"gpt": {"floor_pct": 20, "kinds": ["art"]}}}}
			settings = dict(follow_master_only=False, enabled_providers=["claude", "gpt"])
			notes = []
			order, _ = pq.cached_order(str(self.state), cfg, settings, "claude", backends=["claude", "gpt"], now=self.now, notes=notes)
			self.assertEqual(order, ["claude"])
			self.assertEqual(len(notes), 1)
			order, _ = pq.cached_order(str(self.state), cfg, settings, "claude", backends=["claude", "gpt"], now=self.now, kind="art")
			self.assertIn("gpt", order)
			order, _ = pq.cached_order(str(self.state), {}, settings, "claude", backends=["claude", "gpt"], now=self.now)
			self.assertIn("gpt", order)

	def test_low_instructions_forms(self):
		"""Dashboard value below / above, recovery after a reset, verbatim text, stale reading, one setting with the config floor."""
		with patch.dict(os.environ, self.env):
			pq = _kit_loader().load("low_quota", str(self.kit / "provider_quota.py"))
			settings = lambda text, pct=20: {"provider_rules": {"gpt": {"low_below_pct": pct, "low_instructions": text}}}
			q8 = dict(remaining_pct=8, resets_epoch=self.now + 86400 * 2, reading_at=self.now)
			rules = pq.reserve_rules({}, settings("only: art; keep answers short"))
			self.assertEqual(rules["gpt"]["kinds"], ["art"])
			self.assertEqual(pq.reserve_check("gpt", q8, None, "code", self.now, rules)[0], False)
			self.assertEqual(pq.reserve_check("gpt", q8, None, "art", self.now, rules)[0], True)
			self.assertEqual(pq.reserve_check("gpt", dict(q8, remaining_pct=25), None, "code", self.now, rules), (True, ""))
			self.assertEqual(pq.reserve_check("gpt", dict(q8, resets_epoch=self.now - 5), None, "code", self.now, rules)[0], True)
			stale = pq.reserve_check("gpt", dict(q8, reading_at=self.now - 40 * 3600), None, "code", self.now, rules)
			self.assertEqual(stale, (True, "gpt: reading is 40 hours old, reserve not applied"))
			deny = pq.reserve_rules({}, settings("not: code"))
			self.assertEqual([pq.reserve_check("gpt", q8, None, k, self.now, deny)[0] for k in ("code", "art")], [False, True])
			free = pq.reserve_rules({}, settings("Prefer the cheap model; ask first."))
			self.assertEqual(pq.reserve_check("gpt", q8, None, "code", self.now, free), (True, ""))
			self.assertIn("low-reserve instructions: Prefer the cheap model; ask first.", pq.low_line("gpt", q8, free, self.now))
			self.assertEqual(pq.low_line("gpt", dict(q8, remaining_pct=50), free, self.now), "")
			self.assertEqual(pq.reserve_rules({}, settings("")), {})
			cfg = {"provider_quotas": {"reserve": {"gpt": {"floor_pct": 40, "kinds": ["art"]}}}}
			one = pq.reserve_rules(cfg, settings("only: video", 10))["gpt"]
			self.assertEqual((one["floor_pct"], one["kinds"], one["source"]), (10, ["video"], "dashboard"))
			self.assertEqual(pq.reserve_rules(cfg, {"provider_rules": {"gpt": {"low_below_pct": 12}}})["gpt"]["floor_pct"], 12)
			self.assertEqual(pq.low_view("gpt", q8, {}, settings("x"), self.now), {"low_below_pct": 20.0, "low_now": "low now: 8 % left"})
			self.assertEqual(pq.low_view("gpt", q8, {}, {}, self.now), {"low_below_pct": None, "low_now": ""})
			use = pq.reserve_rules({}, settings("use: claude or sonnet"))
			self.assertEqual(pq.reserve_check("gpt", q8, None, "art", self.now, use)[0], False)
			self.assertEqual(pq.parse_low_text("use: claude or sonnet")["use"], ["claude", "sonnet"])

	def test_low_text_in_brief(self):
		"""Unknown text is printed verbatim in the recommendation and the brief; above the value nothing is printed."""
		self.quota(5, 8)
		(self.state / "general-settings.json").write_text(json.dumps(dict(
			follow_master_only=False, enabled_providers=["claude", "gpt"],
			provider_rules={"gpt": {"low_below_pct": 20, "low_instructions": "Pictures only <b>please</b>"}})))
		out = self.brief("lowtext", "code")
		self.assertIn("low-reserve instructions: Pictures only <b>please</b>", out)
		text = (self.kit / "briefs/lowtext.md").read_text()
		self.assertGreater(text.index("LOW-RESERVE INSTRUCTIONS"), text.index("7. REPORT:"))	# changing text comes last
		self.assertIn("recommend gpt", out)
		self.quota(60, 80)
		self.assertNotIn("low-reserve", self.brief("lowtext2", "code"))
		self.assertNotIn("LOW-RESERVE", (self.kit / "briefs/lowtext2.md").read_text())

	def test_api_save_and_reload(self):
		"""The Limits fields save through the settings function, reload, validate and are never rendered as markup."""
		with patch.dict(os.environ, self.env, clear=True):
			d = _kit_loader().load("low_dashboard", str(self.kit / "dashboard.py"))
			d.M.STATE = d.M.REPO = d.M.PROJECT = str(self.state)
			d.M.CONFIG = {}
			d.M.read_lock = lambda: {"provider": "claude"}
			d.MQ = None
			d._detect_provider_available = lambda pid: False
			text = '<img src=x onerror=alert(1)> & "q"'
			ok, _ = d._save_general_settings(provider_rules={"gpt": {"low_below_pct": 15, "low_instructions": text}})
			self.assertTrue(ok)
			row = {p["id"]: p for p in d._read_general_settings()["providers_catalog"]}["gpt"]
			self.assertEqual((row["low_below_pct"], row["low_instructions"]), (15.0, text))
			d._save_general_settings(provider_rules={"gpt": {"instructions": "other"}})
			row = {p["id"]: p for p in d._read_general_settings()["providers_catalog"]}["gpt"]
			self.assertEqual((row["low_below_pct"], row["low_instructions"], row["instructions"]), (15.0, text, "other"))
			for bad in ({"low_below_pct": 101}, {"low_below_pct": "x"}, {"low_below_pct": True}, {"low_instructions": 5}, {"low_instructions": "x" * 2001}):
				self.assertFalse(d._save_general_settings(provider_rules={"gpt": bad})[0])
			d._save_general_settings(provider_rules={"gpt": {"low_below_pct": None, "low_instructions": ""}})
			row = {p["id"]: p for p in d._read_general_settings()["providers_catalog"]}["gpt"]
			self.assertEqual((row["low_below_pct"], row["low_instructions"], row["low_now"]), (None, "", ""))
		html = (self.kit / "assets/v2/index.html").read_text()
		self.assertIn('x-model="modal.rule.low_instructions"', html)
		self.assertNotIn("x-html=\"modal.rule", html)
		self.assertIn(">Limits</button>", html)
		self.assertNotIn(">Rules</button>", html)

	def test_project_verdicts(self):
		"""Opposite winners in two projects; two local verdicts fall back to quota."""
		with patch.dict(os.environ, self.env):
			mf = _kit_loader().load("reserve_feedback", str(self.kit / "model_feedback.py"))
			mf.M = type(sys)("M")
			meta = type(sys)("meta")
			mf.M._submod = lambda name: meta
			rows = []
			for project, good, bad in (("a", "m1", "m2"), ("b", "m2", "m1")):
				for i in range(3):
					rows.append(dict(project_id=project, agent=f"{project}{i}g", model=good, kind="code", result="good"))
					rows.append(dict(project_id=project, agent=f"{project}{i}b", model=bad, kind="code", result="bad"))
			rows.append(dict(project_id="c", agent="c1", model="m1", kind="code", result="good"))
			rows.append(dict(project_id="c", agent="c2", model="m1", kind="code", result="good"))
			mf.M._jsonl = lambda path: rows
			mf.M.LEDGER = "x"
			meta.Sources = lambda stats_rows: type("S", (), {"resolve": staticmethod(lambda row: (row.get("provider", "claude"), row["model"], row["kind"]))})()
			meta.known = lambda value: value
			best = {}
			for project in ("a", "b"):
				table, label = mf.project_table("code", project)
				best[project] = max(mf.supported(table), key=lambda r: r["quality"])["model"]
				self.assertEqual(label, "6 local reviews")
			self.assertEqual(best, {"a": "m1", "b": "m2"})
			table, label = mf.project_table("code", "c")
			self.assertEqual((table, label), ([], "using quota, too few reviews"))
			table, label = mf.project_table("code", None)
			self.assertEqual(label, "")
			self.assertEqual(sum(r["runs"] for r in table), len(rows))


if __name__ == "__main__":
	unittest.main()

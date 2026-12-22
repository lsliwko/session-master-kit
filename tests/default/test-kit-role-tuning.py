#!/usr/bin/env python3
"""Context tuning per provider and role: the role of a session, one recommendation for master and one for sub-agent sessions, and the
dashboard functions that show and apply them."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
TMP = tempfile.TemporaryDirectory(prefix="kit-role-tuning-")
ROOT = Path(TMP.name)
STATE = ROOT / "state"
STATE.mkdir()
for key in [k for k in os.environ if k.startswith(("SESSION_MASTER_", "CLAUDE_MASTER_", "MASTER_", "SMK_"))]:
	os.environ.pop(key)
os.environ.update(SESSION_MASTER_DIR=str(STATE), SESSION_MASTER_PROJECT_DIR=str(ROOT),
                  SESSION_MASTER_PROVIDER="claude",
                  MASTER_TASKS_FILE=str(ROOT / "tasks.md"), MASTER_LEDGER_FILE=str(STATE / "ledger.jsonl"), MASTER_NO_PLUGINS="1",
                  MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1", MASTER_NO_SELF_TEST="1")
D = tkit.load("dashboard")
D.M.PROJECT = str(ROOT)	# the host settings file is looked up here
CT, P = D.CT, D.P
MASTER = "master-session"
CODEX = "rollout-2026-01-02T03-04-05-"	# file name prefix of a Codex session in the ledger
SONNET, OPUS, FABLE = "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"


def tearDownModule():
	"""Remove the fixture project."""
	TMP.cleanup()


def requests(start, step, n=20):
	"""Return N request rows [input, cache read, cache creation, output] of a context that grows from START by STEP."""
	return [[10, start + i * step, step, 300] for i in range(n)]


def row(session, kind="session", model=SONNET, provider="claude", base=30000, growth=1500, n=100, start_step=2000, restarts=0, **more):
	"""Return one ledger row that ended a minute ago; RESTARTS compactions, each followed by requests from a 60k context."""
	began = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 3600))
	return dict({"session": session, "kind": kind, "model": model, "provider": provider, "base_context": base, "requests": n,
	             "peak_context": base + growth * n, "output": 500 * n, "start": began, "duration_s": 3000, "grown": growth * n,
	             "start_requests": requests(base, start_step), "restarts": [requests(60000, 3000) for _ in range(restarts)]}, **more)


def agents(n, model=SONNET, **more):
	"""Return N sub-agent rows of the master session."""
	return [row(MASTER, "agent", model, agent_id="a%d-%s" % (i, model), **more) for i in range(n)]


def masters(n, **more):
	"""Return N master sessions with two compactions each, and one short agent row per session that names it as the parent."""
	return [row("m%d" % i, model=OPUS, base=45000, growth=600, n=400, restarts=2, **more) for i in range(n)] + [
		row("m%d" % i, "agent", n=5, agent_id="short%d" % i) for i in range(n)]


class Fixture(unittest.TestCase):
	"""A clean state folder per test."""

	def setUp(self):
		"""Start each test with an empty state folder."""
		for path in STATE.iterdir():
			if path.is_file():
				path.unlink()
		(ROOT / ".claude").mkdir(exist_ok=True)
		self.host = ROOT / ".claude" / "settings.local.json"
		self.host.unlink(missing_ok=True)

	def write(self, name, value):
		"""Write VALUE as JSON (a list as JSON lines for .jsonl) into the state file NAME."""
		text = "".join(json.dumps(r) + "\n" for r in value) if name.endswith(".jsonl") else json.dumps(value)
		(STATE / name).write_text(text, encoding="utf-8")

	def tune(self, rows, config=None):
		"""Return the tuning document for the ledger ROWS."""
		self.write(CT.LEDGER_FILE, rows)
		return CT.run_tune(str(STATE), config or {}, P)


class Roles(Fixture):
	"""session_roles: which sessions count for which role."""

	def test_role_of_a_session(self):
		"""Agent kinds and registered runs are agents, parents of agents and recorded masters are masters, the rest is unknown."""
		self.write("codex-runs.jsonl", [{"session": "0001"}])
		self.write("procs.json", [{"kind": "agent", "agent_id": "a9", "context_limit": {"tokens": 966000, "reason": "research limit"}}])
		self.write("compactions.jsonl", [{"session_id": "was-master", "master": True}, {"session_id": "no-master", "master": False}])
		self.write("master.json", {"session_id": "holds-lock"})
		SR = CT.session_roles
		index = SR.role_index(str(STATE), [row("parent", "agent", agent_id="a1")])
		for session, kind, expected in (("parent", "agent", "agent"), ("parent", "session", "master"), ("was-master", "session", "master"),
		                                ("holds-lock", "session", "master"), ("no-master", "session", "unknown"), ("x", "session", "unknown"),
		                                (CODEX + "0001", "session", "agent"), ("x", "rollup", "")):
			with self.subTest(session=session, kind=kind):
				self.assertEqual(SR.session_role(row(session, kind), index), expected)
		self.assertTrue(SR.is_research(row("parent", "agent", agent_id="a9"), index, ""))
		self.assertFalse(SR.is_research(row("parent", "agent", agent_id="a1"), index, ""))


class Tuning(Fixture):
	"""One hard limit per provider and role."""

	def test_mixed_roles_give_two_results(self):
		"""Master and sub-agent sessions of one ledger are tuned apart; changing one role leaves the other as it was."""
		first = self.tune(masters(3) + agents(4) + [row("alone")])["providers"]["claude"]
		self.assertEqual((first["master"]["sessions"], first["agent"]["sessions"], first["unknown"]), (3, 4, 1))
		self.assertEqual(first["master"]["restart"], "6 compaction(s) measured")
		self.assertNotEqual(first["master"]["recommended"], first["agent"]["recommended"])
		again = self.tune(masters(3) + agents(4, growth=6000))["providers"]["claude"]
		self.assertEqual(again["master"]["recommended"], first["master"]["recommended"])
		self.assertGreater(again["agent"]["recommended"], first["agent"]["recommended"])

	def test_role_without_data(self):
		"""Too few sessions of a role: no number, one line with the count; the other role still has its result."""
		got = self.tune(masters(1) + agents(4))["providers"]["claude"]
		self.assertEqual(got["master"]["skipped"], "1 master session(s) in the last 7 days, 3 needed")
		self.assertNotIn("recommended", got["master"])
		self.assertGreater(got["agent"]["recommended"], 0)

	def test_models_of_one_provider_are_pooled(self):
		"""Two models give one limit between their own optima, weighted by the requests; no entry per model or tier."""
		alone = {m: self.tune(agents(4, m, growth=g))["providers"]["claude"]["agent"]["optimum"] for m, g in ((SONNET, 400), (OPUS, 6000))}
		self.assertLess(alone[SONNET], alone[OPUS])
		mixed = agents(4, SONNET, growth=400) + agents(4, OPUS, growth=6000)
		entry = self.tune(mixed)["providers"]["claude"]["agent"]
		self.assertEqual({m["model"] for m in entry["models"]}, {SONNET, OPUS})
		self.assertTrue(alone[SONNET] <= entry["optimum"] <= alone[OPUS], (alone, entry["optimum"]))
		mostly = self.tune(agents(30, SONNET, growth=400) + agents(1, OPUS, growth=6000))["providers"]["claude"]["agent"]
		self.assertLessEqual(mostly["optimum"], entry["optimum"])

	def test_research_sessions_are_left_out(self):
		"""Sessions of the deep-tier model are only counted."""
		got = self.tune(agents(3) + agents(2, FABLE, growth=9000))["providers"]["claude"]["agent"]
		self.assertEqual((got["sessions"], got["research"]), (3, 2))
		self.assertEqual([m["model"] for m in got["models"]], [SONNET])

	def test_limits_stay_inside_host_and_window(self):
		"""The recommendation is at least the smallest limit the host accepts and at most the model window without the host margin."""
		small = self.tune(agents(3, growth=20, base=5000, start_step=20))["providers"]["claude"]["agent"]
		self.assertEqual(small["recommended"], P.min_context_limit("claude"))
		self.assertIn("raised from", small["reason"])
		model = "claude-haiku-5-5"
		large = self.tune(agents(3, model, growth=1600, base=9000, start_step=16000))["providers"]["claude"]["agent"]
		self.assertLessEqual(large["recommended"], CT.model_window(model) - P.HOST_MARGIN)

	def test_file_of_an_older_kit(self):
		"""A per-model result of 14.x is ignored with one line, is stale, and is replaced by the next run."""
		self.write(CT.TUNED_FILE, {"models": {OPUS: {"hard": 200000, "soft": 150000}}})
		self.write(CT.SEEN_FILE, {"models": {OPUS: {"hard": 200000}}})
		self.write(CT.LEDGER_FILE, agents(3))
		self.assertEqual((CT.load_tuned(str(STATE)), CT.load_seen(str(STATE))), ({}, {}))
		self.assertEqual(len(CT.old_tuned(str(STATE)).splitlines()), 1)
		self.assertTrue(CT.is_stale(str(STATE), {}))
		view = CT.role_view(P, str(STATE), {}, {}, "claude", "agent")
		self.assertEqual((view["recommended"], view["limit"]), (None, 150000))
		self.tune(agents(3))
		self.assertEqual(CT.old_tuned(str(STATE)), "")

	def test_tuning_never_changes_a_limit(self):
		"""A recompute writes no settings; the limit in use stays."""
		self.tune(masters(3) + agents(4))
		self.assertFalse((STATE / "general-settings.json").exists())
		self.assertEqual(CT.role_view(P, str(STATE), {}, {}, "claude", "master")["limit"], 150000)


class Dashboard(Fixture):
	"""The rows of the limits dialog and the functions behind its buttons."""

	def rows(self, provider="claude"):
		"""Return the dialog rows of PROVIDER by role."""
		return {r["role"]: r for r in D._role_limit_rows(provider, P.saved_settings(str(STATE), {}))}

	def test_rows(self):
		"""Three rows: two with their recommendation or the reason there is none, deep research as `max`; no soft limit."""
		self.tune(masters(1) + agents(4, growth=6000))
		got = self.rows()
		self.assertEqual(sorted(got), ["agent", "master", "research"])
		self.assertEqual(got["master"]["recommendation"], "No recommendation: 1 master session(s) in the last 7 days, 3 needed")
		self.assertTrue(got["agent"]["new"])
		self.assertIn(format(got["agent"]["recommended"], ","), got["agent"]["recommendation"])
		self.assertEqual((got["research"]["value"], got["research"]["limit"]), ("max", 1000000 - P.HOST_MARGIN))
		self.assertFalse([k for r in got.values() for k in r if "soft" in k])
		D._mark_limits_seen("claude")
		self.assertFalse(self.rows()["agent"]["new"])

	def test_apply_one_role(self):
		"""Applying the sub-agent recommendation leaves the master limit and the host window; the master's moves the window it finds."""
		doc = self.tune(masters(3) + agents(4))["providers"]["claude"]
		self.host.write_text('{"autoCompactWindow": 184000}', encoding="utf-8")
		done, got = D._save_role_limits("claude", {"agent": "recommended"})
		self.assertTrue(done, got)
		rule = json.loads((STATE / "general-settings.json").read_text(encoding="utf-8"))["provider_rules"]["claude"]
		self.assertEqual((rule["agent_context"], "master_context" in rule), (doc["agent"]["recommended"], False))
		self.assertEqual(json.loads(self.host.read_text(encoding="utf-8")), {"autoCompactWindow": 184000})
		done, got = D._save_role_limits("claude", {"master": 200000})
		self.assertEqual((done, got["window"]["new"]), (True, 200000 + P.HOST_MARGIN))
		self.assertEqual(json.loads(self.host.read_text(encoding="utf-8"))["autoCompactWindow"], 200000 + P.HOST_MARGIN)
		self.assertEqual(self.rows()["agent"]["value"], doc["agent"]["recommended"])

	def test_no_window_is_created(self):
		"""Without a window in the host settings a master limit writes only the kit's own setting."""
		done, got = D._save_role_limits("claude", {"master": 200000})
		self.assertEqual((done, got["window"], self.host.exists()), (True, None, False))

	def test_values_are_checked_together(self):
		"""One bad value refuses the whole request; a research number must fit the host and the window; None goes back to the default."""
		for limits in ({"agent": 200000, "research": 5}, {"research": 5000000}, {"master": "max"}, {"master": 0}, {"soft": 1}, {"master": "recommended"}, {}):
			with self.subTest(limits=limits):
				self.assertFalse(D._save_role_limits("claude", limits)[0])
		self.assertIn("100,000 to 1,000,000", D._save_role_limits("claude", {"research": 5})[1]["error"])
		self.assertFalse((STATE / "general-settings.json").exists())
		self.assertTrue(D._save_role_limits("claude", {"research": 300000, "agent": 200000})[0])
		self.assertEqual((self.rows()["research"]["value"], self.rows()["agent"]["value"]), (300000, 200000))
		self.assertTrue(D._save_role_limits("claude", {"research": None, "agent": None})[0])
		self.assertEqual((self.rows()["research"]["value"], self.rows()["agent"]["source"]), ("max", "default"))


if __name__ == "__main__":
	unittest.main()

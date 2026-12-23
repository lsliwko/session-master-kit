#!/usr/bin/env python3
"""Public run results, task usage and assessments share one project revision stream."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]


def setUpModule():
	"""Install an isolated kit and initialize the ledger and run accounting modules."""
	global root, ledger, registry, results, records, revisions, quality, events, tkit
	with patch.object(sys, "path", [str(ROOT / "tests")] + sys.path):
		import kit
	tkit = kit
	tmp = tempfile.TemporaryDirectory()
	unittest.addModuleCleanup(tmp.cleanup)
	root = Path(tmp.name).resolve()
	ledger = root / "ledger.jsonl"
	env = patch.dict(os.environ, HOME=str(root), USERPROFILE=str(root), SESSION_MASTER_PROJECT_DIR=str(root),
	                 SESSION_MASTER_DIR=str(root / "state"), MASTER_LEDGER_FILE=str(ledger),
	                 MASTER_TASKS_FILE=str(root / "tasks.md"), MASTER_QUESTIONS_FILE=str(root / "questions.md"),
	                 MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_CAFFEINE="1", MASTER_TEST_LOAD="1",
	                 CLAUDE_SESSION_PID=str(os.getpid()), SMK_QUOTA_CACHE_ONLY="1")
	env.start()
	unittest.addModuleCleanup(env.stop)
	installed = kit.copy_kit(root / "session-master-kit", ROOT / "session-master-kit")
	with patch.object(sys, "path", [str(installed)] + sys.path):
		import master
		assert Path(master.PROJECT).resolve() == root
		from smk.agents import registry, results
		from smk.ledger import records, revisions
		from smk.usage import model_quality as quality
		events = master._submod("ledger")


class Runs(unittest.TestCase):
	"""Exercise persistent run accounting, assessments and launcher receipts."""
	def setUp(self):
		"""Reset the ledger, mock run lifecycle dependencies and add three tasks."""
		stack = contextlib.ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
		stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
		stack.enter_context(patch.object(results, "_done_finish"))
		stack.enter_context(patch.object(registry.master_lock, "repo_sessions", return_value=[]))
		stack.enter_context(patch.object(events.M, "session_pid", return_value=os.getpid()))
		ledger.write_bytes(b"")
		tkit.drop_ledger_database(ledger)	# accept the emptied file
		for n in range(3):
			events.t_add("Example", f"Task {n}")

	def charges(self):
		"""Return the token charge facts from the current ledger."""
		return [e for e in records.facts(revisions.load(ledger)) if e["event"] == "tokens"]

	def test_unknown_tasks(self):
		"""Name the tasks the ledger does not have; a ledger that cannot be read never stops the registration of an agent."""
		self.assertEqual([registry.unknown_tasks(tasks) for tasks in (None, [], [3, 1], [1, 9, 4])], [[], [], [], [9, 4]])
		from smk.ledger import revisions as current	# the module this call uses
		for problem in (OSError("busy"), registry.KitError("unreadable")):
			with patch.object(current, "load", side_effect=problem):
				self.assertEqual(registry.unknown_tasks([9]), [])

	def test_one_revision_and_retry(self):
		"""Verify run completion records split usage and task size in one idempotent revision."""
		args = dict(task="2,1,3", tokens=101, seconds=8, files=2, result="good", stats=False)
		results.agent_done("sample", **args)
		last = list(revisions.history(ledger))[-1]
		self.assertEqual(last["n"], 4)
		self.assertEqual(len(last["put"]), 3)
		self.assertTrue(any(k.startswith("T2/size/") for k in last["put"]))
		self.assertEqual([(e["id"], e["tokens"], e["seconds"]) for e in self.charges()], [(2, 35, 4), (1, 33, 2), (3, 33, 2)])
		before = ledger.read_bytes()
		results.agent_done("sample", **args)
		self.assertEqual(ledger.read_bytes(), before)
		self.assertEqual(len(registry.agent_runs()), 1)

	def test_late_measurement_and_link(self):
		"""Verify late task linking and duration measurement preserve the initial usage allocation."""
		results.agent_done("link", tokens=101, stats=False)
		self.assertFalse(self.charges())
		results.agent_done("link", task="1,2", stats=False)
		self.assertEqual([e["tokens"] for e in self.charges()], [51, 50])
		results.agent_done("link", task="2,3", seconds=7, stats=False)
		self.assertEqual([(e["id"], e["tokens"], e["seconds"]) for e in self.charges()], [(1, 51, 4), (2, 50, 3)])

	def test_private_evidence_and_run_identity(self):
		"""Verify run IDs distinguish repeated agent names and private evidence stays out of the ledger."""
		private = dict(agent_id="private-id", transcript="/private/path", pid=98765, api_key="private-key")
		for run, tokens in (("first", 3), ("second", 7)):
			registry.token_ledger_append("repeat", dict(private, tokens=tokens), run_id=run)
		registry.token_ledger_append("repeat", dict(result="fixed"), run_id="first")
		self.assertEqual([(r["tokens"], r.get("result")) for r in registry.agent_runs()], [(3, "fixed"), (7, None)])
		for key, value in private.items():
			self.assertNotIn(str(value), ledger.read_text())
		self.assertFalse((root / "state/token-ledger.jsonl").exists())

	def test_durable_assessments(self):
		"""Verify completion-linked assessments persist in the ledger and feed model quality summaries."""
		events.t_done(1, "Reviewed", models="p:m", quality=5)
		last = list(revisions.history(ledger))[-1]
		assessment = last["put"]["T1/assessment/4"]
		self.assertEqual(assessment["completion"], last["put"]["T1"]["completion"])
		quality.record_task_outcome(str(root), 2, "p:m", quality=3)
		self.assertEqual(quality.summarize_by_provider_and_model(str(root))["by_model"]["m"]["avg_quality"], 4)
		self.assertFalse((root / "docs/model-quality.jsonl").exists())

	def test_stale_assessment_rejected(self):
		"""Verify an expired master fence prevents assessment writes."""
		from smk.base.errors import KitError
		before = ledger.read_bytes()
		with patch.dict(os.environ, SESSION_MASTER_FENCE_TOKEN="stale"), self.assertRaises(KitError):
			quality.record_task_outcome(str(root), 1, quality=1)
		self.assertEqual(ledger.read_bytes(), before)

	def test_stale_registration_rejected(self):
		"""Verify an expired master fence prevents agent registration and ledger changes."""
		from smk.base.errors import KitError
		before = ledger.read_bytes()
		entries = registry.running.read_procs()
		with patch.dict(os.environ, SESSION_MASTER_FENCE_TOKEN="stale"), self.assertRaises(KitError):
			registry.agent_add("master", "expired", "work", None, tasks=[1])
		self.assertEqual(ledger.read_bytes(), before)
		self.assertEqual(registry.running.read_procs(), entries)

	def test_launcher_receipt(self):
		"""Verify a completed launcher receipt records split usage once without private evidence."""
		entry = dict(agent="worker", run_id="sample", agent_run={"root": "/private/folder"}, tasks=[3, 1],
		             worker_pid=9123456, agent_id="private-session", job_kind="code", provider="p")
		registry.observe_run(entry, [entry])
		self.assertFalse(registry.agent_runs())
		entry.update(worker_exit=1, worker_rc=0, worker_seconds=3.8, worker_tokens=11)
		saved = registry.observe_run(entry, [entry], ended=True)
		self.assertEqual([e["tokens"] for e in saved["tokens"]], [6, 5])
		before = ledger.read_bytes()
		self.assertNotIn(b"private", before)
		self.assertNotIn(b"9123456", before)
		registry.observe_run(entry, [entry], ended=True)
		self.assertEqual(ledger.read_bytes(), before)


if __name__ == "__main__":
	unittest.main()

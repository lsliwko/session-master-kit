#!/usr/bin/env python3
"""Progress, task preferences and run ownership in private project revisions."""
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
sys.path.insert(0, str(ROOT / "session-master-kit"))


class Progress(unittest.TestCase):
	"""Use the real command handlers and file lock, with an isolated session and worker registry."""

	@classmethod
	def setUpClass(cls):
		"""Load the ledger and progress plugin in an isolated temporary directory."""
		scratch = tempfile.TemporaryDirectory()
		cls.addClassCleanup(scratch.cleanup)
		cls.root = Path(scratch.name)
		cls.path = cls.root / "ledger.jsonl"
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=scratch.name, SESSION_MASTER_DIR=scratch.name,
		                 MASTER_LEDGER_FILE=str(cls.path), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
		                 MASTER_TASKS_FILE=str(cls.root / "tasks.md"), MASTER_QUESTIONS_FILE=str(cls.root / "questions.md"))
		env.start()
		cls.addClassCleanup(env.stop)
		import master
		cls.master = master
		cls.ledger = master._submod("ledger")
		from smk.ledger import progress
		cls.progress = progress
		spec = importlib.util.spec_from_file_location("progress", ROOT / "examples/plugins/task_progress.py")
		cls.plugin = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(cls.plugin)
		api = Mock(project_dir=scratch.name, state_dir=scratch.name)
		cls.plugin.register(api)
		cls.commands = {call.args[0]: call.args[1] for call in api.command.call_args_list}

	def setUp(self):
		"""Reset the ledger and worker registry and mock the master and plugin environment."""
		self.path.write_bytes(b"")
		tkit.drop_ledger_database(self.path)	# accept the emptied file
		self.registry = self.root / "procs.json"
		self.registry.write_text("[]", encoding="utf-8")
		plugins = [{"state": "loaded", "task_progress": self.plugin}]
		for scope in (patch.dict(sys.modules, {"__main__": self.master}), redirect_stdout(StringIO()), redirect_stderr(StringIO()),
		              patch.multiple(self.master, session_pid=Mock(return_value=3), master_blocks=Mock(return_value=None),
		                             read_lock=Mock(return_value={}), current_fence_token=Mock(return_value=8), plugin_event=Mock(),
		                             load_plugins=Mock(return_value=plugins), ack_matching=Mock())):
			scope.__enter__()
			self.addCleanup(scope.__exit__, None, None, None)

	def test_registration_and_edit(self):
		"""Verify task registration and edits atomically update validated progress settings."""
		self.assertEqual(self.commands["t-reg"](["--title", "First", "--importance", "high", "--est", "2m",
		                                         "--pref-provider", "claude", "--only-provider", "claude", "Text"]), 0)
		self.ledger.ledger_field_cmd("t-set", ["1", "--pref-provider", "gpt", "--pref-model", "m", "--only-provider",
		                                       "gpt", "--importance", "low", "--title", "Revised", "--est", "4m"])
		self.assertEqual(self.progress.load().n, 2)
		self.assertEqual(self.progress.settings(1), dict(pref_provider="gpt", pref_model="m", importance="low"))
		self.assertEqual([(r["importance"], r["est_seconds"]) for r in self.progress.history(1)], [("high", 120), ("low", 240)])
		with self.assertRaises(self.master.KitError):
			self.ledger.ledger_field_cmd("t-set", ["1", "--only-provider", "claude"])
		self.assertEqual(self.progress.load().n, 2)
		self.ledger.ledger_field_cmd("t-set", ["1", "--pref-provider", "", "--pref-model", ""])
		self.assertEqual(self.progress.settings(1)["pref_provider"], "")
		self.assertEqual(self.progress.load().values["T1"]["only_provider"], "gpt")

	def test_batch_and_reopen(self):
		"""Verify batched estimates reject completed tasks and reopening resets progress state."""
		self.ledger.t_add("First", "First")
		self.ledger.t_add("Second", "Second")
		self.assertEqual(self.commands["t-est"](["1,2", "--state", "in_progress", "--pct", "40"]), 0)
		self.assertEqual(self.progress.load().n, 3)
		self.ledger.t_done(1, "Complete")
		before = self.path.read_bytes()
		self.assertEqual(self.commands["t-est"](["2,1", "--state", "idle"]), 1)
		self.assertEqual(before, self.path.read_bytes())
		self.ledger.item_reopen("t", 1)
		self.assertNotIn(1, self.ledger.editable_task_ids())
		self.assertEqual(self.progress.rows()[0]["state"], "idle")
		self.assertEqual(self.progress.load().n, 5)

	def test_worker_assignment(self):
		"""Verify only live workers assigned to a task may update its progress as that run."""
		from smk.session import processes
		self.ledger.t_add("First", "First")
		self.ledger.t_add("Second", "Second")
		entry = dict(kind="agent", agent="worker", worker_pid=os.getppid(), worker_lstart="observed", tasks=[1], run_id="r7")
		self.registry.write_text(json.dumps([entry]), encoding="utf-8")
		cmd = self.commands["t-est"]
		self.master.master_blocks.return_value = "primary"
		with patch.object(processes, "identity_state", return_value="alive"):
			self.assertEqual(cmd(["1", "--importance", "high", "--by", "worker"]), 0)
			self.assertEqual(cmd(["2", "--importance", "high", "--by", "worker"]), 1)
			self.assertEqual(cmd(["1", "--importance", "low", "--by", "other"]), 1)
			self.master.master_blocks.return_value = None
			self.assertEqual(cmd(["2", "--importance", "high", "--by", "worker"]), 1)
		self.master.master_blocks.return_value = "primary"
		with patch.object(processes, "identity_state", return_value="dead"), patch.object(processes, "ps", return_value=None):
			self.assertEqual(cmd(["1", "--importance", "low", "--by", "worker"]), 1)
		self.assertEqual(self.progress.load().n, 3)
		self.assertEqual(json.loads(self.path.read_bytes().splitlines()[-1])["by"], "R:r7")
		self.assertEqual(self.progress.settings(1)["importance"], "high")

	def test_worker_hold(self):
		"""Verify worker lifecycle changes preserve an explicitly blocked task."""
		self.ledger.t_add("First", "First")
		self.assertEqual(self.commands["t-est"](["1", "--state", "blocked", "--note", "Review"]), 0)
		entry = dict(kind="agent", agent="worker", tasks=[1], run_id="r7")
		with patch.object(self.plugin, "_facts", return_value={"active": True}):
			put = {}
			self.plugin.run_changes(self.progress.load(), entry, put, ended=False)
			self.assertEqual(put, {})
			self.plugin.run_changes(self.progress.load(), entry, put, ended=True)
			self.assertEqual(put, {})
		self.assertEqual(self.ledger.progress_states(), {1: "blocked"})

	def test_project_batch(self):
		"""Verify task project batches reject missing IDs and move valid items atomically."""
		for title in ("First", "Second"):
			self.ledger.t_add(title, title)
			self.ledger.q_add(title, title=title)
		with self.assertRaises(self.master.KitError):
			self.ledger.project_cmd("t-project", ["1,3", "Group"])
		self.ledger.project_cmd("t-project", ["1,2", "Group"])
		self.assertEqual(self.progress.load().n, 5)
		for ref in ("T1", "T2"):
			self.assertEqual(self.progress.load().values[ref]["project"], "Group")


if __name__ == "__main__":
	unittest.main()

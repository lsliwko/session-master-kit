"""T83: a task started by an agent returns to idle when that agent finishes (task_progress plugin)."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


def load():
	"""Import the task_progress plugin from the examples."""
	return tkit.load_path("tp_t83", ROOT / "examples/plugins/task_progress.py")


tp = load()


class Owner(unittest.TestCase):
	"""Tests for the owner rule of the task loop."""
	def setUp(self):
		"""Create a temp state folder and open the plugin database."""
		t = tempfile.TemporaryDirectory()
		self.addCleanup(t.cleanup)
		self.root = Path(t.name)
		(self.root / "docs").mkdir()
		(self.root / "docs/open-tasks.md").write_text("## Open\n" + "".join(f"### T{i} | task\n- Status: open\n" for i in (1, 2, 3)) + "## Done\n")
		self.conn = sqlite3.connect(self.root / "tp.db", isolation_level=None)
		self.addCleanup(self.conn.close)
		self.api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=self.root.joinpath)
		self.api.sqlite = Mock(return_value=self.conn)
		tp.register(self.api)
		self.h = {c.args[0]: c.args[1] for c in self.api.on.call_args_list}
		self.cmd = {c.args[0]: c.args[1] for c in self.api.command.call_args_list}
		self.procs = []

	def write(self, procs):
		"""Write PROCS as the process registry."""
		(self.root / "procs.json").write_text(json.dumps(procs))

	def agent(self, name, tasks, **kw):
		"""Build a registry row of an agent NAME working on TASKS."""
		return dict(kind="agent", agent=name, tasks=tasks, status="docs/agent-status/%s.md" % name, **kw)

	def row(self, tid):
		"""Return the (state, updated_by, note) row of task TID."""
		r = self.conn.execute("SELECT state, updated_by, note FROM task_progress WHERE task_id=?", (tid,)).fetchone()
		return r

	def test_agent_done_reverts(self):
		"""Check: agent done reverts."""
		self.write([self.agent("a1", [1])])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		self.assertEqual(self.row(1)[:2], ("in_progress", "a1"))
		self.write([self.agent("a1", [1], done=True, ended="x")])
		self.h["agent_done"]({"agent": "a1"})
		st, by, note = self.row(1)
		self.assertEqual(st, "idle")
		self.assertIn("a1 finished", note)
		self.assertIn("task still open", note)

	def test_status_file_only_reconciled_lazily(self):
		"""Check: status file only reconciled lazily."""
		self.write([self.agent("a2", [2])])
		self.h["agent_add"]({"agent": "a2", "tasks": [2]})
		(self.root / "docs/agent-status").mkdir()
		(self.root / "docs/agent-status/a2.md").write_text("x\nSTATUS: DONE\n")
		with contextlib.redirect_stdout(io.StringIO()):
			self.cmd["t-progress"]([])
		st, by, note = self.row(2)
		self.assertEqual(st, "idle")
		self.assertIn("STATUS: DONE", note)

	def test_other_running_agent_keeps_in_progress(self):
		"""Check: other running agent keeps in progress."""
		self.write([self.agent("a1", [1]), self.agent("b1", [1])])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		self.write([self.agent("a1", [1], done=True), self.agent("b1", [1])])
		self.h["agent_done"]({"agent": "a1"})
		self.assertEqual(self.row(1)[0], "in_progress")
		self.write([self.agent("a1", [1], done=True), self.agent("b1", [1], done=True)])
		self.h["agent_done"]({"agent": "b1"})
		self.assertEqual(self.row(1)[0], "idle")

	def test_done_task_stays_done(self):
		"""Check: done task stays done."""
		self.write([self.agent("a1", [3])])
		self.h["agent_add"]({"agent": "a1", "tasks": [3]})
		self.h["t_done"]({"id": 3, "text": "ok"})
		self.write([self.agent("a1", [3], done=True)])
		self.h["agent_done"]({"agent": "a1"})
		self.assertEqual(self.row(3)[0], "done")

	def test_master_set_in_progress_untouched(self):
		"""Check: master set in progress untouched."""
		self.write([self.agent("a1", [1], done=True)])
		self.h["t_status"]({"id": 1, "text": "doing: by master"})
		self.assertEqual(self.row(1)[:2], ("in_progress", "master"))
		self.h["agent_done"]({"agent": "a1"})
		self.assertEqual(self.row(1)[0], "in_progress")


if __name__ == "__main__":
	unittest.main()

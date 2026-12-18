"""T83: a task started by an agent goes to review when that agent finishes (task_progress plugin)."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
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
		self.conn = sqlite3.connect(self.root / "task_progress.db", isolation_level=None)
		self.addCleanup(self.conn.close)
		self.api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=self.root.joinpath)
		self.api.sqlite = Mock(return_value=self.conn)
		tp.register(self.api)
		self.h = {c.args[0]: c.args[1] for c in self.api.on.call_args_list}
		self.cmd = {c.args[0]: c.args[1] for c in self.api.command.call_args_list}
		self.procs = []
		identity = patch.object(sys.modules["__main__"], "owner_state", return_value="alive", create=True)
		identity.start()
		self.addCleanup(identity.stop)

	def write(self, procs):
		"""Write PROCS as the process registry."""
		(self.root / "procs.json").write_text(json.dumps(procs))

	def agent(self, name, tasks, **kw):
		if not kw:
			kw.update(worker_pid=42, worker_lstart="fixture")
		"""Build a registry row of an agent NAME working on TASKS."""
		return dict(kind="agent", agent=name, tasks=tasks, run_id=name + "-run", status="docs/agent-status/%s.md" % name, **kw)

	def row(self, tid):
		"""Return the (state, updated_by, note) row of task TID."""
		r = self.conn.execute("SELECT state, updated_by, note FROM task_progress WHERE task_id=?", (tid,)).fetchone()
		return r

	def tick(self, **kw):
		"""Apply the loop's reconciliation step to a private registry."""
		return tp.reconcile_owners(self.conn, self.root / "procs.json", self.root, fence=7, **kw)

	def test_next_respects_reserved_and_finished_runs(self):
		"""The next suggestion skips both a pending handoff and work awaiting closure."""
		master = sys.modules["__main__"]
		from unittest.mock import patch
		tp._init_db(self.conn)
		self.write([self.agent("a1", [1], idle=True), self.agent("a2", [2], done=True)])
		with patch.dict(os.environ, MASTER_TASKS_FILE=str(self.root / "docs/open-tasks.md")), \
		     patch.object(master, "read_lock", return_value={"provider": "test"}, create=True), \
		     patch.object(tp, "_unusable_providers", return_value={}), contextlib.redirect_stdout(io.StringIO()) as out:
			self.cmd["t-progress"](["--next", "--json"])
		self.assertEqual([r["task_id"] for r in json.loads(out.getvalue())], [3])

	def test_agent_done_reverts(self):
		"""Check: agent done reverts."""
		self.write([self.agent("a1", [1])])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		self.assertEqual(self.row(1)[:2], ("in_progress", "a1"))
		self.write([self.agent("a1", [1], done=True, ended="x")])
		self.tick()
		st, by, note = self.row(1)
		self.assertEqual(st, "review")
		self.assertIn("a1 finished", note)
		self.assertIn("task still open", note)

	def test_status_file_only_reconciled_by_tick(self):
		"""Reading progress cannot cause a repair. The next eligible tick records it once."""
		self.write([self.agent("a2", [2])])
		self.h["agent_add"]({"agent": "a2", "tasks": [2]})
		(self.root / "docs/agent-status").mkdir()
		(self.root / "docs/agent-status/a2.md").write_text("x\nSTATUS: DONE\n")
		self.write([self.agent("a2", [2], worker_exit=200)])
		with contextlib.redirect_stdout(io.StringIO()):
			self.cmd["t-progress"]([])
		self.assertEqual(self.row(2)[0], "in_progress")
		self.assertEqual(self.tick(), [2])
		self.assertEqual(self.tick(), [])
		self.assertEqual(self.conn.execute("SELECT fence, run_id, before_state, after_state FROM task_progress_corrections").fetchall(),
		                 [(7, "a2-run", "in_progress", "review")])
		st, by, note = self.row(2)
		self.assertEqual(st, "review")
		self.assertIn("STATUS: DONE", note)

	def test_other_running_agent_keeps_in_progress(self):
		"""Check: other running agent keeps in progress."""
		self.write([self.agent("a1", [1]), self.agent("b1", [1])])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		self.write([self.agent("a1", [1], done=True), self.agent("b1", [1])])
		self.tick()
		self.assertEqual(self.row(1)[0], "in_progress")
		self.write([self.agent("a1", [1], done=True), self.agent("b1", [1], done=True)])
		self.tick()
		self.assertEqual(self.row(1)[0], "review")

	def test_done_task_stays_done(self):
		"""Check: done task stays done."""
		self.write([self.agent("a1", [3])])
		self.h["agent_add"]({"agent": "a1", "tasks": [3]})
		self.h["t_done"]({"id": 3, "text": "ok"})
		self.write([self.agent("a1", [3], done=True)])
		self.tick()
		self.assertEqual(self.row(3)[0], "done")

	def test_run_and_scope(self):
		"""Name reuse, unrelated projects, ambiguous evidence and a lost lease cannot authorize a reset."""
		e = self.agent("a1", [1])
		self.write([e])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		final = dict(e, done=True)
		for rows in ([dict(final, run_id="new")], [dict(final, project_id="other")], [final, final],
		             [dict(final, launcher_pid=33)], [dict(final, orphaned=True)], [dict(final, tasks=[2])]):
			self.write(rows)
			self.assertEqual(self.tick(), [])
		self.write([final])
		self.assertEqual(self.tick(valid=lambda: False), [])
		self.assertEqual(self.tick(titles={1: {"open": False}}), [])
		self.assertEqual(self.tick(titles={1: {"open": True, "ledger_status": "PAUSED"}}), [])
		self.assertEqual(self.row(1)[0], "in_progress")

	def test_revision_conflict(self):
		"""Even a same-time manual restart invalidates the planned progress revision."""
		e = self.agent("a1", [1])
		self.write([e])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		self.write([dict(e, done=True, worker_exit=200)])
		def restart():
			"""Replace the row after planning."""
			tp.upsert_task_progress(self.conn, 1, state="in_progress", actor="a1", note="manual")
			return True
		self.assertEqual(self.tick(valid=restart), [])
		self.assertEqual(self.tick(), [])
		self.assertEqual(self.row(1), ("in_progress", "a1", "manual"))

	def test_atomic_retry(self):
		"""An interrupted log insert leaves both progress and history unchanged for retry."""
		e = self.agent("a1", [1])
		self.write([e])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		self.write([dict(e, worker_exit=200)])
		self.conn.execute("CREATE TRIGGER fail BEFORE INSERT ON task_progress_corrections BEGIN SELECT RAISE(ABORT,'stop'); END")
		with self.assertRaises(sqlite3.IntegrityError):
			self.tick()
		self.assertEqual(self.row(1)[0], "in_progress")
		self.conn.execute("DROP TRIGGER fail")
		self.assertEqual(self.tick(), [1])
		self.assertEqual(self.row(1)[0], "review")
		self.assertEqual(self.conn.execute("SELECT count(*) FROM task_progress_history").fetchone(), (2,))

	def test_blocked_worker(self):
		"""A decorated blocked report stops the clock and does not suggest successful closure."""
		e = self.agent("a1", [1])
		self.write([e])
		self.h["agent_add"]({"agent": "a1", "tasks": [1]})
		(self.root / "docs/agent-status").mkdir()
		e.update(worker_exit=200)
		self.write([e])
		(self.root / e["status"]).write_text("**STATUS: BLOCKED**\n")
		self.assertFalse(tp._agent_running(e, self.root))
		self.assertFalse(tp._agents_done_tasks({1: {"open": True}}, [], [e], self.root))
		self.assertEqual(self.tick(), [1])
		self.assertEqual(self.row(1)[0], "blocked")

	def test_manual_and_generated_pause(self):
		"""Resume expires only the generated note and keeps manual holds and measurements."""
		self.h["t_status"]({"id": 1, "text": "doing"})
		tp.upsert_task_progress(self.conn, 1, progress_pct=0, est_seconds=300)
		event = {"kind": "t", "id": 1}
		self.h["ledger_event"](dict(event, type="pause"))
		self.h["ledger_event"](dict(event, type="resume"))
		self.assertEqual(self.row(1), ("idle", "master", ""))
		row = tp._get_row(self.conn, 1)
		self.assertEqual((row["progress_is_explicit"], row["progress_pct"], row["est_seconds"]), (1, 0, 300))
		tp.upsert_task_progress(self.conn, 1, state="blocked", note="paused for review")
		for kind in ("block", "resume"):
			self.h["ledger_event"](dict(event, type=kind))
		self.assertEqual(self.row(1), ("blocked", "master", "paused for review"))

	def test_master_set_in_progress_untouched(self):
		"""Check: master set in progress untouched."""
		self.write([self.agent("a1", [1], done=True)])
		self.h["t_status"]({"id": 1, "text": "doing: by master"})
		self.assertEqual(self.row(1)[:2], ("in_progress", "master"))
		self.tick()
		self.assertEqual(self.row(1)[0], "in_progress")


if __name__ == "__main__":
	unittest.main()

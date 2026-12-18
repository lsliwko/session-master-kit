"""Task loop close reminder: an open task whose linked agents all finished gets one "all agents done -> close it" line in the
prompt hook, the stop hook and the snapshot; running agents, held and terminal tasks and silenced states get none. ROOT = argv[1]."""
import contextlib
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = Path(__file__).resolve().parent
base = tkit.load_path("loop_check_base", HERE / "test-task-loop-check.py")
base.setUpModule()
tp = base.tp
MARK = "all agents done"


def agent(name, tasks, final=None, **extra):
	"""A registry entry of kind agent."""
	entry = {"kind": "agent", "agent": name, "tasks": list(tasks), "added": "2026-12-14 10:00:00"}
	if final:
		entry["final"] = final
	entry.update(extra)
	return entry


class CloseReminder(unittest.TestCase):
	"""Fixtures: T1..T7 of the base ledger plus T11 (all done), T12 (one running), T13 held, T14 review, T15 pre-release."""
	def setUp(self):
		"""Add the extra tasks, progress rows and registry entries."""
		base.LoopPush.setUp(self)
		self.posts = []
		self.master.read_inbox = lambda: (self.posts, 0)
		extra = [(11, "open"), (12, "open"), (13, "paused: later"), (14, "open"), (15, "DONE, PRE-RELEASE"), (16, "open")]
		path = self.root / "docs/open-tasks.md"
		text = path.read_text().replace("## Done", "".join("### T%d | task\n- Status: %s\n" % e for e in extra) + "## Done")
		path.write_text(text)
		with contextlib.closing(sqlite3.connect(self.root / "task_progress.db", isolation_level=None)) as db:
			db.executemany("INSERT INTO task_progress(task_id,state,updated_at,importance) VALUES(?,?,?,?)",
			               [(11, "in_progress", 990, "high"), (12, "in_progress", 990, "high"), (14, "review", 990, "high"),
			                (16, "idle", 990, "high")])
		self.set_agents([agent("jobA", [11], "STATUS: DONE"), agent("jobB", [11], "STATUS: DONE"),
		                 agent("jobC", [12], "STATUS: DONE"), agent("jobD", [12]),
		                 agent("jobE", [13], "STATUS: DONE"), agent("jobF", [14], "STATUS: DONE"),
		                 agent("jobG", [15], "STATUS: DONE")])

	run_in = base.LoopPush.run_in
	run_clock = base.Hardening.run_clock
	inbox = base.Hardening.inbox

	def set_agents(self, agents):
		"""Write the agent registry."""
		(self.root / "procs.json").write_text(json.dumps(agents))

	def reminders(self, lines=None):
		"""The close-reminder lines of the prompt hook (or of LINES)."""
		lines = self.run_in(self.prompt, "hi", {})[0] if lines is None else lines
		return [l for l in lines or () if MARK in l]

	def test_all_done_gives_line_naming_agents(self):
		"""All linked agents finished -> one line with the task, the agents and the commands."""
		(line,) = self.reminders()
		self.assertTrue(line.startswith("task loop: T11: all agents done (jobA, jobB) -> close it: t-done 11 / t-prerelease 11"))
		self.assertIn("t-est 11 --state blocked|review", line)
		self.assertTrue(tp._loop_blocking(line))

	def test_running_held_review_and_prerelease_get_none(self):
		"""One agent still running, paused, pre-release and review tasks: no line."""
		text = "\n".join(self.reminders())
		for tid in (12, 13, 14, 15, 16):
			self.assertNotIn("T%d:" % tid, text)

	def test_no_stalled_line_for_the_task(self):
		"""The stalled line never fires for T11 (its agents finished long ago)."""
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertFalse(any("task T11 stalled" in l for l in lines), lines)

	def test_stop_hook_blocks_once_per_gap(self):
		"""The stop hook carries the line, and does not repeat it within the stop gap."""
		self.assertEqual(len(self.reminders(self.run_in(self.stop, {})[0] or [])), 1)
		self.assertEqual(self.reminders(self.run_in(self.stop, {})[0] or []), [])

	def test_background_loop_posts_it_once(self):
		"""`task-loop run` posts the line once, not on every round."""
		self.run_clock(["run"], until=1100, interval=20)
		posts = [p["text"] for p in self.inbox() if MARK in p["text"]]
		self.assertEqual(len(posts), 1, posts)

	def test_completion_nudges_respect_activity_and_processes(self):
		"""The periodic loop nudges once per quiet agent and leaves the registry untouched."""
		for name, body, mtime in (("report", "DONE: The update is ready for review.\n", 500), ("final", "STATUS: DONE\nChecks follow\n", 500),
		                          ("live", "# Ready for review\n", 500), ("recent", "# Ready for review\n", 995),
		                          ("resumed", "STATUS: RUNNING\n", 700), ("handoff", "STATUS: HANDOFF\nnotes\n", 500)):
			path = self.root / (name + ".md")
			path.write_text(body)
			os.utime(path, (mtime, mtime))
		entries = [agent(name, [], status=name + ".md", added=100)
		           for name in ("report", "final", "live", "recent", "resumed", "handoff")]
		entries[2].update(pid=77, worker_pid=77, worker_lstart="start", native_stop={"time": 550})
		entries[4].update(pid=77, lstart="start", native_stop={"time": 550})
		entries += [agent("native", [], pid=77, added=100, native_stop={"time": 550}),
		            agent("background", [], pid=77, added=100, worker_pid=78, worker_lstart="start")]
		self.set_agents(entries)

		def background_ended():
			"""Report the worker as dead while leaving the fixture's master clock intact."""
			check = self.master.owner_state.side_effect
			self.master.owner_state.side_effect = lambda record: "dead" if record["pid"] == 78 else check(record)

		self.run_clock(["run"], until=1100, interval=20, events={1005: background_ended})
		posts = [p["text"].split()[1] for p in self.inbox() if "may have finished" in p["text"]]
		self.assertCountEqual(posts, ["report", "final", "native", "background"])
		self.assertEqual(json.loads((self.root / "procs.json").read_text()), entries)

	def test_completion_nudges_can_be_disabled(self):
		"""The completion setting disables the periodic inbox reminder."""
		self.set_agents([agent("background", [], added=100, worker_exit=500)])
		self.master.CONFIG["task_loop"] = {"completion_nudges": False, "interval_seconds": 20}
		self.run_clock(["run"], until=1100)
		self.assertFalse(any("may have finished" in p["text"] for p in self.inbox()))

	def test_idle_task_without_agents_keeps_old_behaviour(self):
		"""T16 has no agent: it stays pending and gets no close line; a running agent removes the line."""
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertTrue(any("start " in l and "T16" in l for l in lines), lines)
		self.set_agents([agent("jobA", [11], "STATUS: DONE"), agent("jobB", [11])])
		self.assertEqual(self.reminders(), [])

	def test_state_silences_and_done_removes(self):
		"""t-est --state blocked/review silences the line; done tasks are covered by the unclosed line instead."""
		for state in ("blocked", "review", "done"):
			with contextlib.closing(sqlite3.connect(self.root / "task_progress.db", isolation_level=None)) as db:
				db.execute("UPDATE task_progress SET state=? WHERE task_id=11", (state,))
			self.assertEqual(self.reminders(), [], state)

	def test_orphaned_agent_gets_no_close_line(self):
		"""An orphaned agent (session gone, no final STATUS) returns its task to pending: no close line."""
		self.set_agents([agent("jobA", [11], pid=777, lstart="x")])
		self.master.proc_alive = lambda e: False
		self.assertEqual(self.reminders(), [])

	def test_handed_off_agent_asks_for_its_successor(self):
		"""`STATUS: HANDOFF`: the prompt hook asks for the successor; no close line, the task is not offered as pending."""
		self.handed_off()
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertEqual(len([l for l in lines if "brief jobA --continue" in l]), 1, lines)
		self.assertEqual(self.reminders(lines), [])
		self.assertFalse(any("start " in l and "T16" in l and "jobA" not in l for l in lines), lines)

	def handed_off(self):
		"""One agent of T16 in the handoff state."""
		(self.root / "jobA.md").write_text("# jobA\nSTATUS: HANDOFF\n")
		self.set_agents([agent("jobA", [16], status="jobA.md")])

	def test_background_loop_asks_for_the_successor(self):
		"""`task-loop run` posts the handoff line once, not on every round."""
		self.handed_off()
		self.run_clock(["run"], until=1100, interval=20)
		self.assertEqual(len([p for p in self.inbox() if "brief jobA --continue" in p["text"]]), 1, self.inbox())

	def test_link_by_progress_writer(self):
		"""An agent linked only by `t-est --by` (updated_by) counts as the task's agent."""
		with contextlib.closing(sqlite3.connect(self.root / "task_progress.db", isolation_level=None)) as db:
			db.execute("UPDATE task_progress SET updated_by='jobZ' WHERE task_id=16")
		self.set_agents([agent("jobZ", [], "STATUS: DONE")])
		self.assertTrue(any("T16: all agents done (jobZ)" in l for l in self.reminders()))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

"""Task loop close reminder: an open task whose linked agents all finished gets one "all agents done" line in the
prompt hook, the stop hook and the snapshot; running agents, held and terminal tasks and silenced states get none. ROOT = argv[1]."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = Path(__file__).resolve().parent
base = tkit.load_path("loop_check_base", HERE / "test-task-loop-check.py")
base.setUpModule()
tp = base.tp
MARK = "agents done"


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
		base.lf.append(self.book.path, [dict(kind="t", event="add", id=tid, title="task") for tid in range(11, 17)],
		               dict(kind="t", event="pause", id=13, reason="later"), dict(kind="t", event="prerelease", id=15))
		self.book.seed([(11, "in_progress", 990, "high"), (12, "in_progress", 990, "high"), (14, "review", 990, "high"),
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
		self.assertEqual(line, "T11: agents done (jobA, jobB): close or next step.")
		self.assertTrue(tp._loop_blocking(line))

	def test_running_held_review_and_prerelease_get_none(self):
		"""One agent still running, paused, pre-release and review tasks: no line."""
		text = "\n".join(self.reminders())
		for tid in (12, 13, 14, 15, 16):
			self.assertNotIn("T%d:" % tid, text)

	def test_no_stalled_line_for_the_task(self):
		"""The stalled line never fires for T11 (its agents finished long ago)."""
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertFalse(any("T11 stalled" in l for l in lines), lines)

	def test_stop_hook_blocks_once_per_gap(self):
		"""The stop hook carries the line, and does not repeat it within the stop gap."""
		self.assertEqual(len(self.reminders(self.run_in(self.stop, {})[0] or [])), 1)
		self.assertEqual(self.reminders(self.run_in(self.stop, {})[0] or []), [])

	def test_background_loop_posts_it_once(self):
		"""`task-loop run` posts the line once, not on every round."""
		self.run_clock(["run"], until=1100, interval=20)
		posts = [p["text"] for p in self.inbox() if MARK in p["text"]]
		self.assertEqual(len(posts), 1, posts)

	def lost_record(self, mark, age):
		"""Post the reminder with MARK, lose its record, start the loop again with the inbox post AGE seconds old.
		-> (posted again, age of the new record)."""
		self.master.CONFIG["task_loop"]["nudges"] = {"ready": {"seconds": 120}}	# differs from repeat_seconds
		now = 200000
		record, inbox = self.root / tp.NOTIFIED_FILE, self.root / "inbox.jsonl"
		for path in (record, inbox):
			if path.exists():
				path.unlink()
		self.posts = []
		self.run_clock(["run"], until=1010, interval=20)
		post = next(p for p in self.inbox() if mark in p["text"])
		record.unlink()
		inbox.unlink()
		self.posts = [dict(post, ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - age)))]
		self.run_clock(["run"], start=now, until=now + 10, interval=20)
		seen = json.loads(record.read_text())
		return any(p["text"] == post["text"] for p in self.inbox()), now - seen[post["text"]]

	def test_restart_takes_the_time_of_the_post(self):
		"""A post within the line's own repeat period is not sent again and is recorded with its own time; an older one or one
		from the future is sent again."""
		for age, again in ((100, False), (130, True), (-172800, True)):
			with self.subTest(age=age):
				self.assertEqual(self.lost_record("Start T", age), (again, 0 if again else age))

	def test_restart_keeps_an_agent_nudge_for_a_day(self):
		"""A finished-agent nudge found in the inbox is not sent again for 24 h from its post."""
		self.set_agents([agent("mixed", [12], "STATUS: DONE", done=True)])
		for age, again in ((2000, False), (86401, True)):
			with self.subTest(age=age):
				self.assertEqual(self.lost_record("mixed finished", age), (again, 0 if again else age))

	def test_finished_nudge_skips_prerelease(self):
		"""Finished-agent reminders name only actionable tasks, even with missing or ledger-origin progress."""
		self.book.seed([(17, "in_progress", 990, "high")])
		self.book.update(17, state="in_progress", origin="ledger", now=990)
		base.lf.append(self.book.path, dict(kind="t", event="prerelease", id=17))
		self.set_agents([agent("closed", [15, 17, 8], "STATUS: DONE", done=True),
		                 agent("mixed", [15, 17, 8, 12], "STATUS: DONE", done=True)])
		expected = ["mixed finished, T12 open: review, t-done or follow up."]
		with self.subTest(delivery="snapshot"):
			(_, lines), _ = self.run_in(tp._loop_snapshot, self.api, self.master, self.owner)
			self.assertEqual([line for line in lines if " finished, " in line], expected)
		with self.subTest(delivery="inbox"):
			self.run_clock(["run"], until=1040, interval=20)
			self.assertEqual([p["text"] for p in self.inbox() if " finished, " in p["text"]], expected)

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
		posts = [p["text"].split()[0] for p in self.inbox() if "may be done" in p["text"]]
		self.assertCountEqual(posts, ["report", "final", "native", "background"])
		self.assertEqual(json.loads((self.root / "procs.json").read_text()), entries)

	def test_completion_nudges_can_be_disabled(self):
		"""The completion setting disables the periodic inbox reminder."""
		self.set_agents([agent("background", [], added=100, worker_exit=500)])
		self.master.CONFIG["task_loop"] = {"completion_nudges": False, "interval_seconds": 20}
		self.run_clock(["run"], until=1100)
		self.assertFalse(any("may be done" in p["text"] for p in self.inbox()))

	def test_idle_task_without_agents_keeps_old_behaviour(self):
		"""T16 has no agent: it stays pending and gets no close line; a running agent removes the line."""
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertTrue(any(l.startswith("Start ") and "T16" in l for l in lines), lines)
		self.set_agents([agent("jobA", [11], "STATUS: DONE"), agent("jobB", [11])])
		self.assertEqual(self.reminders(), [])

	def test_state_silences_and_done_removes(self):
		"""t-est --state blocked/review silences the line; done tasks are covered by the unclosed line instead."""
		for state in ("blocked", "review", "done"):
			self.book.update(11, state=state)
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
		self.assertFalse(any(l.startswith("Start ") and "T16" in l for l in lines), lines)

	def handed_off(self):
		"""One agent of T16 in the handoff state."""
		(self.root / "jobA.md").write_text("# jobA\nSTATUS: HANDOFF\n")
		self.set_agents([agent("jobA", [16], status="jobA.md")])

	def test_background_loop_asks_for_the_successor(self):
		"""`task-loop run` posts the handoff line once, not on every round."""
		self.handed_off()
		self.run_clock(["run"], until=1100, interval=20)
		self.assertEqual(len([p for p in self.inbox() if "brief jobA --continue" in p["text"]]), 1, self.inbox())

	def test_handoff_actions_are_independent(self):
		"""Only the exact run's token count and a verified, explicit successor settle their respective actions."""
		self.handed_off()
		first = agent("jobA", [16, 15], status="jobA.md", run_id="one")
		second = agent("jobB", [16], "STATUS: DONE", status="jobB.md", continues=["./jobA.md"])
		self.master.agent_runs = lambda: [dict(run_id="one", tokens=0), dict(run_id="two", seconds=10),
		                                  dict(project_id="other", run_id="two", tokens=12)]
		for run, successor, tokens, follow in (
				("one", second, False, False),
				("two", second, True, False),
				("one", dict(second, final="", worker_pid=77, worker_lstart="start"), False, False),
				("one", dict(second, continues=[]), False, True),
				("one", dict(second, project_id="other"), False, True),
				("one", dict(second, final="STATUS: FAILED"), False, True),
				("two", dict(second, final="", done=True), True, True)):
			with self.subTest(run=run, successor=successor):
				self.set_agents([dict(first, run_id=run), successor])
				(_, lines), _ = self.run_in(tp._loop_snapshot, self.api, self.master, self.owner)
				notes = [line for line in lines if line.startswith("jobA handed off")]
				self.assertEqual(len(notes), int(tokens or follow))
				if notes:
					self.assertIn("T16 open", notes[0])
					self.assertEqual("agent-done jobA" in notes[0], tokens)
					self.assertEqual("brief jobA --continue" in notes[0], follow)

	def test_handoff_inbox_skips_resolved_tasks(self):
		"""A measured handoff without tasks still needs a successor, while closed and pre-release tasks need neither step."""
		self.master.agent_runs = lambda: [dict(run_id="one", tokens=12)]
		self.set_agents([agent("jobA", [], "STATUS: HANDOFF", run_id="one"),
		                 agent("jobB", [15, 8], "STATUS: HANDOFF")])
		self.run_clock(["run"], until=1100, interval=20)
		notes = [p["text"] for p in self.inbox() if "handed off" in p["text"]]
		self.assertEqual(len(notes), 1)
		self.assertIn("brief jobA --continue", notes[0])
		self.assertNotIn("agent-done", notes[0])

	def test_link_by_progress_writer(self):
		"""An agent linked only by `t-est --by` (updated_by) counts as the task's agent."""
		self.book.update(16, actor="jobZ")
		self.set_agents([agent("jobZ", [], "STATUS: DONE")])
		self.assertTrue(any("T16: agents done (jobZ)" in l for l in self.reminders()))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

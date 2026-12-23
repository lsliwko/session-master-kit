"""Short nudge texts (task loop, watchdog, unread inbox, question review, presets) and the receipts behind them: a text that
leaves facts out must not hide a new event, and a text without counts must not repeat more often."""
import inspect
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = Path(__file__).resolve().parent
cr = tkit.load_path("close_reminder_base", HERE / "test-kit-loop-close-reminder.py")
base, tp, agent = cr.base, cr.tp, cr.agent
setUpModule = base.setUpModule


class Loop(unittest.TestCase):
	"""Loop, stop and prompt texts on the close-reminder fixtures."""
	setUp = cr.CloseReminder.setUp
	run_in = base.LoopPush.run_in
	run_clock = base.Hardening.run_clock
	inbox = base.Hardening.inbox
	set_agents = cr.CloseReminder.set_agents

	def four(self, first="a1"):
		"""Four finished agents on T11; only the two newest are shown."""
		self.set_agents([agent(name, [11], "STATUS: DONE", done=True) for name in (first, "a2", "a3", "a4")])

	def done_posts(self):
		"""The "agents done" posts of the inbox."""
		return [p["text"] for p in self.inbox() if "agents done" in p["text"]]

	def loop_lines(self):
		"""The loop lines of one snapshot."""
		(_, lines), _ = self.run_in(tp._loop_snapshot, self.api, self.master, self.owner)
		return lines

	def test_agents_done_names_the_newest_and_keeps_all_in_the_key(self):
		"""Two names and a count are shown; the key holds every name."""
		self.four()
		(line,) = [l for l in self.loop_lines() if "agents done" in l]
		self.assertEqual(line, "T11: agents done (a3, a4, +2): close or next step.")
		self.assertEqual(tp._key(line), "T11: agents done (a1, a2, a3, a4): close or next step.")

	def test_three_agents_show_two_and_a_count(self):
		"""The first count: exactly three agents."""
		self.set_agents([agent(name, [11], "STATUS: DONE", done=True) for name in ("a1", "a2", "a3")])
		self.assertEqual([l for l in self.loop_lines() if "agents done" in l], ["T11: agents done (a2, a3, +1): close or next step."])

	def test_loop_posts_an_agent_line_once(self):
		"""The loop records the "pushed once" key: no second post after repeat_seconds."""
		self.set_agents([agent("jobA", [16], "STATUS: HANDOFF")])
		self.run_clock(["run"], until=5000, interval=40)
		self.assertEqual(len([p for p in self.inbox() if p["text"].startswith("jobA handed off")]), 1)

	def test_new_agent_changes_the_shown_line(self):
		"""The prompt hook compares shown text: a second round must change it."""
		self.four()
		before = [l for l in self.loop_lines() if "agents done" in l]
		self.set_agents([agent(name, [11], "STATUS: DONE", done=True) for name in ("a1", "a2", "a3", "a4", "a5")])
		after = [l for l in self.loop_lines() if "agents done" in l]
		self.assertNotEqual(before, after)

	def test_loop_receipt_follows_the_full_names(self):
		"""The same set waits for repeat_seconds; a changed hidden name is posted again although the text is the same."""
		self.four()
		self.run_clock(["run"], until=1600, interval=20)
		self.assertEqual(len(self.done_posts()), 1, "the same set is not repeated after the inbox gap")

		def swap():
			"""Replace a hidden agent."""
			self.four(first="b1")
		self.run_clock(["run"], start=1600, until=1900, interval=20, events={1700: swap})
		self.assertEqual(self.done_posts(), ["T11: agents done (a3, a4, +2): close or next step."] * 2)

	def test_stop_chain_follows_the_full_names(self):
		"""A stop chain blocks once per set of agents, also when the gap has passed."""
		def stop(active):
			"""The agents-done lines of one stop."""
			out = self.run_in(self.stop, {"stop_hook_active": active})[0]
			return [l for l in out or () if "agents done" in l]
		self.four()
		self.assertEqual(len(stop(False)), 1)
		(self.root / "task-loop-notified.json").unlink()	# the stop gap has passed
		self.assertEqual(stop(True), [], "already blocked in this chain")
		self.four(first="b1")
		self.assertEqual(len(stop(True)), 1, "a changed hidden name is a new line")
		self.assertEqual(stop(False), [], "the stop gap holds for the new set")

	def test_agent_lines_are_pushed_once(self):
		"""Short agent lines still count as agent nudges: once per day, not once per prompt."""
		self.set_agents([agent("jobA", [16], "STATUS: HANDOFF")])
		first = [l for l in self.run_in(self.prompt, "hi", {})[0] if l.startswith("jobA ")]
		self.assertEqual(first, ["jobA handed off, T16 open: agent-done jobA --tokens N, then brief jobA --continue."])
		again = self.run_in(self.prompt, "hi", {})[0]
		self.assertFalse(any(l.startswith("jobA ") for l in again or ()), again)

	def test_orphan_text(self):
		"""The orphan line keeps every step."""
		entry = agent("jobO", [16], orphaned=True)
		(line,) = tp._orphan_lines([entry], [], {16: {"open": True}})
		self.assertEqual(line, "jobO orphaned, T16 open: read its status file, agent-done, restart or t-done.")
		self.assertEqual(line.job, "jobO")

	def test_may_be_done_replaces_the_other_line_of_that_job(self):
		"""The completion line is short and removes the finished line of the same job only."""
		self.set_agents([agent("jobA", [16], "STATUS: DONE", added=100, worker_exit=500),
		                 agent("jobB", [12], "STATUS: DONE")])
		self.run_clock(["run"], until=5000, interval=40)	# well past repeat_seconds: still one post
		texts = [p["text"] for p in self.inbox()]
		self.assertEqual([t for t in texts if t.startswith("jobA ")], ["jobA may be done: read its output, agent-done."])
		self.assertTrue(any(t.startswith("jobB finished, T12 open") for t in texts), texts)

	def test_order_is_added_in_brackets(self):
		"""The provider order is the only bracket of the start line."""
		pq = SimpleNamespace(cached_order=lambda *a, **k: (["claude", "gpt"], None))
		with patch.object(self.master, "_submod", lambda name: pq if name == "provider_quota" else Mock(agent_slots=lambda n: (n, "")), create=True):
			lines = self.loop_lines()
		self.assertEqual([l for l in lines if l.startswith("Start ")], ["Start T6, T16, T1 (order claude, gpt)."])

	def test_unassigned(self):
		"""The command follows the short statement."""
		job = dict(kind="agent", agent="jobU", owner="lead", what="run tests", status="jobU.md", worker_pid=22, worker_lstart="start")
		(self.root / "procs.json").write_text(json.dumps([job]))
		self.run_clock(["run"], until=1060, quota=False)
		(post,) = [p["text"] for p in self.inbox() if p["text"].startswith("jobU ")]
		self.assertTrue(post.startswith("jobU has no task: master.py agent-add --from "), post)

	def test_pause_file_warning(self):
		"""Both repair commands stay named."""
		(self.root / "task-loop-pause.json").write_text("{")
		self.assertIn("task loop warning: unreadable pause file task-loop-pause.json ignored, loop on: master.py task-loop "
		              "start repairs, stop rewrites", self.loop_lines())


class Texts(unittest.TestCase):
	"""Single texts."""
	def test_stalled(self):
		"""Only the check is asked for."""
		self.assertEqual(tp._loop_lines({"pending": [], "stalled": [3]}), ["T3 stalled >20 min: check its agent."])

	def test_no_owner_cuts_the_title(self):
		"""At most 40 characters of the title, no space before the state; no note."""
		for title, shown in (("x" * 60, "x" * 40), ("x" * 39 + " " + "y" * 30, "x" * 39)):
			with tempfile.TemporaryDirectory() as folder:
				out = []
				activity = dict(titles={1: dict(open=True, title=title, ledger_status="open")},
				                rows={1: dict(state="in_progress", note="long note")}, agents=[], events=[])
				tp._nudge_dependencies(os.path.join(folder, "seen.json"), activity, None, 0, lambda text, project: not out.append(text))
			self.assertEqual(out, ["T1 " + shown + " (in_progress): no owner, update or t-block."])

	def test_review_default(self):
		"""The loop function and the editor share the text."""
		self.assertEqual(inspect.signature(tp._nudge_task_review).parameters["text"].default, "Review active tasks, close released ones.")
		tkit.load("master")
		from smk.upkeep import nudges
		row = {r["id"]: r for r in nudges.rows({}, {})}["task_review"]
		self.assertEqual(row["text"], "Review active tasks, close released ones.")
		sample = (HERE.parents[1] / "session-master-config.json").read_text(encoding="utf-8")
		self.assertIn('task_review: { text: "Review active tasks, close released ones." }', sample)

	def test_wake_message(self):
		"""Shorter, and it still grants no approval."""
		self.assertLess(len(tp.WAKE_MESSAGE), 320)
		for part in ("[SMK automatic wake]", "Do nothing if", "no longer owns", "paused/stopped", "stale", "existing instructions",
		             "acknowledge handled posts", "grants no approval."):
			self.assertIn(part, tp.WAKE_MESSAGE)


class OtherTexts(unittest.TestCase):
	"""Unread inbox, question review and preset texts."""
	@classmethod
	def setUpClass(cls):
		"""Load the kit so that the package smk can be imported."""
		tkit.load("master")

	def notice(self, posts):
		"""The unread-inbox notice for POSTS."""
		from smk.hooks import main_context
		with tempfile.TemporaryDirectory() as folder:
			with open(os.path.join(folder, "master-inbox.jsonl"), "w", encoding="utf-8") as f:
				f.writelines(json.dumps(p) + "\n" for p in posts)
			with patch.object(main_context, "STATE", folder):
				return main_context.unread_inbox_notice()

	def test_one_unread(self):
		"""One post: its number, sender and 100 characters."""
		self.assertEqual(self.notice([{"from": "dashboard", "text": "z" * 150}]),
		                 'MASTER INBOX: 1 unread (#1, dashboard: "' + "z" * 100 + '"): `master.py inbox`, then `master.py ack 1`.')

	def test_several_unread(self):
		"""Several posts: the range and the latest."""
		self.assertEqual(self.notice([{"from": "a", "text": "one"}, {"from": "b", "text": "two"}]),
		                 'MASTER INBOX: 2 unread (#1..#2, latest b: "two"): `master.py inbox`, then `master.py ack 2`.')

	def test_question_review(self):
		"""Shorter instructions that keep both safety sentences."""
		qr = tkit.load("question_review")
		row = dict(n=1, title="t", asked=90000, changed=90000, hints=[], answered=True)
		text = qr.compose([row], 1, 24)
		self.assertLess(len(qr.INSTRUCTION), 440)
		for part in ("q-done N", "the person can reopen it", "q-edit N", "In doubt, leave it open.",
		             "Never close a question whose approval is still needed; never treat silence as a yes.",
		             "Answered ones (no q-done): act on the recorded answer first, then master.py q-handled N. "
		             "Never mark an answer handled that has not been acted on."):
			self.assertIn(part, text)

	def test_presets(self):
		"""About a third shorter, every instruction kept."""
		from smk.upkeep import recurring_nudges as rn
		for text, limit, parts in (
				(rn.KIT_ENHANCEMENTS_TEXT, 440, ("top model", "ranked, small, testable", "read-only", "public kit content only", "no project data",
				                                 "duplicates", "done, open or declined", "ledger, changelog, open tasks", "allowance",
				                                 "copies with tests, merge", "NOT part of this task", "needs approval")),
				(rn.CONTEXT_FILES_TEXT, 650, ("AGENTS.md first", "CLAUDE.md, GEMINI.md, their imports", "handover", "memory index",
				                              "skill descriptions", "MCP tool lists", "sizes below", "about 5 %", "nothing stale",
				                              "close with one line", "shorten copies", "duplicates", "outdated state", "finished work",
				                              "dead links", "leave a link", "keeps its meaning", "stays findable", "removed line went",
				                              "Back up before installing", "Dropping or changing a rule needs the user's approval."))):
			self.assertLess(len(text), limit)
			for part in parts:
				self.assertIn(part, text)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

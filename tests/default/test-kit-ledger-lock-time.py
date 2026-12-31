#!/usr/bin/env python3
"""What a ledger write does while it holds the lock: checks draw no list, charges and the questions of an answer are worked out before it.
Each short way gives the same records and lists as the long one, also when another writer comes between.
Usage: python3 test-kit-ledger-lock-time.py [KIT_ROOT]"""
from contextlib import redirect_stderr, redirect_stdout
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
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
DAY = "2026-01-02"


def fact(kind, n, event, **fields):
	"""One ledger fact as the replay reads it."""
	return dict(kind=kind, id=n, event=event, date=DAY, ts=DAY + "T10:00:00+00:00", **fields)


# waits for questions, tasks, jobs, dates, versions and actions, and everything that ends or changes them
HISTORY = [
	fact("q", 1, "add", title="One", text="First?", asked=DAY), fact("q", 2, "add", title="Two", text="Second?", asked=DAY),
	fact("t", 1, "add", title="A", text="a", on=["Q1"]), fact("t", 2, "add", title="B", text="b", on=["T1", "Q2"]),
	fact("t", 3, "add", title="C", text="c", on=["date 2020-01-01", "agent nobody"]), fact("t", 4, "add", title="D", text="d"),
	fact("t", 4, "block", on=["author pay once", "version 999.0.0"], reason="later"), fact("t", 5, "add", title="E", text="e"),
	fact("t", 4, "tokens", tokens=5, seconds=2, agent="worker"), fact("t", 5, "status", text="doing: half"),
	fact("q", 1, "answer", text="Yes", answer_id="1", stays=True), fact("t", 1, "wait_release"),
	fact("t", 4, "dep_done", key="pay"), fact("t", 2, "pause", reason="stop"), fact("t", 5, "prerelease", reason="built"),
	fact("q", 1, "reply", text="Really?", ask=True), fact("q", 2, "merge", into=1), fact("t", 2, "resume"),
	fact("t", 1, "done", text="ready"), fact("t", 5, "resume"), fact("t", 5, "block", on=["Q7", "T2"]), fact("t", 1, "reopen"),
	fact("q", 1, "answer", text="Yes", answer_id="2", stays=True), fact("t", 3, "set", title="C2", on=[]), fact("t", 4, "postrelease"),
	fact("t", 5, "done", text="ready"),
]


class LockTime(unittest.TestCase):
	"""The real commands and the real lock on a private ledger."""

	@classmethod
	def setUpClass(cls):
		"""Load the kit and the progress plugin for a temporary project."""
		scratch = tempfile.TemporaryDirectory()
		cls.addClassCleanup(scratch.cleanup)
		cls.root = Path(scratch.name)
		cls.path = cls.root / "ledger.jsonl"
		cls.lists = [cls.root / "tasks.md", cls.root / "questions.md"]
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=scratch.name, SESSION_MASTER_DIR=scratch.name, MASTER_LEDGER_FILE=str(cls.path),
		                 MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1", MASTER_TASKS_FILE=str(cls.lists[0]), MASTER_QUESTIONS_FILE=str(cls.lists[1]))
		env.start()
		cls.addClassCleanup(env.stop)
		import master
		cls.master = master
		cls.ledger = master._submod("ledger")
		from smk.agents import registry
		from smk.ledger import append, notices, records, replay, revisions, store, views
		cls.registry, cls.append, cls.notices, cls.records = registry, append, notices, records
		cls.replay, cls.revisions, cls.store, cls.views = replay, revisions, store, views
		spec = importlib.util.spec_from_file_location("progress", ROOT / "examples/plugins/task_progress.py")
		cls.plugin = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(cls.plugin)

	def setUp(self):
		"""An empty ledger, no agents, and this process as the master."""
		plugins = [{"state": "loaded", "task_progress": self.plugin}]
		for scope in (patch.dict(sys.modules, {"__main__": self.master}), redirect_stdout(StringIO()), redirect_stderr(StringIO()),
		              patch.multiple(self.master, session_pid=Mock(return_value=3), master_blocks=Mock(return_value=None), read_lock=Mock(return_value={}),
		                             current_fence_token=Mock(return_value=8), plugin_event=Mock(), load_plugins=Mock(return_value=plugins),
		                             post=Mock(), ack_matching=Mock())):
			scope.__enter__()
			self.addCleanup(scope.__exit__, None, None, None)
		self.empty()

	def empty(self):
		"""Start the ledger again."""
		self.path.write_bytes(b"")
		tkit.drop_ledger_database(self.path)	# accept the emptied file
		(self.root / "procs.json").write_text("[]", encoding="utf-8")

	def fill(self):
		"""T1 waits for Q1, T2 for T1, T3 for nothing."""
		self.ledger.q_add("Which one?", title="First")
		for title, after in (("One", "Q1"), ("Two", "T1"), ("Three", None)):
			self.ledger.t_add(title, title, after=after)

	def calls(self, module, name):
		"""Record for each call of MODULE.NAME whether the ledger lock was held."""
		held, real = [], getattr(module, name)

		def noted(*args, **kw):
			held.append(bool(self.store._LEDGER_LOCK_HELD[0]))
			return real(*args, **kw)
		patcher = patch.object(module, name, noted)
		patcher.start()
		self.addCleanup(patcher.stop)
		return held

	def test_checks_draw_no_list(self):
		"""Status, completion, dependency and answer checks leave out what only a list shows."""
		self.fill()
		drawn = self.calls(self.replay.timing, "task_spans")
		for ev in (fact("t", 3, "status", text="doing"), fact("t", 3, "pause"), fact("t", 3, "resume"), fact("t", 2, "block", on=["T3"], reason=""),
		           fact("t", 3, "done", text="ready"), fact("q", 1, "answer", text="Yes", answer_id="1", stays=True)):
			with self.subTest(ev["event"]):
				self.append.ledger_append([ev])
				self.assertNotIn(True, drawn)
		with self.assertRaisesRegex(self.master.KitError, "T3 is not open"):
			self.append.ledger_append([fact("t", 3, "status", text="late")])
		self.append.ledger_append([fact("t", 1, "block", on=["T2"], reason="")])
		with self.assertRaisesRegex(self.master.KitError, "circle"):
			self.append.ledger_append([fact("t", 2, "block", on=["T1"], reason="")])

	def test_checks_say_what_the_lists_say(self):
		"""After every step of a history: the same open tasks, states, waits, dependencies and announced releases."""
		def read(events, **kw):
			waits, needs, told = {}, {}, set()
			opened = self.replay.ledger_replay("t", events, waits=waits, dependencies=needs, announced=told, **kw)[0]
			return [(self.ledger.t_num(b), self.replay.is_prerelease(b)) for b in opened], waits, needs, told

		def stored(events, **kw):
			waits = {}
			opened = self.replay.ledger_replay("t", events, waits, **kw)[0]
			return [(self.ledger.t_num(b), self.replay.is_prerelease(b)) for b in opened], waits
		seen = set()
		for end in range(len(HISTORY) + 1):
			with self.subTest(end=end):
				events = HISTORY[:end]
				self.assertEqual(read(events, checks_only=True), read(events))
				self.assertEqual(stored(events, checks_only=True), stored(events))
				seen.update((bool(w["remaining"]), bool(w["questions"]), w["paused"]) for w in read(events)[2].values())
		self.assertGreaterEqual(len(seen), 4)	# the history does reach different answers

	def charge(self, name="worker", run="r1"):
		"""The end of a run on T3 with its measurements."""
		saved = {}
		entry = dict(kind="agent", agent=name, tasks=[3], run_id=run, done=True)
		self.registry.token_ledger_append(name, dict(agent=name, tokens=50, seconds=7, time=DAY + "T10:00:00Z"), [3], run_id=run, charge=True,
		                                  entry=entry, entries=[entry], saved=saved)
		return saved

	def test_a_charge_reads_the_facts_before_the_lock(self):
		"""The facts are worked out before the lock, and the record is byte for byte the one of the long way."""
		results = []
		for prepared in (True, False):
			self.empty()
			with patch.object(self.store, "ts_now", return_value=DAY + "T10:00:00+00:00"):
				self.fill()
				if prepared:
					held = self.calls(self.records, "facts")
					saved = self.charge()
					self.assertNotIn(True, held)
				else:
					with patch.object(self.store, "shared_facts", side_effect=OSError("not readable now")):
						saved = self.charge()
			events = [{k: v for k, v in ev.items() if k != "batch"} for ev in saved["events"]]	# the batch name is a time
			results.append((self.path.read_bytes().splitlines()[-1], saved["tokens"], events))
		self.assertEqual(results[0], results[1])
		self.assertEqual(saved["tokens"][0]["tokens"], 50)

	def test_a_run_charged_meanwhile_is_not_charged_again(self):
		"""Another process records the same run between the preparation and the lock."""
		self.fill()
		real, first = self.store.shared_facts, []

		def late():
			found = real()
			if not first:
				first.append(found)
				self.charge()
			return found
		with patch.object(self.store, "shared_facts", late):
			self.assertNotIn("tokens", self.charge())
		self.assertEqual(len(first), 1)
		usage = self.revisions.load(str(self.path)).values["R:r1/usage"]
		self.assertEqual((usage["tokens"], usage["seconds"]), (50, 7))
		self.assertEqual(sum(b"R:r1/usage" in line for line in self.path.read_bytes().splitlines()), 1)

	def test_an_exit_that_owns_no_progress_reads_no_titles(self):
		"""Only a run that still owns the progress of a task can change it at its end."""
		self.fill()
		entry = dict(kind="agent", agent="worker", tasks=[3], run_id="r1")
		with patch.object(self.plugin, "_facts", return_value={"active": True}):
			put = {}
			self.plugin.run_changes(self.revisions.load(str(self.path)), entry, put, ended=False)
		self.assertEqual(put["T3/progress"]["owner_run"], "r1")
		self.revisions.append(str(self.path), by="worker", project="home", ts=DAY + "T10:00:00Z", op="start", put=put)
		state, titles = self.revisions.load(str(self.path)), self.calls(self.plugin, "_load_ledger_titles")
		done = {"active": False, "state": "DONE", "line": "STATUS: DONE", "reason": ""}
		with patch.object(self.plugin, "_facts", return_value=done), patch.object(self.plugin, "_clean_worker_report", return_value=None):
			for run, changed in (("r2", False), ("r1", True)):
				put = {}
				self.plugin.run_changes(state, dict(entry, run_id=run), put, ended=True, entries=[entry])
				self.assertEqual((bool(put), bool(titles)), (changed, changed))

	def answer(self, between=None):
		"""Answer Q1; BETWEEN runs after the lists were prepared and before their lock. Returns the lock states of the question replays there."""
		real, held, replayed = self.store._with_ledger_lock, [], self.replay._replay

		def lock(fn, **kw):
			if fn.__name__ != "_do_write" or self.store._LEDGER_LOCK_HELD[0]:
				return real(fn, **kw)
			if between:
				action, self.between = self.between, None
				if action:
					action()

			def body():
				with patch.object(self.replay, "_replay", lambda kind, *a, **k: held.append(kind) or replayed(kind, *a, **k)):
					return fn()
			return real(body, **kw)
		self.between = between
		with patch.object(self.store, "_with_ledger_lock", lock):
			self.ledger.q_answer(1, "Yes")
		return held

	def written(self):
		"""The two lists as they are, then as a full write makes them."""
		before = [p.read_bytes() for p in self.lists]
		self.views.write_view("t", "q")
		return before, [p.read_bytes() for p in self.lists]

	def test_the_questions_of_an_answer_are_ready_before_the_lock(self):
		"""The tasks are worked out under the lock (they depend on the clock and on running jobs), the questions before it."""
		self.fill()
		self.assertEqual(self.answer(), ["t"])
		before, after = self.written()
		self.assertEqual(before, after)
		self.assertIn(b"Yes", after[1])
		self.assertNotIn(b"BLOCKED: waits for Q1", after[0])

	def test_a_writer_between_the_answer_and_its_lists(self):
		"""What was prepared is dropped and made again before the lock is taken, and the lists show both changes."""
		self.fill()
		self.assertEqual(self.answer(lambda: self.append.ledger_append([fact("q", 1, "set", title="Renamed")])), ["t"])
		before, after = self.written()
		self.assertEqual(before, after)
		self.assertIn(b"Q1 | Renamed", after[1])

	def test_the_same_message_twice_at_once(self):
		"""The second writer sees the message of the first under the lock and changes nothing."""
		self.fill()
		real, first = self.append.ledger_append, []

		def late(events, *args, **kw):
			if not first:
				first.append(real(events))	# the other process, after this one has looked
			return real(events, *args, **kw)
		with patch.object(self.append, "ledger_append", late), self.assertRaisesRegex(self.master.KitError, "already has this message"):
			self.notices.q_message(1, "Tested on both systems.")
		state = self.revisions.load(str(self.path))
		self.assertEqual(state.values["Q1"]["revision"], 2)
		self.assertEqual(json.loads(self.path.read_bytes().splitlines()[-1])["n"], 5)


if __name__ == "__main__":
	unittest.main()

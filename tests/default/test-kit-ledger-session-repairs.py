"""Repairs of the ledger and session modules: what an unlucky moment, a damaged record or a second process may not change. One test each."""
import atexit
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrepairs-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "CONTEXT_CAP", "FEEDBACK_"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", FEEDBACK_DIR=os.path.join(TMP, "feedback"))
M = tkit.load("master")
M._submod("ledger")
feedback = tkit.load("feedback-ledger")
from smk.base import platform_compat as PC  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.ledger import host, items, query_views, records, replay, revisions, seen, stats, store, timing  # noqa: E402
from smk.session import (agent_asks, docs_first, handover, home, inbox, keepawake, leases, locking, moot, processes, running,  # noqa: E402
                         script_runs, services, shared_queue)

SF = PC.state_files()
STAMP = "2026-01-02T10:00:00"


def folder():
	return tempfile.mkdtemp(dir=TMP)


def printed(fn, *args, **kw):
	"""What FN prints."""
	out = io.StringIO()
	with contextlib.redirect_stdout(out):
		fn(*args, **kw)
	return out.getvalue()


def unreadable_once(module, name, path):
	"""The next read of PATH through MODULE.NAME fails with an I/O error, later ones work."""
	real, failed = getattr(module, name), []

	def read(p, *args, **kw):
		if str(p) == str(path) and not failed:
			failed.append(p)
			raise OSError(5, "Input/output error")
		return real(p, *args, **kw)
	return mock.patch.object(module, name, read)


def ledger(*commands, legacy=False):
	"""A ledger state after COMMANDS; a list is one command with several events."""
	state = revisions.State()
	for command in commands:
		state.apply(records.command(state, command if isinstance(command, list) else [command], staged=True, legacy=legacy))
	return state


def q(n, event="add", **more):
	return dict(dict(kind="q", event=event, id=n, ts=STAMP), **more)


class Items(unittest.TestCase):
	"""The facts of single items say the same as the whole ledger."""

	def setUp(self):
		items._KEPT.clear()
		items._INDEX.clear()
		path = mock.patch.object(items.places, "ledger_path", return_value=os.path.join(TMP, "memory"))
		path.start()
		self.addCleanup(path.stop)

	def test_waits_follow_the_other_questions(self):
		"""A task waits for two questions; the second one lives on in a third, by a new version or by a merge."""
		for move in (dict(event="superseded", by=3), dict(event="merge", into=3)):
			for answered in (False, True):
				state = ledger(q(1, text="Choose"), q(2, text="Choose"), dict(kind="t", event="add", id=1, title="t", on=["Q1", "Q2"]),
				               q(3, text="Again"), q(2, **move),
				               *([q(3, "answer", text="Yes", answer_id="yes", stays=True)] if answered else []))
				with self.subTest(move["event"], answered=answered), mock.patch.object(revisions, "load", return_value=state):
					whole = {}
					replay.ledger_replay("t", records.active(state), dependencies=whole)
					self.assertEqual(items.waits_for(1)[1]["remaining"], whole[1]["remaining"])

	def test_a_summary_comes_from_one_restore(self):
		"""Another process writes between the look at the changed items and their projection."""
		base = [q(n, text="Choice") for n in (1, 2, 3)] + [dict(kind="t", id=1, event="add", title="t", on=["Q1"])]
		second = base + [dict(kind="t", id=2, event="add", title="t", on=["Q1"])]
		third = second + [[dict(kind="t", id=n, event="set", on=["Q3"]) for n in (1, 2)]]
		first, before, after = ledger(*base), ledger(*second), ledger(*third)
		with mock.patch.object(revisions, "load", return_value=first):
			items._refs()
		with mock.patch.object(revisions, "load", side_effect=[before, after, after]):
			found = items._refs()
		self.assertEqual(found, items._task_refs(records.facts(before)))


class Views(unittest.TestCase):
	def rows(self, now, **more):
		question = {"title": "Ask", "turn": "author", "project_id": "home"}
		values = {"Q1": question, "Q1/1": {"side": "master", "turn": "add", "ts": "2026-01-02T10:00:00", "text": "a"},
		          "Q2": dict(question), "Q2/1": {"side": "master", "turn": "add", "ts": "2026-01-02T10:00:00", "text": "b"}}
		values.update(more)
		made = query_views.rows(values, 1, now=time.mktime((2026, 1, 2, now, 0, 0, 0, 0, -1)))
		return {row[0]: row for row in made["v_questions"]}

	def test_a_merged_question_is_closed(self):
		merge = {"Q1/merge/3.0": {"into": 2, "ts": "2026-01-02T11:00:00", "order": [3, 0]}}
		self.assertEqual(self.rows(12)[1][4:6], ("open", "author"))
		for now in (12, 15):
			rows = self.rows(now, **merge)
			self.assertEqual(rows[1][4:6], ("closed", None))
			self.assertEqual(rows[1][10], 3600)	# it waited until the merge
			self.assertEqual((rows[2][4:6], rows[2][10]), (("open", "author"), (now - 10) * 3600))


class Counts(unittest.TestCase):
	def counted(self, *events):
		"""The questions line of the figures of today."""
		now = time.strftime("%Y-%m-%dT%H:%M:%S")
		events = [dict(dict(kind="q", ts=now), **ev) for ev in events]
		with mock.patch.object(store, "ledger_events", return_value=events), mock.patch.object(stats.replay, "ledger_replay", return_value=([], [])), \
		     mock.patch.object(stats.token_sums, "task_token_rows", return_value=[]):
			return printed(stats.ledger_stats).splitlines()[0]

	def test_closed_today(self):
		add, answer = dict(id=1, event="add", text="q"), dict(id=1, event="answer", text="a")
		stays = dict(answer, answer_id="x", stays=True)
		cases = {"answered, not closed": ([add, stays], 0), "closed after the answer": ([add, stays, dict(id=1, event="close")], 1),
		         "answer of an older ledger": ([add, answer], 1), "that one closed again": ([add, answer, dict(id=1, event="close")], 1),
		         "conversation of the author": ([dict(add, event="ask"), dict(id=1, event="reply", text="r"), dict(id=1, event="close")], 1),
		         "answer in a conversation": ([add, dict(id=1, event="followup", text="f"), answer], 0),
		         "superseded": ([add, dict(id=1, event="superseded", by=2)], 1)}
		for name, (events, closed) in cases.items():
			with self.subTest(name):
				self.assertIn(", %d closed today" % closed, self.counted(*events))


class StatusPaths(unittest.TestCase):
	def test_two_installations_with_one_job_name(self):
		timing._STATUS_PATHS.clear()
		found = []
		for repo in ("/one", "/two"):
			with host.read_scope(REPO=repo):
				found += timing._status_paths("job", lambda repo=repo: {"job": [repo + "/job.md"]})
		self.assertEqual(found, ["/one/job.md", "/two/job.md"])


class Database(unittest.TestCase):
	def test_two_first_uses_without_hard_links(self):
		"""The second process looks before the first one renames, and renames after a claim was saved."""
		import sqlite3
		work = folder()
		old, new = os.path.join(work, "old.sqlite"), os.path.join(work, "new.sqlite")
		with contextlib.closing(sqlite3.connect(old)) as con:
			con.execute("CREATE TABLE claims(path TEXT)")
			con.commit()
		seen_missing, go_on, real, threads = threading.Event(), threading.Event(), os.path.exists, []

		def exists(path):
			there = real(path)
			if path == new and threading.current_thread() in threads and real(old) and not there and waiting.is_set():
				seen_missing.set()
				go_on.wait(2)
			return there
		waiting = threading.Event()

		def no_link(part, name):
			waiting.set()	# the next look at NEW is the one before the rename
			raise OSError(1, "no hard links")
		with mock.patch.object(store.PC, "hard_link", no_link), mock.patch.object(store.os.path, "exists", exists), \
		     mock.patch.object(store.folders, "MAKE", True):
			slow = threading.Thread(target=store._carried_over, args=(old, new))
			threads.append(slow)
			slow.start()
			self.assertTrue(seen_missing.wait(25))
			at_lock, stopped, locked = threading.Event(), threading.Event(), SF.locked

			def second():
				try:
					store._carried_over(old, new)
				finally:
					at_lock.set()
					stopped.set()

			def noted(*args, **kw):
				if threading.current_thread() is fast:
					at_lock.set()
				return locked(*args, **kw)
			fast = threading.Thread(target=second)
			with mock.patch.object(SF, "locked", noted):
				fast.start()
				self.assertTrue(at_lock.wait(150))	# it waits for the slow one, or it is done without the lock
			if stopped.is_set():
				with contextlib.closing(sqlite3.connect(new)) as con:
					con.execute("INSERT INTO claims VALUES('saved')")
					con.commit()
				saved = 1
			else:
				saved = 0
			go_on.set()
			slow.join()
			fast.join()
		with contextlib.closing(sqlite3.connect(new)) as con:
			self.assertEqual(con.execute("SELECT count(*) FROM claims").fetchone()[0], saved)


class LongMessage(unittest.TestCase):
	def test_shown_in_parts(self):
		"""A message longer than one output counts as shown only after its last part."""
		text = "".join("%05d " % n for n in range(3500))
		thread = {"messages": [{"side": "author", "time": "t", "text": text}], "author_marks": [(5, 0)]}
		kept = {"baseline": {}}

		def update(change):
			change(kept)
			return kept
		parts = []
		with mock.patch.object(seen, "_load", lambda: kept), mock.patch.object(seen, "_update", update), \
		     mock.patch.object(seen.replay, "question_threads", return_value={7: thread}):
			for _ in range(10):
				if seen.current(7, 1, []):
					break
				with self.assertRaises(KitError) as caught:
					seen.refuse([7], 1, [])
				parts.append(str(caught.exception))
				self.assertLess(len(parts[-1]), 10000)
		self.assertEqual(len(parts), 3)
		self.assertEqual("".join(p.split(":\n", 1)[1].split("\nNothing was written")[0].split("\n")[0] for p in parts), text)
		self.assertIn("5000 more characters not printed here", parts[1])


	def record(self, data):
		os.makedirs(os.path.dirname(seen._path()), exist_ok=True)
		self.addCleanup(lambda: os.path.exists(seen._path()) and os.remove(seen._path()))
		SF.write_json(seen._path(), data)

	def test_damaged_cursor_shows_the_message_from_its_start(self):
		"""A part that this message cannot have was never printed; the message still counts as unseen."""
		long = "".join("%05d " % n for n in range(2000))
		for text in ("Do not do it", long):
			thread = {"messages": [{"side": "author", "time": "t", "text": text}], "author_marks": [(5, 0)]}
			for part in ([7, 5], [7, 5, 99000], [7, 5, -1], [7, 5, 0], [7, 5, 3], [7, 5, "8000"], [7, 5, True], [7, 5, 8000.0], 7, None):
				with self.subTest(size=len(text), part=part):
					self.record({"baseline": {}, "partly": {"1": part}})
					with mock.patch.object(seen.replay, "question_threads", return_value={7: thread}), self.assertRaises(KitError) as caught:
						seen.refuse([7], 1, [])
					self.assertIn(text[:8000], str(caught.exception))

	def test_damaged_record_releases_nothing(self):
		thread = {"messages": [{"side": "author", "time": "t", "text": "Do not do it"}], "author_marks": [(5, 0)]}
		for data in ({"partly": []}, {"sessions": []}, {"sessions": {"1": []}}, {"sessions": {"1": {"7": 5}}}, {"baseline": []}, {"baseline": {"7": "9"}}):
			with self.subTest(data=data):
				self.record(dict({"baseline": {}}, **data))
				with mock.patch.object(seen.replay, "question_threads", return_value={7: thread}):
					with self.assertRaisesRegex(KitError, "Do not do it"):
						seen.refuse([7], 1, [])
					seen.refuse([7], 1, [])	# shown now


class Consent(unittest.TestCase):
	"""Which message of the author releases what waits for a question."""
	def held(self, *events):
		"""Whether T1, which waits for Q1, is blocked: by the stored records, and by the events of a command that is just being checked."""
		task = dict(kind="t", id=1, event="add", ts=STAMP, title="Wait", text="Wait", on=["Q1"])
		first, *more = events
		found = []
		for rows in (records.facts(ledger(first, task, *more, legacy=True)), [first, task, *more]):
			waits = {}
			replay.ledger_replay("t", rows, dependencies=waits)
			found.append(waits[1]["remaining"] == ["Q1"])
		self.assertEqual(found[0], found[1], "stored and proposed events disagree")
		return found[0]

	ANSWER = q(1, "answer", text="a", answer_id="x", stays=True)
	TOLD = q(1, "edit", text="Something changed.", default="", no_answer=True)

	def test_an_answer_belongs_to_the_message_it_followed(self):
		asks = {"reply": q(1, "reply", text="Second? (a) ten (b) two", ask=True), "reopen": q(1, "reopen", text="Second? (a) ten (b) two")}
		first = q(1, text="First? (a) sea (b) land", title="A")
		self.assertFalse(self.held(first, self.ANSWER))
		for name, ask in asks.items():
			with self.subTest(name):
				self.assertTrue(self.held(first, self.ANSWER, ask))
				self.assertTrue(self.held(first, self.ANSWER, ask, self.TOLD))
				self.assertTrue(self.held(first, self.ANSWER, ask, self.TOLD, q(1, "followup", text="Why?")))
				self.assertTrue(self.held(first, self.ANSWER, ask, self.TOLD, q(1, "close", closure="master")))
				self.assertFalse(self.held(first, self.ANSWER, ask, dict(self.ANSWER, answer_id="y")))

	def test_a_word_about_information_is_no_answer(self):
		first = q(1, text="First? (a) sea (b) land", title="A")
		talk = [first, self.TOLD, q(1, "followup", text="What about it?")]
		self.assertTrue(self.held(first, self.TOLD))
		self.assertTrue(self.held(*talk))
		talk.append(q(1, "reply", text="Some detail.", no_answer=True))
		self.assertTrue(self.held(*talk))
		self.assertTrue(self.held(*talk, q(1, "followup", text="And now?")))
		self.assertTrue(self.held(*talk[:3], q(1, "reply", text="Some detail.")))
		again = [*talk, q(1, "reply", text="Now? (a) x (b) y", ask=True)]
		self.assertTrue(self.held(*again))
		self.assertFalse(self.held(*again, q(1, "followup", text="Take x")))
		self.assertFalse(self.held(first, q(1, "followup", text="Take the sea")))	# the prompt stood when it was written
		self.assertFalse(self.held(q(1, text="Told.", title="A", no_answer=True), q(1, "followup", text="Thanks")))	# never asked anything

	def test_what_approves(self):
		for text, decision, expected in (
				("Approved A", None, True), ("approved a", None, True), ("Approved B (b (1).png)", None, True), ("Approved A (a.png)\nthinner", None, True),
				("Approved all pictures (a.png, b.png)", None, True), ("Approved.", None, True),
				("Approved none", None, False), ("Approved nothing", None, False), ("Approved A and B", None, False), ("Approved D", None, False),
				("Approved A\nnot now", None, False), ("Approved A (a.png) but later", None, False), ("Not approved", None, False), ("Redo requested\nx", None, False), ("", None, False),
				("Approved A (a.png)\nthinner", {"action": "approve", "option": "A"}, True), ("Approved A", {"action": "redo", "note": "x"}, False)):
			with self.subTest(text=text, decision=decision):
				answer = q(1, "answer", text=text, answer_id="x", stays=True, **({"decision": decision} if decision else {}))
				self.assertEqual(self.held(q(1, text="Which?", title="A", approval=2), answer), not expected)

	def test_information_counts_from_the_time_it_was_written(self):
		"""A question changed into information, or a later edit of it, is news of that day, not of the day the question was asked."""
		late, later = "2026-02-01T10:00:00", "2026-02-09T10:00:00"
		events = [q(1, text="First? (a) sea (b) land", title="A"), dict(self.TOLD, ts=late), q(1, "edit", text="Changed again.", ts=later)]
		for rows in (records.facts(ledger(*events)), events):
			thread = replay.question_threads(rows)[1]
			self.assertEqual((thread["status_at"], thread["edited_at"]), (late, later))
		thread = replay.question_threads(records.facts(ledger(*events, q(1, "reply", text="Next.", ts="2026-02-10T10:00:00"))))[1]
		self.assertEqual(thread["edited_at"], "")


class Posts(unittest.TestCase):
	def test_damaged_posts_do_not_hold_up_the_others(self):
		posts = [{"ts": "t1"}, {"ts": "t2", "from": ["x"], "to": ["y"], "text": "list"}, {"ts": 3, "from": "a", "project_id": None, "text": "number"},
		         {"ts": "t4", "from": "good", "text": "wanted"}]
		before = json.dumps(posts)
		with mock.patch.object(processes, "session_pid", return_value=1):
			for full in (False, True):
				lines = inbox.inbox_collapse(list(enumerate(posts, 1)), full, None)[1]
				self.assertEqual(len(lines), 4)
				self.assertIn("#4 t4 good: wanted", lines[-1])
		self.assertEqual(json.dumps(posts), before)

	def test_shortened_list_of_ended_agents(self):
		facts = SimpleNamespace(told=lambda job: True)
		post = {"from": "task-loop", "text": "T1: agents done (a, b): close or next step."}
		self.assertTrue(moot.moot(post, facts))
		self.assertFalse(moot.moot(dict(post, text="T1: agents done (a, b, +1): close or next step."), facts))

	def test_rows_and_stamp_change_together(self):
		"""A second reader ends between the read of a first one and its note of what it read."""
		path = os.path.join(folder(), "procs.json")
		reads = []

		def read():
			with open(path) as f:
				rows = json.load(f)
			reads.append(1)
			if len(reads) == 1:	# meanwhile the file changes and another thread reads it whole
				with open(path, "w") as f:
					json.dump([{"kind": "agent", "agent": "newer"}], f)
				agent_asks.rows()
			return rows
		with open(path, "w") as f:
			json.dump([], f)
		with mock.patch.object(running, "PROCS", path), mock.patch.object(running, "read_procs", read), mock.patch.object(agent_asks, "_procs", [None, []]):
			agent_asks.rows()
			self.assertEqual([e["agent"] for e in agent_asks.rows()], ["newer"])


class State(unittest.TestCase):
	def test_registry_after_a_failed_read(self):
		"""The first read of an update fails and a later one in it works: nothing is written, the next update keeps the old rows."""
		path = os.path.join(folder(), "procs.json")
		SF.write_json(path, [{"pid": 123}])

		def add(pid):
			with open(path + ".lock", "a+") as g:
				locking.lock_ex(g)
				rows = locking._read_state_json(path, list)
				locking._read_state_json(path, list)
				locking._write_state_json(path, rows + [{"pid": pid}])
		with unreadable_once(SF, "_read_bytes", path), self.assertRaises(OSError):
			add(456)
		self.assertEqual(SF.read_json(path), [{"pid": 123}])
		add(456)
		self.assertEqual(SF.read_json(path), [{"pid": 123}, {"pid": 456}])

	def test_another_thread_does_not_allow_the_write(self):
		path = os.path.join(folder(), "procs.json")
		SF.write_json(path, [1])
		with unreadable_once(SF, "_read_bytes", path):
			rows = locking._read_state_json(path, list)
		other = threading.Thread(target=locking._read_state_json, args=(path, list))
		other.start()
		other.join()
		with self.assertRaises(OSError):
			locking._write_state_json(path, rows)
		self.assertEqual(SF.read_json(path), [1])

	def test_a_later_read_allows_the_write(self):
		path = os.path.join(folder(), "x.json")
		SF.write_json(path, [1])
		with open(path + ".lock", "a+") as g:
			locking.lock_ex(g)
		with unreadable_once(SF, "_read_bytes", path):
			locking._read_state_json(path, list)
		with open(path + ".lock", "a+") as g:
			locking.lock_ex(g)
			locking._write_state_json(path, locking._read_state_json(path, list) + [2])
		self.assertEqual(SF.read_json(path), [1, 2])

	def test_a_refused_write_is_refused_again(self):
		"""The same rows a second time, without a new read of the file."""
		path = os.path.join(folder(), "procs.json")
		SF.write_json(path, [1])
		with open(path + ".lock", "a+") as g, unreadable_once(SF, "_read_bytes", path):
			locking.lock_ex(g)
			rows = locking._read_state_json(path, list)
			for _ in range(2):
				with self.assertRaises(OSError):
					locking._write_state_json(path, rows)
			self.assertEqual(SF.read_json(path), [1])
			locking._write_state_json(path, locking._read_state_json(path, list) + [2])
		self.assertEqual(SF.read_json(path), [1, 2])

	def test_the_section_of_a_failed_read(self):
		"""It ends with its own lock, whichever helper took it, and not with a lock taken inside it."""
		path = os.path.join(folder(), "x.json")

		def flock():
			lock = open(path + ".flock", "a+")
			locking.lock_ex(lock)
			return lock
		for held in (lambda: SF.locked(path), flock):
			SF.write_json(path, [1])
			with open(path + ".old", "a+") as old:
				locking.lock_ex(old)	# a lock from before and its end count for nothing
			with unreadable_once(SF, "_read_bytes", path):
				locking._read_state_json(path, list)	# outside of every lock
			with held():
				locking._write_state_json(path, locking._read_state_json(path, list) + [2])
			self.assertEqual(SF.read_json(path), [1, 2])
			with held(), unreadable_once(SF, "_read_bytes", path):
				rows = locking._read_state_json(path, list)
				with SF.locked(path, suffix=".other"):
					locking._read_state_json(path, list)
				with self.assertRaises(OSError):
					locking._write_state_json(path, rows)
			self.assertEqual(SF.read_json(path), [1, 2])
			with SF.locked(path, suffix=".outer"):	# only the innermost lock of the failed read counts
				with held(), unreadable_once(SF, "_read_bytes", path):
					locking._read_state_json(path, list)
				with held():
					locking._write_state_json(path, locking._read_state_json(path, list) + [3])
			self.assertEqual(SF.read_json(path), [1, 2, 3])

	def test_lease_tokens_differ(self):
		path = os.path.join(folder(), "lease")
		with mock.patch.object(leases.time, "time", return_value=1000.0):
			first = leases.lease_acquire(path, 60, "a")
			leases.lease_release(path, first)
			second = leases.lease_acquire(path, 60, "b")
			leases.lease_release(path, first)	# a stale release
			self.assertEqual(leases._lease_read(path)["holder"], "b")
			leases.lease_release(path, second)

	def test_settings_taken_out(self):
		path = os.path.join(folder(), "c.json")
		with mock.patch.object(home, "config_paths", return_value=[path]), mock.patch.object(home, "CONFIG", {"machine": 1}):
			self.assertFalse(home.config_changed())	# no file
			for text, changed in (("{}", True), ('{"machine": 1}', False), ("{", False), ('{"machine": 2}', True)):
				with open(path, "w") as f:
					f.write(text)
				self.assertEqual(home.config_changed(), changed, text)


class Processes(unittest.TestCase):
	def test_old_start_texts(self):
		now = time.localtime(time.mktime((2026, 5, 11, 10, 12, 13, 0, 0, -1)))
		current = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(time.mktime(now)))
		self.assertTrue(processes.same_start("Mo 11 Mai 10:12:13 2026", current))
		self.assertTrue(processes.same_start("2026 Mai 11 Mo 10:12:13", current))
		for other in ("Mo 11 Mai 12:10:13 2026", "Mo 10 Mai 11:12:13 2026", "Mo 11 Mai 10:13:12 2026", "Mo 11 Mai 10 12 13 2026"):
			self.assertFalse(processes.same_start(other, current), other)

	def test_a_missing_row_is_read_again(self):
		"""Inside a table snapshot too."""
		row = {"pid": 77, "ppid": 1, "cmd": "agent", "start": "x"}
		with mock.patch.object(processes, "proc_rows", return_value=[]), mock.patch.object(PC, "process_row", return_value=row), \
		     mock.patch.object(PC, "pid_alive", return_value=True), mock.patch.object(processes.time, "sleep"), processes.proc_table_snapshot():
			self.assertEqual(processes._ps_retry(77), (1, "agent"))
			self.assertIsNone(processes.proc_row(77))	# the snapshot of the caller stays

	def test_keep_awake_that_ended(self):
		path = os.path.join(folder(), "caffeine.json")
		SF.write_json(path, {"pid": 99, "lstart": "Mon May 11 10:12:13 2026", "until": time.time() + 600})
		with mock.patch.object(keepawake, "CAFFEINE", path):
			for alive, text in ((True, "caffeine: on until"), (False, "caffeine: off")):
				with mock.patch.object(processes, "keepawake_alive", return_value=alive):
					self.assertIn(text, printed(keepawake.caffeine_status))


class Services(unittest.TestCase):
	OWNER = {"name": "m", "fence": 99, "pid": 1}

	def setUp(self):
		self.path = os.path.join(folder(), "services.json")
		self.started = []
		self.svc = SimpleNamespace(name="s", managed=True, enabled=lambda: True, used=lambda: True, check=lambda: {"state": "dead"},
		                           start=self.started.append)
		for target, name, value in ((services, "_record_path", lambda: self.path), (services, "registered", lambda: [self.svc]),
		                            (services.identity, "owner_of", lambda lock: self.OWNER), (services.processes, "owner_state", lambda lock: "alive"),
		                            (services.home, "install_pending", lambda: False)):
			patch = mock.patch.object(target, name, value)
			patch.start()
			self.addCleanup(patch.stop)

	def test_records_that_cannot_be_read_stay(self):
		SF.write_json(self.path, {"s": {"restarts": [1.0], "owner": self.OWNER}})
		with open(self.path, "rb") as f:
			before = f.read()
		with mock.patch.object(services.master_lock, "read_lock", return_value={"fence_token": 99}), unreadable_once(SF, "_read_bytes", self.path):
			self.assertEqual(services.loop_step(now=1000.0, post=lambda *a: None), [])
		with open(self.path, "rb") as f:
			self.assertEqual(f.read(), before)
		self.assertEqual(self.started, [])

	def test_master_that_changed_during_the_check(self):
		lock = {"fence_token": 99}

		def check():
			lock["fence_token"] = 100
			return {"state": "dead"}
		self.svc.check = check
		recs = {}
		with mock.patch.object(services.master_lock, "read_lock", lambda: lock):
			self.assertIsNone(services._heal(self.svc, recs, self.OWNER, 1000.0))
		self.assertEqual((self.started, recs), ([], {}))
		lock["fence_token"] = 99
		with mock.patch.object(services.master_lock, "read_lock", lambda: lock):
			self.assertEqual(services._take_one(self.svc, self.OWNER, "claim"), "left to the newer master")
		self.assertEqual(self.started, [])


class Lookups(unittest.TestCase):
	"""The searches that free an agent of the rule "docs first"."""

	def setUp(self):
		work = folder()
		self.note, self.rows = os.path.join(work, "docs-first", "agent"), os.path.join(work, docs_first.METRICS)
		for patch in (mock.patch.object(home, "STATE", work), mock.patch.dict(os.environ, SMK_AGENT_JOB="mine")):
			patch.start()
			self.addCleanup(patch.stop)

	def search(self):
		"""A search is started; returns its time."""
		docs_first._pend(self.note, "home")
		return os.stat(self.note + "-home" + docs_first.PENDING).st_mtime

	def ran(self, ts, **more):
		with open(self.rows, "a", encoding="utf-8") as f:
			f.write(json.dumps(dict({"ts": ts, "tool": "doc-search", "op": "q", "ok": True, "project_id": "home", "agent": "mine"}, **more)) + "\n")

	def test_which_rows_count(self):
		for n, (name, rows, counts) in enumerate((("its own", [(1, {})], True), ("an older row saved last", [(1, {}), (-2, {})], True),
		                           ("one from before, then a failed one", [(-0.6, {}), (0.1, {"ok": False})], False),
		                           ("one of another job", [(1, {"agent": "other"})], False), ("one with its name", [(1, {"agent": "mine"})], True))):
			with self.subTest(name):
				start = self.search()
				for after, more in rows:	# not a row of an earlier case again: two searches can start in one tick of the file clock
					self.ran(start + after + n / 1000, **more)
				self.assertIs(docs_first._completed(self.note, "home"), counts)
				os.remove(self.rows)

	def test_a_later_search_keeps_the_answer_of_the_first(self):
		path = self.note + "-home" + docs_first.PENDING
		self.ran(self.search() - 4)
		os.utime(path, (time.time() - 5,) * 2)
		self.search()	# it never completes
		self.assertTrue(os.path.exists(self.note + "-home"))


class Queue(unittest.TestCase):
	def entry(self, name, minutes, waited):
		return {"id": name, "name": name, "owner": "", "minutes": float(minutes), "since": time.time() - waited * 60, "pid": os.getpid(),
		        "start": shared_queue.start_time(os.getpid()), "legacy": None}

	def test_shown_order_is_the_order_of_the_grants(self):
		work = folder()
		reserved = {"name": "R", "let_in": 5.0, "until": time.time() + 600}
		state = {"holder": None, "waiting": [self.entry("A", 3, 3), self.entry("B", 4, 2), self.entry("R", 10, 1)], "reserved": reserved, "max_wait": 120}
		shared_queue.save(work, state)
		shown = shared_queue.snapshot(work)
		self.assertEqual(shown["reserved"]["let_in"], 5.0)
		granted = []
		while state["waiting"]:
			state["holder"] = None
			shared_queue.grant(state, shared_queue.pick(state, time.time()))
			granted.append(state["holder"]["id"])
		self.assertEqual([w["id"] for w in shown["waiting"]], granted)
		self.assertEqual(granted, ["A", "R", "B"])

	def test_an_unchanged_state_is_not_written_again(self):
		work = folder()
		shared_queue.snapshot(work)
		path = os.path.join(work, "queue.json")
		os.utime(path, (1, 1))
		shared_queue.snapshot(work)
		self.assertEqual(os.stat(path).st_mtime, 1)
		state = shared_queue.load(work)
		state["max_wait"] = 7
		shared_queue.save(work, state)
		self.assertEqual(shared_queue.load(work)["max_wait"], 7)

	def remote(self, argv):
		"""(exit code, arguments sent to the other machine) with a stand-in for ssh that waits for a grant until its input ends."""
		sent = []
		real = shared_queue.subprocess.Popen

		def popen(cmd, **kw):
			sent.append(cmd[-1])
			return real([sys.executable, "-c", "import sys; sys.stdin.buffer.read(); sys.exit(75)"], **kw)
		with mock.patch.object(shared_queue.subprocess, "Popen", popen):
			return shared_queue.main(argv), sent[0]

	def test_a_stop_before_the_grant_reaches_the_other_machine(self):
		stop = threading.Event()
		stop.set()
		result = []
		with mock.patch.object(shared_queue, "stop_event", lambda watch_stdin: stop):
			waiting = threading.Thread(target=lambda: result.append(self.remote(["--host", "h", "hold", "n", "--minutes", "1"])[0]), daemon=True)
			waiting.start()
			waiting.join(50)
		self.assertEqual(result, [75])

	def test_hold_for_a_process_that_cannot_be(self):
		"""Process number 0: the hold ends at once and releases its place."""
		args = SimpleNamespace(until_pid=0, keep=0, let_in=0)
		with mock.patch.multiple(shared_queue, stop_event=lambda **kw: threading.Event(), POLL=0, wait_turn=lambda *a: {"id": "zero"},
		                         holding=lambda *a: True, _background=lambda *a: False, release=mock.DEFAULT) as calls:
			printed(lambda: self.assertEqual(shared_queue.cmd_hold(folder(), args), 0))
		calls["release"].assert_called_once()

	def test_option_forms(self):
		for argv in (["--host=h", "release", "x"], ["--host", "h", "release", "x"], ["--ho", "h", "release", "x"]):
			with mock.patch.object(shared_queue, "remote", lambda a, rest: (a.host, rest)):
				self.assertEqual(shared_queue.main(argv), ("h", ["release", "x"]))
		sent = shared_queue._without(["run", "n", "--until-pid=5", "--minutes", "1", "--until-pid", "6", "--", "c", "--until-pid", "7"], "--until-pid")
		self.assertEqual(sent, ["run", "n", "--minutes", "1", "--", "c", "--until-pid", "7"])


class Logs(unittest.TestCase):
	def test_output_written_during_the_trim_stays(self):
		"""The script appends after the last part was read and before the file is cut."""
		path = os.path.join(folder(), "output.log")
		with open(path, "wb") as f:
			f.write(b"x" * 150)
		real = open

		class Log:
			def __init__(self, f):
				self.f, self.late = f, True

			def __enter__(self):
				return self

			def __exit__(self, *a):
				self.f.close()

			def write(self, data):
				if self.late:
					self.late = False
					with real(path, "ab") as script:
						script.write(b"newest line\n")
				return self.f.write(data)

			def __getattr__(self, name):
				return getattr(self.f, name)
		with mock.patch.object(script_runs, "MAX_LOG", 100), \
		     mock.patch.object(script_runs, "open", lambda p, mode, **kw: Log(real(p, mode, **kw)), create=True):
			script_runs._trim(path)
		with open(path, "rb") as f:
			self.assertEqual(f.read(), b"[earlier output cut]\n" + b"x" * 50 + b"newest line\n")


class Reports(unittest.TestCase):
	def reported(self, first, report=None):
		"""The ended runs whose report goes out, when the run before them is FIRST."""
		done = {"status": "done", "started": 1.0, "q": 1}
		runs, sent = {"a": dict(done, **first), "b": done, "c": dict(done, posted=True, chatted=True)}, []
		work = folder()
		SF.write_json(os.path.join(work, "runs.json"), runs)
		with mock.patch.object(script_runs, "_folder", lambda: work), mock.patch.object(script_runs, "report", report or sent.append):
			script_runs.reconcile()
		return sent

	def test_a_damaged_run_does_not_hold_up_the_others(self):
		starting = {"status": "starting", "started": time.time()}
		for stamp in (None, "later", [], time.time() + 60):
			self.assertEqual(self.reported(dict(starting, chat_after=stamp)), ["b"], stamp)
		self.assertEqual(self.reported({"posted": True, "chat_after": None}), ["a", "b"])
		self.assertEqual(self.reported({"posted": True, "chat_after": time.time() + 60}), ["b"])

	def test_a_report_that_fails_does_not_hold_up_the_others(self):
		sent = []

		def report(run_id):
			sent.append(run_id)
			if run_id == "a":
				raise KitError("no room")
		with self.assertRaisesRegex(KitError, "no room"):	# the caller shows it
			self.reported({}, report)
		self.assertEqual(sent, ["a", "b"])


class Handover(unittest.TestCase):
	def test_folders_count_for_the_time_limit(self):
		work = folder()
		os.makedirs(os.path.join(work, "docs"))
		with open(os.path.join(work, "docs", "handover.md"), "w") as f:
			f.write("x")
		for n in range(300):
			os.makedirs(os.path.join(work, "d%d" % n, "e"))
		clock = iter(range(100000))
		with mock.patch.object(home, "REPO", work), mock.patch.object(handover, "HANDOVER", "docs/handover.md"), \
		     mock.patch.object(handover, "HANDOVER_WALK_SECONDS", 3), mock.patch.object(handover, "time", SimpleNamespace(
		         time=lambda: float(next(clock)), monotonic=lambda: float(next(clock)))):
			handover.handover_age()
			self.assertTrue(handover.HANDOVER_CAPPED)


class Feedback(unittest.TestCase):
	def setUp(self):
		shutil.rmtree(feedback.FDIR, ignore_errors=True)
		os.makedirs(feedback.FDIR)
		self.item("a-1")

	def item(self, name):
		with open(os.path.join(feedback.FDIR, name + ".json"), "w") as f:
			json.dump({"target": "a", "saved": "2026-01-01 10:00", "issues": ["i"]}, f)

	def process(self):
		"""The state of a fresh process, and its ledger after the scan."""
		state = {"read_failed": False, "snapshot": None}
		with mock.patch.object(feedback, "_STATE", state):
			led = feedback.load()
			feedback.scan(led)
		return state, led

	def save(self, process, name, **change):
		state, led = process
		led[name].update(change)
		with mock.patch.object(feedback, "_STATE", state):
			feedback.save(led)

	def saved(self):
		with open(feedback.LEDGER) as f:
			return json.load(f)

	def test_a_failed_read_replaces_nothing(self):
		"""Only the read under the lock fails: the change of another command stays."""
		self.save(self.process(), "a-1.json")
		mine, other = self.process(), self.process()
		self.save(other, "a-1.json", job="other")
		real, reads = {"open": open, "bytes": SF._read_bytes}, []

		def once(way):
			"""The first read fails, whichever way it is made."""
			def read(path, *args, **kw):
				if path == feedback.LEDGER:
					reads.append(way)
					if len(reads) == 1:
						raise OSError(5, "Input/output error")
				return real[way](path, *args, **kw)
			return read
		with mock.patch.object(feedback, "open", once("open"), create=True), mock.patch.object(SF, "_read_bytes", once("bytes")), \
		     self.assertRaises(OSError):
			self.save(mine, "a-1.json", note="mine")
		self.assertEqual(self.saved()["a-1.json"]["job"], "other")
		self.save(mine, "a-1.json", note="mine")
		self.assertEqual((self.saved()["a-1.json"]["job"], self.saved()["a-1.json"]["note"]), ("other", "mine"))

	def test_a_new_item_found_by_two(self):
		for first, second in (({"job": "j"}, {"announced": True}), ({"announced": True}, {"job": "j"})):
			with contextlib.suppress(OSError):
				os.remove(feedback.LEDGER)
			one, two = self.process(), self.process()
			self.save(one, "a-1.json", **first)
			self.save(two, "a-1.json", **second)
			self.assertEqual((self.saved()["a-1.json"]["job"], self.saved()["a-1.json"]["announced"]), ("j", True))

	def verify(self, output, code):
		"""({item: status}, exit code) after a check that printed OUTPUT and ended with CODE."""
		self.item("a b-2")
		led = self.process()[1]
		done = SimpleNamespace(stdout=output, returncode=code)
		with mock.patch.dict(feedback.CFG, verify="true {files}"), mock.patch.object(PC, "run_shell_capture", return_value=done), \
		     mock.patch.object(feedback.PC, "run_shell_capture", return_value=done):
			rc = []
			printed(lambda: rc.append(feedback.verify(led, ["a"])))
		return {name: e["status"] for name, e in led.items()}, rc[0]

	def test_names_in_the_output_of_a_check(self):
		both = {"a-1.json": "FAIL", "a b-2.json": "FAIL"}
		self.assertEqual(self.verify("FAIL unknown.json x\n", 1), (both, 1))	# it says nothing about these
		self.assertEqual(self.verify("FAIL /x y/a b-2.json broken\n", 1), (dict(both, **{"a-1.json": "PASS"}), 1))
		self.assertEqual(self.verify("FAIL a-1.json see /x/a b-2.json\n", 0), (dict(both, **{"a b-2.json": "PASS"}), 1))
		both_named = "FAIL /data.json,old/a-1.json error\nFAIL a b-2.json error\n"
		self.assertEqual(self.verify(both_named, 1), (both, 1))	# a later line does not clear an earlier one
		self.assertEqual(self.verify("FAIL /data.json old/a-1.json error\nFAIL a b-2.json error\n", 1), (both, 1))	# in doubt nothing passes
		self.assertEqual(self.verify("ok\n", 0), ({"a-1.json": "PASS", "a b-2.json": "PASS"}, 0))

	def test_a_line_that_fits_two_items_clears_neither(self):
		items = ["a.json", "a.json extra.json", "extra.json", "b.json"]
		folder = os.path.join(os.sep, "trial", "f")
		for detail in ("broken", "extra.json mismatch"):
			for name in (os.path.join(folder, "a.json"), "a.json", "other/a.json"):
				led = {n: {"target": "a", "status": "OPEN"} for n in items}
				done = mock.Mock(returncode=1, stdout="FAIL %s %s\n" % (name, detail))
				with mock.patch.object(feedback, "FDIR", folder), mock.patch.object(feedback, "template_for", return_value="python3"), \
				     mock.patch.object(feedback.PC, "run_shell_capture", return_value=done):
					printed(lambda: feedback.verify(led, ["a"]))
				failed = {"a.json", "a.json extra.json"} if detail.startswith("extra") else {"a.json"}
				self.assertEqual({n for n, e in led.items() if e["status"] == "FAIL"}, failed, (name, detail))


if __name__ == "__main__":
	unittest.main()

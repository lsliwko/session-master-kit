"""Every state change of a question, as tables: which change each state allows, and what the dashboard rows then carry.

A state is what the page reads from a row to choose button, colour, small text and place: turn and master_replied, plus read
and author_wrote (checked beside it). The last tests cover the order of the list and the command for topics. The author writes through the dashboard API, the master through the ledger calls behind the commands."""
import contextlib
import io
import json
import os
import subprocess
import threading
import sys
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
import dashfix as F
from dash_request import Client
import fixture_cli
sys.path.pop(0)

# name: (turn, master_replied). The page shows:
YOURS = ("author", False)		# "Answer", "Your turn"
CHOICE = ("author", True)		# "Answer", "Needs your choice"
WAITING = ("master", False)		# "Waiting for master"
ANSWERED = ("answered", True)	# "Answered", green while unread
CLOSED = ("closed", False)		# "Closed"

# How a question of one starter reaches a state.
PATHS = {
	("master", CHOICE): (), ("master", YOURS): ("answer", "ask_again_bare"), ("master", CLOSED): ("done",),
	("author", WAITING): (), ("author", CHOICE): ("reply_ask",), ("author", ANSWERED): ("reply",), ("author", CLOSED): ("reply", "close"),
	("master", WAITING): ("answer",), ("master", ANSWERED): ("answer", "reply"),
}

# Every change a state allows and the state after it; every other change of ACTIONS must be refused there.
ACTIONS = ("answer", "followup", "close", "ledger_close", "reply", "reply_ask", "ask_again", "ask_again_bare", "done", "replace")
ENDS = {"close": CLOSED, "ledger_close": CLOSED, "done": CLOSED}
AUTHOR_ENDS = {"close": CLOSED, "ledger_close": CLOSED}	# the author wrote last: the master's "done" waits for a reply
CHANGES = {
	("master", CHOICE): {"answer": WAITING, "close": CLOSED, "done": CLOSED, "replace": CLOSED},
	("master", YOURS): {"answer": WAITING, "close": CLOSED, "done": CLOSED, "replace": CLOSED},
	("master", CLOSED): {"ask_again": YOURS, "ask_again_bare": YOURS, "followup": WAITING},
	("master", WAITING): {"followup": WAITING, "reply": ANSWERED, "reply_ask": CHOICE, "ask_again": CHOICE, "ask_again_bare": YOURS, **AUTHOR_ENDS},
	("master", ANSWERED): {"followup": WAITING, "ask_again": CHOICE, "ask_again_bare": CHOICE, **ENDS},
	("author", WAITING): {"followup": WAITING, "reply": ANSWERED, "reply_ask": CHOICE, **AUTHOR_ENDS},
	("author", CHOICE): {"answer": WAITING, "followup": WAITING, "replace": CLOSED, **ENDS},
	# a master message after a master message keeps the reply; with no new text the last one is repeated
	("author", ANSWERED): {"followup": WAITING, "ask_again": CHOICE, "ask_again_bare": CHOICE, **ENDS},
	# a close ends the reply: asking again after it brings none back
	("author", CLOSED): {"followup": WAITING, "ask_again": YOURS, "ask_again_bare": YOURS},
}


_RUN = subprocess.run


def writers_here(cmd, **options):
	"""The dashboard's one-shot writer (`python -I -c SCRIPT KIT`) runs in this process; every other program really starts."""
	if list(cmd[1:3]) == ["-I", "-c"] and threading.current_thread() is threading.main_thread():
		return fixture_cli.code(cmd[3], cmd[4:], **options)
	return _RUN(cmd, **options)


class QuestionFlow(unittest.TestCase):
	"""One isolated project with real ledger files; each case uses a question of its own."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture and an in-memory dashboard client."""
		F.build(data=False)
		isolated = patch.dict(os.environ, F.ENV)
		isolated.start()
		cls.addClassCleanup(isolated.stop)
		cls.client = Client(F.KIT)
		writers = patch.object(subprocess, "run", writers_here)
		writers.start()
		cls.addClassCleanup(writers.stop)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	@classmethod
	def request(cls, method, path, body=None):
		"""Return the status and the JSON of one dashboard request."""
		code, _, raw = cls.client.request(method, "/api/v2" + path, {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
		                                  b"" if body is None else json.dumps(body).encode())
		return code, json.loads(raw)

	@classmethod
	def data(cls, method, path, body=None):
		"""The data of a request that must succeed."""
		code, answer = cls.request(method, path, body)
		if code >= 300:
			raise AssertionError((method, path, code, answer))
		return answer["data"]

	def thread(self, n):
		"""The replayed conversation of Q N."""
		return self.ledger.question_threads(self.ledger.ledger_events(False))[n]

	def view(self, n):
		"""The state of Q N, checked to be the same in its list row, its dialog and the replay."""
		detail, rows = self.data("GET", f"/questions/{n}"), self.data("GET", "/questions")
		found = [(group, row) for group in ("open", "other") for row in rows[group] if row["id"] == n]
		self.assertEqual(len(found), 1, f"Q{n} rows")
		group, row = found[0]
		keys = ("turn", "master_replied", "read", "author_wrote", "answer_handled")
		self.assertEqual([row[key] for key in keys], [detail[key] for key in keys])
		self.assertEqual((group == "open", detail["open"]), (row["turn"] == "author",) * 2)
		# a close keeps master_replied (test_closed_after_a_reply); on a closed row the page reads nothing else from it
		return row["turn"], row["master_replied"] and row["turn"] != "closed"

	def read(self, n):
		"""The read receipt the page gets: None without a master message."""
		return self.data("GET", f"/questions/{n}")["read"]

	def new(self, starter):
		"""A new question of STARTER."""
		if starter == "master":
			return self.ledger.q_add("Which one? (a) left (b) right", title="Which one")
		return self.ledger.chat_write("ask", None, "What is the plan?", "First")

	def script_result(self, n):
		self.ledger.ledger_append([{"kind": "q", "id": n, "event": "script_result", "text": "Script done",
		                            "script_run": f"{n:024x}", "action": "abcd1234abcd", "started": "2026-01-01T00:00:00Z",
		                            "status": "done", "exit": 0, "note": ""}])

	def do(self, action, n, revision=None):
		"""Run one change; return True when it was accepted."""
		if action in ("answer", "followup", "close"):
			body = {} if action == "close" else {"answer" if action == "answer" else "text": "Mine"}
			if action == "answer":
				current = self.data("GET", f"/questions/{n}")
				body.update(revision=current["revision"], prompt=current.get("prompt"), chosen=None)
			if revision is not None:
				body["revision"] = revision
			return self.request("POST", f"/questions/{n}/{action}", body)[0] < 300
		led = self.ledger
		self.master_reads(n)
		calls = {
			"ledger_close": lambda: led.chat_write("close", n, revision=revision),	# the writer's own guard, behind the dashboard's
			"replace": lambda: led.q_add("Newer one? (a) yes (b) no", title="Newer", supersedes=n),
			"reply": lambda: led.chat_write("reply", n, "Here it is.", revision=revision),
			"reply_ask": lambda: led.chat_write("reply", n, "Which? (a) one (b) two", ask=True, revision=revision),
			"ask_again": lambda: led.item_reopen("q", n, text="One more: (a) yes (b) no"),
			"ask_again_bare": lambda: led.item_reopen("q", n),
			"done": lambda: led.q_answer(n, "closed", track=False, closure="master"),
		}
		try:
			calls[action]()
		except Exception as ex:
			self.assertEqual(type(ex).__name__, "KitError", ex)
			return False
		# an older question that is not open is not replaced: only a warning
		return action != "replace" or any(m.get("superseded") for m in self.thread(n)["messages"])

	def master_reads(self, n):
		"""The q-show a master runs before it writes."""
		with contextlib.redirect_stdout(io.StringIO()):
			self.ledger.item_show("q", n, full=True)

	def reach(self, starter, state):
		"""A question of STARTER in STATE."""
		n = self.new(starter)
		for step in PATHS[starter, state]:
			self.assertTrue(self.do(step, n), (starter, state, step))
		self.assertEqual(self.view(n), state, (starter, state))
		return n

	def test_changes(self):
		"""Allowed and refused changes: every action in every state, the refused ones leave the question as it was."""
		for (starter, state), allowed in CHANGES.items():
			refused = self.reach(starter, state)
			before = self.thread(refused)
			for action in ACTIONS:
				with self.subTest(starter=starter, state=state, action=action):
					if action not in allowed:
						self.assertFalse(self.do(action, refused))
						self.assertEqual(self.thread(refused), before)
						continue
					n = self.reach(starter, state)
					self.assertTrue(self.do(action, n))
					self.assertEqual(self.view(n), allowed[action])

	def test_follow_up_on_a_master_question(self):
		"""The user's follow-up on an answered master question, also one the master closed: the master replies with q-write, the user
		can write, answer and close again, and every list agrees."""
		for closing in ("answer", "done"):
			with self.subTest(closing=closing):
				n = self.new("master")
				self.assertTrue(self.do(closing, n))
				self.assertEqual(self.data("GET", f"/questions/{n}")["options"], [])
				self.assertTrue(self.do("followup", n))
				self.assertEqual((self.view(n), self.thread(n)["starter"]), (WAITING, "master"))
				self.assertIn(n, [pending for pending, *_ in self.ledger.question_threads(self.ledger.ledger_events(False)).items()
				                  if self.thread(pending)["turn"] == "master"])
				self.master_reads(n)
				self.ledger.q_write(n, "Because of this.")
				self.assertEqual(self.view(n), ANSWERED)
				self.assertTrue(self.do("followup", n))
				self.assertTrue(self.do("reply_ask", n))
				self.assertEqual((self.view(n), self.data("GET", f"/questions/{n}")["options"]), (CHOICE, ["(a) one", "(b) two"]))
				self.assertTrue(self.do("answer", n))
				self.assertEqual(self.view(n), WAITING)	# an answer in a chat waits for a reply
				self.master_reads(n)
				self.ledger.q_write(n, "Done.")
				block = [b for b in self.ledger.question_snapshot()[2].values() if b.startswith(f"### Q{n} ")]
				self.assertEqual([("Answered" in b, "Because of this." in b) for b in block], [(True, True)])
				self.master_reads(n)
				self.ledger.q_write(n, "Once more: (a) yes (b) no")
				self.assertEqual(self.view(n), CHOICE)
				self.assertTrue(self.do("close", n))
				self.assertEqual(self.view(n), CLOSED)

	def row(self, n):
		rows = self.data("GET", "/questions")
		return next(row for row in rows["open"] + rows["other"] if row["id"] == n)

	def close_idle(self, n):
		self.ledger.set_question_read(n, True)
		with contextlib.redirect_stdout(io.StringIO()):
			closed = self.ledger.q_close_idle(now=time.time() + 30 * 86400)
		self.assertIn(n, closed)

	def test_task_message_is_no_turn(self):
		"""A task message is no exchange of the conversation."""
		n = self.new("master")
		self.assertTrue(self.do("answer", n))
		count = self.data("GET", f"/questions/{n}")["exchange_count"]
		with contextlib.redirect_stdout(io.StringIO()):
			self.master_reads(n)
			self.ledger.q_message(n, "T1: completed.")
		self.assertEqual(self.data("GET", f"/questions/{n}")["exchange_count"], count)

	def test_closed_after_a_reply(self):
		"""A question the master replied to is not waiting after q-done or the automatic close, also with its answer not handled."""
		for closing in ("done", "idle"):
			with self.subTest(closing=closing):
				n = self.new("master")
				self.assertTrue(self.do("answer", n))
				self.master_reads(n)
				self.ledger.q_write(n, "Installed.")
				self.assertTrue(self.do("done", n)) if closing == "done" else self.close_idle(n)
				row = self.row(n)
				self.assertEqual([row[key] for key in ("turn", "answer_handled", "master_replied", "rank")], ["closed", False, True, [6, 6]])
				self.assertNotIn("reply_at", row)

	def test_closed_unreplied_still_waits(self):
		"""An answer or follow-up the master has not replied to stays waiting when the user closes the question."""
		for steps in (("answer", "close"), ("answer", "reply", "followup", "close"), ("answer", "reply", "ask_again", "answer", "close")):
			with self.subTest(steps=steps):
				n = self.new("master")
				for step in steps:
					self.assertTrue(self.do(step, n), step)
				row = self.row(n)
				self.assertEqual([row[key] for key in ("turn", "answer_handled", "master_replied", "rank")], ["closed", False, False, [4, 4]])

	def test_wait_after_handling(self):
		"""A receipt is for one answer. A later follow-up still waits, even after a close."""
		n = self.new("master")
		self.assertTrue(self.do("answer", n))
		self.master_reads(n)
		self.handled(n)
		for action, handled, ranks in ((None, True, [3, 5]), ("followup", False, [4, 4]), ("close", False, [4, 4])):
			if action:
				self.assertTrue(self.do(action, n))
			row = self.row(n)
			self.assertEqual((row["answer_handled"], row["rank"]), (handled, ranks), action)
			self.assertIs(self.data("GET", f"/questions/{n}")["answer_handled"], handled)

	def test_reason_of_q_done(self):
		"""q-show of a master question closed by q-done ends with its reason; nothing else changes."""
		def shown(n):
			before = (self.thread(n), self.row(n))
			out = io.StringIO()
			with contextlib.redirect_stdout(out):
				self.ledger.item_show("q", n)
			self.assertEqual((self.thread(n), self.row(n)), before)
			return out.getvalue().rstrip("\n").splitlines()

		def done(n, *reason):
			self.master_reads(n)
			with contextlib.redirect_stdout(io.StringIO()):
				sys.modules["smk.cli.item_commands"].cmd_q_done("q-done", [str(n), *reason])

		for answered in (True, False):
			with self.subTest(answered=answered):
				n = self.new("master")
				if answered:
					self.assertTrue(self.do("answer", n))
					self.master_reads(n)
					self.ledger.q_write(n, "Installed.")
				done(n, "built", "and\ninstalled")
				self.assertEqual(shown(n)[-1], "Closed: built and installed")
				self.assertTrue(self.do("followup", n))
				self.assertFalse([line for line in shown(n) if line.startswith("Closed:")])
		for starter, reason in (("master", ()), ("author", ("built",))):
			with self.subTest(starter=starter, reason=reason):
				n = self.new(starter)
				if starter == "author":
					self.assertTrue(self.do("reply", n))
				done(n, *reason)
				self.assertFalse([line for line in shown(n) if line.startswith("Closed:")])

	def test_read_after_each_message(self):
		"""A new or edited master message is unread; a message of the user and a close keep the receipt."""
		def run(n, steps):
			"""Each step, the receipt after it, then mark as read."""
			for step, after in steps:
				with self.subTest(question=n, step=step):
					if step == "edit":
						self.master_reads(n)
						self.ledger.q_edit(n, text="Corrected: (a) yes (b) no")
					else:
						self.assertTrue(self.do(step, n))
					self.assertIs(self.read(n), after)
					if after is False:
						self.ledger.set_question_read(n, True)
						self.assertIs(self.read(n), True)
		n = self.new("master")
		self.assertIs(self.read(n), False)
		self.ledger.set_question_read(n, True)
		run(n, (("answer", True), ("ask_again", False), ("edit", False), ("done", True), ("ask_again_bare", False)))
		self.ledger.set_question_read(n, False)
		self.assertIs(self.read(n), False)
		n = self.new("author")
		self.assertIsNone(self.read(n))
		run(n, (("reply", False), ("followup", True), ("reply_ask", False), ("answer", True), ("reply", False), ("ask_again", False),
		        ("answer", True), ("reply", False), ("ask_again_bare", False), ("close", True)))

	def test_conversations(self):
		"""Several rounds in a row, also a second master message after one reply and an edit of it."""
		rounds = {
			"author": (("reply", ANSWERED), ("ask_again", CHOICE), ("answer", WAITING), ("reply", ANSWERED), ("followup", WAITING),
			           ("reply_ask", CHOICE), ("followup", WAITING), ("reply", ANSWERED), ("ask_again_bare", CHOICE), ("answer", WAITING),
			           ("reply_ask", CHOICE), ("close", CLOSED), ("followup", WAITING), ("reply", ANSWERED), ("close", CLOSED),
			           ("ask_again", YOURS), ("answer", WAITING), ("reply", ANSWERED)),
			"master": (("answer", WAITING), ("ask_again", CHOICE), ("answer", WAITING), ("ask_again", CHOICE), ("done", CLOSED),
			           ("ask_again", YOURS), ("close", CLOSED), ("ask_again_bare", YOURS), ("answer", WAITING)),
		}
		for starter, steps in rounds.items():
			n = self.new(starter)
			for i, (action, state) in enumerate(steps):
				with self.subTest(starter=starter, step=i, action=action):
					self.assertTrue(self.do(action, n))
					self.assertEqual(self.view(n), state)
		n = self.reach("author", ANSWERED)
		self.assertTrue(self.do("ask_again", n))
		self.master_reads(n)
		self.ledger.q_edit(n, text="Corrected: (a) yes (b) no")
		self.assertEqual(self.view(n), CHOICE)

	def wrote(self, n):
		"""author_wrote of Q N, the same in the list row and the dialog."""
		self.view(n)
		return self.data("GET", f"/questions/{n}")["author_wrote"]

	def test_author_wrote(self):
		"""A new question of the master is no answer to the user, read or unread; a master message after the user's own is one.
		The master's close is no message of the user. The page shows Answered for an unread choice only with author_wrote."""
		n = self.new("master")
		self.assertEqual((self.view(n), self.read(n), self.wrote(n)), (CHOICE, False, False))
		self.ledger.set_question_read(n, True)
		self.assertIs(self.wrote(n), False)
		self.master_reads(n)
		self.ledger.q_edit(n, text="Corrected: (a) yes (b) no")
		self.assertEqual((self.read(n), self.wrote(n)), (False, False))
		for step, wrote in (("done", False), ("ask_again", False), ("answer", True), ("ask_again", True)):
			with self.subTest(step=step):
				self.assertTrue(self.do(step, n))
				self.assertIs(self.wrote(n), wrote)
		self.assertEqual((self.view(n), self.read(n)), (CHOICE, False))
		n = self.new("author")
		self.assertIs(self.wrote(n), True)
		self.assertTrue(self.do("reply_ask", n))
		self.assertEqual((self.view(n), self.read(n), self.wrote(n)), (CHOICE, False, True))

	def at(self, minute):
		"""Run the changes inside at this MINUTE of the ledger clock."""
		return patch.object(sys.modules["smk.ledger.store"], "ts_now", return_value=f"2026-01-02T10:{minute:02d}:00Z")

	def rows(self):
		"""Every open and other row of the question list, by number."""
		data = self.data("GET", "/questions")
		return {row["id"]: row for row in data["open"] + data["other"]}

	def place(self, row):
		"""The class the page takes from a row."""
		return row["rank"][row["read"] is True]

	def order(self, ids):
		"""IDS as the page lists them: class, then the newest status change, then the higher number."""
		rows = self.rows()
		newest = sorted(ids, key=lambda n: (rows[n]["status_at"], n), reverse=True)
		return sorted(newest, key=lambda n: self.place(rows[n]))

	def handled(self, n):
		self.ledger.q_handled([n])

	def user(self, action, n):
		"""An answer, follow-up or close of the user written in this process, so that it takes the clock of `at`."""
		if action == "answer":
			self.ledger.q_answer(n, "Mine")
		else:
			self.ledger.chat_write(action, n, "" if action == "close" else "Mine")

	def test_order_of_the_six_classes(self):
		"""All classes mixed in two projects, read and unread, and equal times."""
		def ask(project):
			return self.ledger.chat_write("ask", None, "Order?", project)
		def settled(n):
			self.assertTrue(self.do("reply_ask", n))
			self.user("answer", n)
			self.handled(n)
		with self.at(1):
			green, choice = ask("First"), ask("Planning")
			self.assertTrue(self.do("reply", green))
			self.assertTrue(self.do("reply_ask", choice))
		with self.at(2):
			fresh, seen = self.new("master"), self.new("master")
			self.ledger.set_question_read(seen, True)
		with self.at(3):
			opened, waiting, new = ask("First"), ask("Planning"), ask("First")
			for n in (opened, waiting):
				self.assertTrue(self.do("reply", n))
				self.ledger.set_question_read(n, True)
			self.user("followup", waiting)
		with self.at(4):
			unread, done = ask("Planning"), ask("First")
			settled(unread)
			self.ledger.set_question_read(unread, False)
			settled(done)
			self.ledger.set_question_read(done, True)
		with self.at(5):
			closed = ask("Planning")
			self.assertTrue(self.do("reply", closed))
			self.user("close", closed)
			answered, acted = self.new("master"), self.new("master")
			for n in (answered, acted):
				self.user("answer", n)
			self.handled(acted)
		classes = {green: 1, choice: 1, fresh: 2, seen: 2, unread: 3, opened: 5, done: 5,
		           waiting: 4, new: 4, answered: 4, closed: 6, acted: 3}
		rows = self.rows()
		self.assertEqual({n: self.place(rows[n]) for n in classes}, classes)
		self.assertEqual(self.order(classes), [choice, green, seen, fresh, acted, unread, answered, new, waiting, done, opened, closed])
		self.assertEqual([rows[n]["rank"] for n in (green, choice, fresh)], [[1, 5], [1, 2], [2, 2]])

	def test_place_after_each_change(self):
		"""One question through every status change between a read and a waiting neighbour; other events move nothing."""
		with self.at(1):
			read = self.new("author")
			self.assertTrue(self.do("reply", read))
			self.ledger.set_question_read(read, True)
		with self.at(2):
			n = self.new("author")
		with self.at(3):
			waiting = self.new("author")
		ids = (read, n, waiting)
		self.assertEqual((self.order(ids), self.rows()[n]["status_at"]), ([waiting, n, read], "2026-01-02T10:02:00Z"))
		steps = (
			("reply", 4, 1, [n, waiting, read]),
			("open", 4, 5, [waiting, n, read]),
			("followup", 6, 4, [n, waiting, read]),
			("reply_ask", 7, 1, [n, waiting, read]),
			("answer", 8, 4, [n, waiting, read]),
			("handled", 9, 3, [n, waiting, read]),
			("reply", 10, 1, [n, waiting, read]),
			("close", 11, 6, [waiting, read, n]),
			("ask_again_bare", 12, 2, [n, waiting, read]),
		)
		for minute, (action, changed, place, order) in enumerate(steps, 4):
			with self.subTest(step=action), self.at(minute):
				if action == "open":
					self.ledger.set_question_read(n, True)
				elif action == "handled":
					self.handled(n)
				elif action in ("followup", "answer", "close"):
					self.user(action, n)
				else:
					self.assertTrue(self.do(action, n))
				row = self.rows()[n]
				self.assertEqual((self.order(ids), self.place(row), row["status_at"]), (order, place, f"2026-01-02T10:{changed:02d}:00Z"))
		changes = {
			"read": lambda: self.ledger.set_question_read(n, True), "unread": lambda: self.ledger.set_question_read(n, False),
			"bookmark": lambda: self.ledger.set_question_bookmark(n, True),
			"title": lambda: self.ledger.set_question_title(n, "Another title", self.thread(n)["revision"]),
			"topic": lambda: self.ledger.chat_write("set", n, topic="Other topic", revision=self.thread(n)["revision"]),
			"script": lambda: self.script_result(n),
			"note": lambda: self.ledger.q_message(n, "One more line."),
			"edit": lambda: self.ledger.q_edit(n, text="Corrected: (a) yes (b) no"),
			"asked": lambda: self.ledger.q_asked(n),
		}
		for minute, (name, change) in enumerate(changes.items(), 50):
			with self.subTest(event=name), self.at(minute):
				change()
				self.assertEqual(((row := self.rows()[n])["status_at"], f"10:{minute}:00Z" in row["asked"]), ("2026-01-02T10:12:00Z", name in ("script", "note", "edit", "asked")))

	def test_status_time_of_older_records(self):
		"""A record without a time takes the date it has, else the earlier time stays."""
		def status(*events):
			add = {"kind": "q", "id": 1, "event": "add", "title": "T", "text": "Q", "ts": "2026-01-01T00:00:00Z"}
			return self.ledger.question_threads([add, *({"kind": "q", "id": 1, **ev} for ev in events)])[1]["status_at"]
		self.assertEqual(status({"event": "reply", "text": "r", "date": "2026-02-02"}), "2026-02-02")
		for event in ({"event": "reply", "text": "r"}, {"event": "handled"}, {"event": "edit", "text": "x", "ts": "2026-03-03T00:00:00Z"}):
			self.assertEqual(status(event), "2026-01-01T00:00:00Z", event)

	def test_class_of_a_row(self):
		"""The badge "not handled yet" is class 4 in every turn; an unread approval question that waits for the user is class 2."""
		from smk.dashboard.questions import question_rank as rank
		row = dict(turn="author", master_replied=True, approval=True, author_wrote=True, answer_handled=None)
		self.assertEqual(rank(row, False), 2)
		self.assertEqual(rank(dict(row, turn="answered", approval=False), None), 1, "never opened counts as unread")
		for turn in ("author", "master"):
			self.assertEqual(rank(dict(row, turn=turn, approval=False, answer_handled=False), False), 4, turn)
		closed = dict(row, turn="closed", approval=False, answer_handled=False)
		self.assertEqual(rank(closed, False), 6, "the master replied")
		self.assertEqual(rank(dict(closed, master_replied=False), False), 4)
		waiting = dict(row, turn="answered", approval=False, answer_handled=False)
		self.assertEqual(rank(waiting, False), 1, "the master replied")
		self.assertEqual(rank(dict(waiting, master_replied=False), False), 4)

	def test_topic_list(self):
		"""Two projects, two topics, closed and archived questions: the whole output, and the filter by project."""
		topics = self.client.api.D.M._submod("question_topics")

		def thread(topic, project, title, day):
			return {"topic": topic, "project": project, "project_id": project, "title": title, "status_at": "2026-01-%02dT00:00:00Z" % day}
		threads = {1: thread("Alpha", "One", "a" * 60, 1), 2: thread("Alpha", "One", "second", 3), 3: thread("Alpha", "One", "third", 2),
		           4: thread("Beta", "One", "newest", 9), 5: thread("Alpha", "Two", "other", 5), 6: thread("", "Two", "no topic", 8)}
		archived = {3: threads.pop(3)}
		with patch.object(self.ledger, "question_threads", side_effect=[archived, threads] * 2), \
		     patch.object(topics, "_heading", lambda group, key: next(iter(group.values()))["project"]):
			whole = topics.listing()
			one = topics.listing("Two")
		two = ["Two: topic · questions · last use · titles", '  Alpha · 1 · 2026-01-05 · "other"']
		self.assertEqual(whole.split("\n"), ["One: topic · questions · last use · titles", '  Beta · 1 · 2026-01-09 · "newest"',
		                                     '  Alpha · 3 · 2026-01-03 · "second" | "third"', *two])
		self.assertEqual(one.split("\n"), two)
		with patch.object(topics, "_threads", lambda: {}):
			self.assertEqual(topics.listing(), "No topics yet.")

	def test_topic_command_refusals(self):
		"""The command goes through the server as a write; a project and a new label do not mix, and each refusal names the question."""
		from smk.session import server_client
		self.assertIn("q-topic", server_client.WRITES)
		n = self.new("master")
		self.assertIn("master.py q-topic lists them", self.hint(n))
		for args, said in ((("999", "X"), "Q999 not found"), (("--project", "home", str(n), "X"), "usage:"), ((str(n), "a\tb"), "single line"),
		                   ((str(n), "a\x1b[2Jb"), "single line")):
			code, out = F.cli("q-topic", *args)
			self.assertNotEqual(code, 0, args)
			self.assertIn(said, out)
		code, out = F.cli("q-topic", "--project", "No such project")
		self.assertNotIn("·", out)
		with patch.object(self.ledger, "archived_question_events", return_value=[
				{"kind": "q", "id": 998, "event": "add", "title": "T", "text": "Q", "ts": "2026-01-01T00:00:00Z"}]):
			from smk.cli import item_commands	# in this process: the archive is a stand-in
			with self.assertRaises(SystemExit) as refused:
				item_commands.cmd_q_topic("q-topic", ["998", "X"])
		self.assertEqual(str(refused.exception), "Q998 is archived: its topic cannot be changed")

	def test_topic_command(self):
		"""The master sets the topic of a question and lists every topic, closed questions included; a question without one gets a hint."""
		n, other = self.new("author"), self.new("author")
		hint = self.hint(n)
		self.assertIn("master.py q-topic lists them", hint)
		for number in (n, other):
			code, out = F.cli("q-topic", str(number), "Order topic", "--new-topic")
			self.assertEqual(code, 0, out)
		self.assertNotIn("q-topic", self.hint(n))
		self.assertTrue(self.do("reply", n))
		self.assertTrue(self.do("close", n))
		code, out = F.cli("q-topic")
		self.assertEqual(code, 0, out)
		self.assertRegex(out, r'Order topic · 2 · \d{4}-\d\d-\d\d · "[^"]*" \| "')
		self.assertNotEqual(F.cli("q-topic", str(n))[0], 0)

	def hint(self, n):
		return sys.modules["smk.ledger.chat"].reply_hint(n, self.thread(n))

	def test_stale_revision(self):
		"""A change that names an older revision is refused and leaves the question as it was."""
		cases = (("author", WAITING, ("followup", "reply")), ("author", CHOICE, ("answer", "followup", "close")),
		         ("author", ANSWERED, ("followup", "close")), ("master", CHOICE, ("answer", "close")))
		for starter, state, actions in cases:
			n = self.reach(starter, state)
			before = self.thread(n)
			for action in actions:
				with self.subTest(starter=starter, state=state, action=action):
					self.assertFalse(self.do(action, n, before["revision"] - 1))
					self.assertEqual(self.thread(n), before)

	def test_changes_that_keep_the_state(self):
		"""A script result, a bookmark, a title and a topic keep state, receipt and messages."""
		for starter, state in (("author", ANSWERED), ("author", CHOICE), ("author", WAITING), ("master", CLOSED)):
			n = self.reach(starter, state)
			if state != WAITING:
				self.ledger.set_question_read(n, True)
			def seen():
				return self.view(n), self.read(n), self.thread(n)["messages"]
			before = seen()
			changes = {
				"script": lambda: self.script_result(n),
				"bookmark": lambda: self.ledger.set_question_bookmark(n, True),
				"title": lambda: self.ledger.set_question_title(n, "Another title", self.thread(n)["revision"]),
				"topic": lambda: self.ledger.chat_write("set", n, topic="Other topic", revision=self.thread(n)["revision"]),
			}
			for name, change in changes.items():
				with self.subTest(starter=starter, state=state, change=name):
					change()
					self.assertEqual(seen(), before)


if __name__ == "__main__":
	unittest.main(failfast=True)

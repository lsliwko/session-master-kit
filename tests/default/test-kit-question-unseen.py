"""A master write never passes over an author message the session was not shown, whichever of the two comes first."""
import contextlib
import io
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
import dashfix as F
from dash_request import Client
sys.path.pop(0)


class UnseenAuthorMessage(unittest.TestCase):
	"""One claimed master on a private fixture; the writes run in this process."""

	@classmethod
	def setUpClass(cls):
		F.build()
		os.environ.update(F.ENV)
		cls.M = Client(F.KIT).api.D.M
		cls.ledger = cls.M._submod("ledger")
		cls.seen = sys.modules["smk.ledger.seen"]
		cls.chat = sys.modules["smk.ledger.chat"]
		F.cli("claim", "reader", check=True)

	def quiet(self, func, *args, **kw):
		"""Call FUNC; return (what it returned, what it printed)."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
			result = func(*args, **kw)
		return result, out.getvalue()

	def forget(self):
		"""No session was shown anything."""
		data = self.seen._load()
		data.pop("sessions", None)
		self.M.PC.state_files().write_json(self.seen._path(), data)

	def refusal(self, func, *args, **kw):
		"""FUNC must refuse; (the refusal, what was printed)."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.assertRaises(self.M.KitError) as caught:
			func(*args, **kw)
		return str(caught.exception), out.getvalue()

	def question(self, text="First message"):
		"""An author question that the session has been shown."""
		n = self.quiet(self.ledger.chat_write, "ask", None, text, "First")[0]
		self.show(n)
		return n

	def show(self, n):
		return self.quiet(self.ledger.item_show, "q", n)[1]

	def dashboard(self):
		"""The environment of a dashboard write: the author's."""
		return patch.dict(os.environ, {"SESSION_MASTER_DASHBOARD_WRITE": "1"})

	def author(self, n, text):
		with self.dashboard():
			self.quiet(self.ledger.chat_write, "followup", n, text)

	def answer(self, n, text):
		with self.dashboard():
			self.quiet(self.ledger.q_answer, n, text, dashboard=True)

	def author_asks(self, text):
		"""An author question from the dashboard: no session was shown it."""
		with self.dashboard():
			return self.quiet(self.ledger.chat_write, "ask", None, text, "First")[0]

	def reply(self, n, text="Noted"):
		self.quiet(self.ledger.chat_write, "reply", n, text)

	def messages(self, n):
		return self.ledger.question_snapshot()[3][n]["messages"]

	def refused(self, func, *args, **kw):
		"""FUNC must refuse and write nothing; return the refusal."""
		before = len(self.ledger.ledger_events())
		with self.assertRaises(self.M.KitError) as caught:
			self.quiet(func, *args, **kw)
		self.assertEqual(len(self.ledger.ledger_events()), before)
		self.assertEqual(caught.exception.code, 1)
		return str(caught.exception)

	def test_message_before_reply(self):
		"""The refusal holds the new message in full, the repeated command writes."""
		n = self.question()
		text = "No, the other one.\n" + "long " * 120 + "END"
		self.author(n, text)
		why = self.refused(self.reply, n)
		self.assertIn(text, why)
		self.assertIn("repeat the command", why)
		self.reply(n)
		self.assertEqual(self.messages(n)[-1]["side"], "master")

	def test_message_after_reply(self):
		"""A reply written first stands; the message behind it stays unread and holds the next write."""
		n = self.question()
		self.reply(n)
		self.author(n, "Correction")
		posts = self.M.read_inbox()[0]
		self.assertFalse(posts[-1].get("handled"))
		self.assertIn("Correction", self.refused(self.ledger.q_write, n, "Again"))
		self.quiet(self.ledger.q_write, n, "Again")

	def test_show_covers_older_messages(self):
		"""An author message older than the window of q-show is printed by q-show too, so the next write is not refused."""
		n = self.author_asks("The very first wish")
		for i in range(4):
			with self.dashboard():
				self.quiet(self.ledger.q_message, n, "Line %d" % i)
		out = self.show(n)
		self.assertIn("The very first wish", out)
		self.reply(n)

	def test_reopen_event_under_the_lock(self):
		"""The writer refuses a reopen over an author message, the guard for one that arrives after the command's own check."""
		n = self.question()
		self.reply(n)
		self.quiet(self.ledger.chat_write, "close", n)
		self.author(n, "One more thing")
		before = len(self.ledger.ledger_events())
		event = {"kind": "q", "id": n, "event": "reopen", "date": "2026-01-01", "text": "Again?"}
		with self.assertRaises(self.M.KitError) as caught:
			self.quiet(sys.modules["smk.ledger.append"].ledger_append, [event])
		self.assertIn("One more thing", str(caught.exception))
		self.assertEqual(len(self.ledger.ledger_events()), before)

	def test_message_between_check_and_write(self):
		"""The check under the ledger lock sees a message that arrived after the command read the question."""
		for command in ("reply", "write"):
			n = self.question()
			append = sys.modules["smk.ledger.append"]
			warm, done = append._warm, []

			def arrive():
				if not done:
					done.append(1)
					self.author(n, "Late " + command)
				warm()
			with patch.object(append, "_warm", arrive), self.assertRaises(self.M.KitError) as caught:
				self.quiet(self.reply if command == "reply" else self.ledger.q_write, *((n,) if command == "reply" else (n, "Text")))
			self.assertIn("Late " + command, str(caught.exception))
			self.assertEqual(self.messages(n)[-1]["side"], "author")

	def test_handled_and_done(self):
		"""q-handled and q-done wait for an answer and for its correction."""
		n = self.question()
		self.quiet(self.ledger.chat_write, "reply", n, "Which? (a) one (b) two", ask=True)
		self.answer(n, "(b)")
		self.assertIn("(b)", self.refused(self.ledger.q_handled, [n]))
		self.author(n, "Sorry, (a)")
		self.assertIn("Sorry, (a)", self.refused(self.ledger.q_handled, [n]))
		self.quiet(self.ledger.q_handled, [n])
		self.author(n, "And also this")
		self.assertIn("And also this", self.refused(self.ledger.q_answer, n, "closed", track=False, closure="master"))

	def test_answer_recorded_by_the_session(self):
		"""An answer the session typed in itself needs no q-show."""
		n = self.question()
		self.quiet(self.ledger.chat_write, "reply", n, "Go?", ask=True)
		self.quiet(self.ledger.q_answer, n, "yes")
		self.quiet(self.ledger.q_handled, [n])

	def test_race_of_write_and_handled_without_record(self):
		"""q-write (here an edit) and q-handled take their own start as the reference too."""
		append = sys.modules["smk.ledger.append"]
		for command in ("write", "handled"):
			n = self.quiet(self.ledger.chat_write, "ask", None, "First message", "First")[0]
			self.quiet(self.ledger.chat_write, "reply", n, "Which?", ask=True)
			if command == "handled":
				self.answer(n, "one")
				self.show(n)
			warm, done = append._warm, []

			def arrive():
				if not done:
					done.append(1)
					self.author(n, "Meanwhile " + command)
				warm()
			with patch.object(append, "_warm", arrive), self.assertRaises(self.M.KitError) as caught:
				self.quiet(*((self.ledger.q_write, n, "Other text", False, None, (), None, None, True) if command == "write" else (self.ledger.q_handled, [n])))
			self.assertIn("Meanwhile " + command, str(caught.exception))

	def test_sessions_are_separate(self):
		"""What one session was shown says nothing about another: a new session is held once."""
		n = self.question()
		self.author(n, "New")
		self.show(n)
		data = self.seen._load()
		data["sessions"] = {"424242": data["sessions"].popitem()[1]}	# all of it was shown to another session
		self.M.PC.state_files().write_json(self.seen._path(), data)
		self.assertIn("New", self.refused(self.reply, n))
		self.reply(n)

	def test_inbox_and_reminder_show_a_message(self):
		"""The answer notice of the inbox and the reminder line of the hooks count when they hold the whole message."""
		def asked(answer):
			n = self.question()
			self.quiet(self.ledger.chat_write, "reply", n, "Which?", ask=True)
			self.answer(n, answer)
			self.quiet(self.M.inbox, full=True)
			return n
		self.quiet(self.ledger.q_handled, [asked("Blue")])
		self.refused(self.ledger.q_handled, [asked("word " * 80)])	# the notice is cut
		k = self.question()
		self.author(k, "Short follow-up")
		self.ledger.note_printed("\n".join(self.ledger.pending_questions()))
		self.reply(k)

	def test_message_never_shown(self):
		"""A new question or answer holds q-handled, q-reply, q-write and q-done of a session that was never shown it."""
		n = self.author_asks("urgent: stop everything")
		for command in (lambda: self.reply(n), lambda: self.quiet(self.ledger.q_write, n, "Doing it"),
		                lambda: self.quiet(self.ledger.q_answer, n, "closed", track=False, closure="master")):
			self.forget()
			self.assertIn("urgent: stop everything", self.refused(command))
		k = self.quiet(self.ledger.q_add, "Install? (a) yes (b) no", title="Install")[0]
		self.answer(k, "do NOT install")
		why, out = self.refusal(self.ledger.q_write, k, "Installing")
		self.assertIn("do NOT install", why)
		self.assertNotIn("WARNING", out)	# refused before the turn picks an action
		self.forget()
		self.assertIn("do NOT install", self.refused(self.ledger.q_handled, [k]))

	def test_handled_without_an_answer(self):
		"""q-handled prints an unshown message also when there is nothing to receipt."""
		n = self.author_asks("Nothing to receipt")
		self.assertIn("Nothing to receipt", self.refused(self.ledger.q_handled, [n]))

	def test_baseline(self):
		"""Messages older than the record do not hold a write; their inbox post stays unread."""
		n = self.quiet(self.ledger.chat_write, "ask", None, "Old one", "First")[0]
		self.forget()
		os.remove(self.seen._path())	# as before the first use
		self.reply(n)
		self.assertFalse([p for p in self.M.read_inbox()[0] if "Q%d " % n in p["text"]][-1].get("handled"))
		self.author(n, "Newer")
		self.assertNotIn("Old one", self.refused(self.reply, n))
		k = self.question()
		self.reply(k)
		self.assertTrue([p for p in self.M.read_inbox()[0] if "Q%d " % k in p["text"]][-1].get("handled"))

	def test_baseline_precedes_the_first_message(self):
		"""The write of an author message takes the baseline before the message is saved."""
		os.remove(self.seen._path())
		n = self.author_asks("First after the upgrade")	# nobody else writes the record
		self.assertIn("First after the upgrade", self.refused(self.reply, n))

	def test_message_between_read_and_chat_write(self):
		"""q-write reads the turn, then a message arrives: the write is refused."""
		n = self.question()
		real, done = self.chat.chat_write, []

		def arrive(action, *args, **kw):
			if not done and action == "reply":
				done.append(1)
				self.author(args[0], "STOP, do not deploy")
			return real(action, *args, **kw)
		with patch.object(self.chat, "chat_write", arrive), self.assertRaises(self.M.KitError) as caught:
			self.quiet(self.ledger.q_write, n, "Deploying now.")
		self.assertIn("STOP, do not deploy", str(caught.exception))
		self.assertEqual(self.messages(n)[-1]["side"], "author")

	def test_printed_line_counts_one_message(self):
		"""The reminder line of the newest message does not count an older one; a cut preview counts nothing."""
		n = self.question()
		self.author(n, "IMPORTANT do not delete the folder " + "x" * 400)
		self.author(n, "thanks")
		self.ledger.note_printed("\n".join(self.ledger.pending_questions()))
		why = self.refused(self.reply, n)
		self.assertIn("IMPORTANT", why)
		self.assertNotIn("thanks", why)
		k = self.question()
		self.author(k, "long " * 120)
		self.ledger.note_printed("\n".join(self.ledger.pending_questions()))
		self.refused(self.reply, k)

	def test_long_output_counts_what_fits(self):
		"""A q-show above the limit of a tool result counts nothing; a refusal prints what fits, then the rest."""
		for full in (False, True):
			n = self.question()
			texts = ["%d " % i + "y" * 3900 for i in range(3)]
			for text in texts:
				self.author(n, text)
			self.quiet(self.ledger.item_show, "q", n, full=full)
			why = self.refused(self.reply, n)
			self.assertLess(len(why), 10000)
			self.assertIn(texts[1], why)
			self.assertNotIn(texts[2], why)
			self.assertIn("1 more", why)
			self.assertIn(texts[2], self.refused(self.reply, n))
			self.reply(n)
		k = self.question()
		self.author(k, "short")
		self.ledger.note_printed("Answer for Q%d: short. See master.py q-show %d." % (k, k) + "\n" + "z" * 9000)
		self.refused(self.reply, k)

	def test_trimmed_show(self):
		"""q-show counts only the messages it printed: an older one with no room left stays held."""
		n = self.question()
		long = "Buried " + "x" * 3900
		self.author(n, long)
		self.author(n, long + "too")
		for i in range(3):
			self.author(n, "Newest %d" % i)
		out = self.show(n)
		self.assertIn("1 more earlier author message", out)
		self.assertIn("too", self.refused(self.reply, n))

	def test_reopen_done_and_edit(self):
		"""q-reopen, and q-done when the message arrives under the lock, pass over nothing."""
		n = self.quiet(self.ledger.q_add, "Which? (a) one (b) two", title="Which")[0]
		self.answer(n, "not that")
		self.assertIn("not that", self.refused(self.ledger.item_reopen, "q", n, text="Again?"))
		append = sys.modules["smk.ledger.append"]
		for author_chat in (True, False):
			if author_chat:
				k = self.question()
				self.quiet(self.ledger.chat_write, "reply", k, "Close it?", ask=True)
			else:
				k = self.quiet(self.ledger.q_add, "Pick? (a) yes (b) no", title="Pick")[0]
			guard, done = append.store.kit_checkout_guard, []

			def arrive(path):	# the first step of ledger_append
				if not done:
					done.append(1)
					(self.author if author_chat else self.answer)(k, "Do not close")
				guard(path)
			with patch.object(append.store, "kit_checkout_guard", arrive), self.assertRaises(self.M.KitError) as caught:
				self.quiet(self.ledger.q_answer, k, "done", track=False, closure="master")
			self.assertIn("Do not close", str(caught.exception))

	def test_close_reason_is_no_author_message(self):
		"""The reason of q-done holds nobody."""
		k = self.quiet(self.ledger.q_add, "Pick? (a) yes (b) no", title="Pick")[0]
		self.quiet(self.ledger.q_answer, k, "not needed", track=False, closure="master")
		self.forget()	# a new session
		self.quiet(self.ledger.item_reopen, "q", k, text="Needed after all?")

	def test_dashboard_write_is_not_checked(self):
		"""A write of the dashboard, also from a server under an agent session, is the author's own."""
		n = self.author_asks("Unshown")
		with patch.dict(os.environ, {"SESSION_MASTER_DASHBOARD_WRITE": "1"}):
			self.quiet(self.ledger.chat_write, "reply", n, "Sent from the page")

	def test_waiting_run_records_nothing(self):
		"""A refusal of a run from the waiting folder is read by nobody: the next command is refused again."""
		n = self.question()
		self.author(n, "Queued over")
		with patch.dict(os.environ, {"SMK_REQUEST_WAITING": "1"}):
			self.refused(self.reply, n)
		self.assertIn("Queued over", self.refused(self.reply, n))

	def test_server_marks_waiting_runs(self):
		"""The server tells its child that the request comes from the waiting folder."""
		from smk.dashboard import server_v3
		envs = []

		def child(argv, cwd, env):
			envs.append(env.get("SMK_REQUEST_WAITING"))
			return 1, "", ""
		server_v3._READY.set()
		with patch.object(server_v3, "_run_child", child):
			for i, waiting in enumerate((True, False)):
				server_v3.run_request({"id": "%032x" % (i + 7), "argv": ["q-reply"], "env": {"SMK_REQUEST_WAITING": "1"}}, waiting=waiting)
		self.assertEqual(envs, ["1", ""])

	def test_sessions_are_kept_newest_first(self):
		"""The record keeps the last 200 writers; writing again moves a session to the newest."""
		for pid in range(1, 201):
			self.seen.mark({1: [1]}, pid)
		self.seen.mark({1: [1]}, 1)
		self.seen.mark({1: [1]}, 201)
		kept = self.seen._load()["sessions"]
		self.assertEqual(len(kept), self.seen.SESSIONS_KEPT)
		self.assertIn("1", kept)
		self.assertIn("201", kept)
		self.assertNotIn("2", kept)

	def test_inbox_wait_counts_only_whole_lines(self):
		"""inbox-wait counts an answer it printed whole, not one it cut."""
		inbox = sys.modules["smk.session.inbox"]
		for indent, whole in (("", True), ("x" * 300, False)):	# a long prefix (project tag, sender) pushes the notice past the cut
			n = self.question()
			self.quiet(self.ledger.chat_write, "reply", n, "Which?", ask=True)
			self.quiet(self.M.ack, 10 ** 6)
			self.answer(n, "Green")
			line = indent + "Answer for Q%d: Green. See master.py q-show %d." % (n, n)
			with patch.object(inbox.P, "session_activity", lambda *a: "idle"), patch.object(inbox, "inbox_collapse", lambda *a, **k: (0, [line])):
				self.quiet(inbox.wait_for_posts, os.getppid(), hours=0, other_after=0)
			if whole:
				self.quiet(self.ledger.q_handled, [n])
			else:
				self.refused(self.ledger.q_handled, [n])

	def test_sub_agent_hook_counts_nothing(self):
		"""The hook text given to a sub-agent does not count for the master."""
		from smk.hooks import common
		n = self.question()
		self.author(n, "For the master")
		line = self.ledger.pending_questions()
		for data, held in (({"agent_id": "a1"}, True), ({}, False)):
			with patch.object(common, "question_reminders", lambda d: []):
				self.quiet(common._context_hook, "session", "SessionStart", None, data, extra=line)
			if held:
				with patch.object(self.seen, "mark"):
					self.refused(self.reply, n)
			else:
				self.reply(n)

	def test_show_and_own_messages(self):
		"""q-show counts; a question or follow-up the session records itself needs none."""
		n = self.author_asks("From the page")
		self.show(n)
		self.reply(n)
		k = self.quiet(self.ledger.chat_write, "ask", None, "Typed in the chat", "First")[0]
		self.quiet(self.ledger.chat_write, "followup", k, "Typed as well")
		self.reply(k)

	def test_refusal_is_safe_for_a_terminal(self):
		"""Control characters of a refused message are not printed raw."""
		n = self.question()
		self.author(n, "red \x1b[31m text")
		self.assertNotIn("\x1b", self.refused(self.reply, n))

	def test_ack_stops_at_its_number(self):
		"""`ack N` neither moves over nor names posts above N."""
		for text in ("one", "two"):
			self.quiet(self.M.post, "worker", text)
		posts = self.M.read_inbox()[0]
		posts[-1]["handled"] = True
		self.M.PC.state_files().rewrite_jsonl(self.M.INBOX, posts, ensure_ascii=False)
		last = posts[-1]["inbox_id"]
		for number in (last - 1, last - 2):	# also a number below the cursor
			out = self.quiet(self.M.ack, number)[1]
			self.assertIn("handled up to #%d;" % number, out)
			self.assertEqual(self.M.read_inbox()[1], last - 1)

	def test_whole_output_counts(self):
		"""The size of all that q-show prints decides, not the size of the question block alone."""
		n = self.question()
		self.author(n, "At the end")
		out = self.show(n)
		block = out.split("\n  Read status:")[0]
		self.assertLess(len(block), len(out) - 1)
		for limit, counted in ((len(out) - 1, False), (len(out), True)):
			self.forget()
			with patch.object(self.seen, "PRINT_MAX", limit):
				self.show(n)
			if counted:
				self.reply(n)
			else:
				self.assertIn("At the end", self.refused(self.reply, n))

	def test_message_saved_while_show_runs(self):
		"""A q-show during which a message is saved counts nothing: neither the new one nor an older, unprinted one."""
		history = sys.modules["smk.ledger.history"]
		chat = sys.modules["smk.ledger.chat"]
		for owner, step in ((history, "_trim_conversation"), (chat, "question_snapshot")):	# while and right after the question is read
			with self.subTest(step=step):
				n = self.question()
				self.author(n, "Older one")
				real, done = getattr(owner, step), []

				def arrive(*args, **kw):
					block = real(*args, **kw)
					if not done:
						done.append(1)
						self.author(n, "Saved meanwhile")
					return block
				with patch.object(history, "SHOW_MESSAGES", 1), patch.object(owner, step, arrive):
					self.show(n)
				self.assertEqual(done, [1])
				why = self.refused(self.reply, n)
				self.assertIn("Saved meanwhile", why)
				self.assertIn("Older one", why)

	def test_unusable_record_releases_nothing(self):
		"""A record that exists but cannot be used takes no new baseline: each held message is shown once."""
		for content in ("{broken", "[]", "", "{}"):
			for other_first in (False, True):
				with self.subTest(content=content, other_first=other_first):
					n = self.question()
					self.author(n, "Still unseen")
					with open(self.seen._path(), "w") as record:
						record.write(content)
					if other_first:
						self.question()	# writes the record before the held question is touched
					self.assertIn("Still unseen", self.refused(self.reply, n))
					self.reply(n)

	def test_two_writers_lose_nothing(self):
		"""A second writer waits while the first one changes the record."""
		inside, release = threading.Event(), threading.Event()

		def slow(data):
			inside.set()
			release.wait(50)
			data.setdefault("sessions", {})["31"] = {}
		first = threading.Thread(target=self.seen._update, args=(slow,))
		second = threading.Thread(target=self.seen.mark, args=({1: [1]}, 32))
		first.start()
		self.assertTrue(inside.wait(50))
		second.start()
		second.join(0.3)	# without the lock it ends here and the first writer replaces its row
		release.set()
		first.join(50)
		second.join(50)
		self.assertLessEqual({"31", "32"}, set(self.seen._load()["sessions"]))

	def test_record_that_cannot_be_written(self):
		"""The message is still printed and refused; nothing counts."""
		n = self.question()
		self.author(n, "Not recordable")
		with patch.object(self.M.PC.state_files(), "write_json", side_effect=OSError("read-only")):
			self.assertIn("Not recordable", self.refused(self.reply, n))
		self.assertIn("Not recordable", self.refused(self.reply, n))

	def test_first_baseline_stays(self):
		"""A baseline another session saved after this one found none is kept."""
		os.remove(self.seen._path())
		real = self.seen._update

		def late(change):
			self.M.PC.state_files().write_json(self.seen._path(), {"baseline": {"1": 5}})
			return real(change)
		with patch.object(self.seen, "_update", late):
			self.assertEqual(self.seen._record({})["baseline"], {"1": 5})

	def test_title_and_picture_edits_are_not_held(self):
		"""Only an edit of the text is a message to the author."""
		n = self.quiet(self.ledger.q_add, "Which? (a) one (b) two", title="Which")[0]
		self.answer(n, "Unread")
		with self.dashboard():
			self.quiet(self.ledger.item_reopen, "q", n, text="Open again")	# open, the answer unread
		self.quiet(self.ledger.q_edit, n, title="New title")
		picture = os.path.join(F.PROJ, "unseen.png")
		with open(picture, "wb") as out:
			out.write(b"\x89PNG\r\n\x1a\n")
		self.quiet(self.ledger.q_add_pictures, n, [picture])
		self.refused(self.reply, n)

	def test_full_show_counts_every_message(self):
		"""q-show --full counts also the messages the short form leaves out."""
		n = self.question()
		for i in range(4):
			self.author(n, "Message %d" % i)
		self.quiet(self.ledger.item_show, "q", n, full=True)
		self.reply(n)

	def test_answer_notice_is_not_a_prefix(self):
		"""The notice of a newer answer does not count an older one that starts it."""
		n = self.question()
		self.author(n, "no")
		self.author(n, "no, stop")
		self.ledger.note_printed("Answer for Q%d: no, stop. See master.py q-show %d." % (n, n))
		why = self.refused(self.reply, n)
		self.assertNotIn("no, stop", why)

	def test_reminder_line_counts_its_own_question(self):
		"""The same text in another question stays unshown."""
		n, k = self.question(), self.question()
		self.author(n, "Same words")
		self.author(k, "Same words")
		self.ledger.note_printed("\n".join(line for line in self.ledger.pending_questions() if "Q%d " % k in line))
		self.assertIn("Same words", self.refused(self.reply, n))
		self.reply(k)

	def test_close_from_turn_master(self):
		"""An answer of the master that closes a waiting question does not pass over its message."""
		n = self.author_asks("new")
		self.assertIn("new", self.refused(self.ledger.q_answer, n, "closed", track=False, closure="master"))

	def test_reopen_from_turn_master(self):
		"""A reopen the turn would refuse still shows the message first."""
		n = self.author_asks("open one")
		self.assertIn("open one", self.refused(self.ledger.item_reopen, "q", n, text="Again?"))

	def test_answer_on_a_master_question_is_held(self):
		n = self.quiet(self.ledger.q_add, "Which? (a) yes (b) no", title="Which")[0]
		self.answer(n, "one")
		self.assertIn("one", self.refused(self.reply, n))

	def test_idle_close_gives_way_to_a_late_message(self):
		"""The close after days without a message is unchecked here: the revision of the question stops it."""
		append = sys.modules["smk.ledger.append"]

		def idle_question(title):
			n = self.quiet(self.ledger.q_add, title + "? (a) yes (b) no", title=title)[0]
			with self.dashboard():
				self.quiet(self.ledger.q_answer, n, "a", dashboard=True)
			F.cli("q-show", n, check=True)
			F.cli("q-reply", n, "Done as you said", check=True)
			F.cli("q-read", n, check=True)	# the receipt: an unread question never closes by itself
			return n
		later = time.time() + 8 * 86400
		control = idle_question("Control")
		self.assertIn(control, self.quiet(self.ledger.q_close_idle, now=later)[0])
		n = idle_question("Late")
		real, done = append.ledger_append, []

		def arrive(events, *args, **kw):
			if not done and events[0].get("id") == n:
				done.append(1)
				with self.dashboard():
					self.quiet(self.ledger.chat_write, "followup", n, "late")
			return real(events, *args, **kw)
		with patch.object(append, "ledger_append", arrive):
			closed = self.quiet(self.ledger.q_close_idle, now=later)[0]
		self.assertTrue(done)
		self.assertNotIn(n, closed)


if __name__ == "__main__":
	unittest.main()

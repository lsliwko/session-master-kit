"""An answer leaves a question open; it closes by Close, q-done or by itself after days without a message."""
import json
import os
import re
import sys
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client
sys.path.pop(0)

LATER = 8 * 86400


class QuestionSendClose(unittest.TestCase):
	"""Real ledger files, the master CLI and the in-memory dashboard handler."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture project and an in-memory dashboard client for it."""
		F.build()
		isolated_env = patch.dict(os.environ, F.ENV)
		isolated_env.start()
		cls.addClassCleanup(isolated_env.stop)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	def send(self, method, n, action, body=None, status=200):
		"""Return the data (or error) of one JSON request."""
		code, _, raw = self.client.request(method, f"/api/v2/questions{'/' + str(n) if n else ''}{action}",
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}, b"" if body is None else json.dumps(body).encode())
		if status is not None:
			self.assertEqual(code, status, raw[:400])
		return json.loads(raw)["data" if code < 400 else "error"]

	def get(self, n):
		"""The dashboard view of Q N."""
		return self.send("GET", n, "")

	def post(self, n, action, status=200, **body):
		"""POST ACTION on Q N for its current revision."""
		current = self.get(n)
		if action == "answer" and "prompt" in current:
			body.update(prompt=current["prompt"], chosen=None)
		return self.send("POST", n, "/" + action, dict(body, revision=current["revision"]), status)

	def answered(self, title, read=True, reply="Done as you said"):
		"""A master question, answered by the author and replied to by the master."""
		n = self.ledger.q_add(title + "?", title=title)
		self.post(n, "answer", answer="Yes")
		F.cli("q-reply", n, reply, check=True)
		if read:
			F.cli("q-read", n, check=True)
		return n

	def idle(self, later=LATER):
		"""The questions the tick closes LATER seconds from now."""
		return self.ledger.q_close_idle(now=time.time() + later)

	def test_answer_waits_for_the_master_and_q_done_closes(self):
		"""An answer keeps the question: it waits for the master, leaves the open list and only a close ends it."""
		n = self.ledger.q_add("Which colour?", title="Colour")
		self.post(n, "answer", answer="Green")
		view = self.get(n)
		self.assertEqual((view["turn"], view["chat"], view["open"]), ("master", True, False))
		self.assertNotIn(f"Q{n} [asked", F.cli("q-list", check=True)[1])
		self.assertIn(f"Q{n}", F.cli("q-list", "--master", check=True)[1])
		F.cli("q-reply", n, "Painted green", check=True)
		self.assertEqual(self.get(n)["turn"], "answered")
		F.cli("q-done", n, "finished", check=True)
		view = self.get(n)
		self.assertEqual((view["turn"], view["closure"]), ("closed", "master"))
		self.post(n, "followup", text="One more thing")
		self.assertEqual(self.get(n)["turn"], "master")

	def test_close_on_every_open_question(self):
		"""Close works while the question waits for the master, once it is answered, and from q-done in both states."""
		waiting = self.ledger.q_add("Waiting one?", title="Waiting one")
		self.post(waiting, "answer", answer="Yes")
		answered = self.answered("Answered one")
		asked = self.ledger.q_add("Open one?", title="Open one")
		for n in (waiting, answered):
			self.post(n, "close")
			self.assertEqual(self.get(n)["turn"], "closed")
		self.post(asked, "close", reason="not needed")
		self.assertEqual(self.get(asked)["turn"], "closed")
		done = self.ledger.q_add("Done one?", title="Done one")
		self.post(done, "answer", answer="Yes")
		F.cli("q-handled", done, check=True)
		F.cli("q-done", done, "finished", check=True)
		self.assertEqual(self.get(done)["turn"], "closed")

	def refused(self, n):
		"""q-done N fails and leaves Q N as it was."""
		before = self.get(n)
		code, out = F.cli("q-done", n, "installed")
		self.assertNotEqual(code, 0, out)
		self.assertIn(f"Q{n}: the author wrote last", out)
		after = self.get(n)
		self.assertEqual((after["turn"], after["revision"]), (before["turn"], before["revision"]))

	def test_no_close_over_a_message_of_the_author(self):
		"""q-done waits until the author's last message is handled or replied to."""
		n = self.ledger.q_add("Install it?", title="Install")
		self.post(n, "answer", answer="Yes")
		self.refused(n)
		F.cli("q-handled", n, check=True)
		self.post(n, "followup", text="STOP")
		self.refused(n)
		self.assertIn(f"Q{n}", F.cli("q-list", "--master", check=True)[1])
		F.cli("q-reply", n, "Stopped", check=True)
		F.cli("q-done", n, "installed", check=True)
		self.assertEqual(self.get(n)["turn"], "closed")
		author = self.send("POST", 0, "", {"text": "Never replied", "project": "First"}, 201)["question_id"]
		self.refused(author)

	def test_task_wait_ends_with_the_answer(self):
		"""A task blocked on a question runs again once the author has answered."""
		n = self.ledger.q_add("Block on this?", title="Blocker")
		F.cli("t-add", "--title", "Waits", "wait for the answer", check=True)
		tid = max(int(x.split()[0][1:]) for x in F.cli("t-list", check=True)[1].splitlines() if x.startswith("T"))
		F.cli("t-block", tid, "--on", f"Q{n}", check=True)
		self.post(n, "answer", answer="Go")
		view = json.loads(self.client.request("GET", f"/api/v2/tasks/{tid}")[2])["data"]
		self.assertEqual((view["waiting_questions"], view["answered_questions"]), ([], [n]))

	def test_continuous_of_an_old_ledger(self):
		"""A stored flag shows a closed question as answered until the next close; the request field does nothing."""
		n = self.ledger.q_add("Old flag?", title="Old flag")
		F.cli("q-done", n, "finished", check=True)
		self.ledger.ledger_append([{"kind": "q", "id": n, "event": "continuous", "continuous": True}])
		self.assertEqual(self.get(n)["turn"], "answered")
		self.post(n, "close")
		self.assertEqual(self.get(n)["turn"], "closed")
		made = self.send("POST", 0, "", {"text": "Running notes", "project": "First", "continuous": True}, 201)["question_id"]
		self.assertNotIn("continuous", self.get(made))
		self.post(made, "close", status=None)
		self.assertEqual(self.get(made)["turn"], "closed")

	def test_choices_of_a_reply_are_offered(self):
		"""A reply to an answer offers its choices, though the master started the question."""
		n = self.answered("Choices", reply="Then pick (a) left or (b) right")
		view = self.get(n)
		self.assertEqual(view["turn"], "answered")
		self.assertTrue(view["options"], view)

	def test_closes_by_itself(self):
		"""Seven days after a read reply of the master the question closes with its own mark."""
		n = self.answered("Idle")
		self.assertNotIn(n, self.idle(6 * 86400))
		self.assertIn(n, self.idle())
		view = self.get(n)
		self.assertEqual((view["turn"], view["closure"], view["closure_days"]), ("closed", "auto", 7))
		self.post(n, "followup", text="Again")
		view = self.get(n)
		self.assertNotIn("closure", view)
		self.assertNotIn("closure_days", view)

	def test_an_old_question_changed_into_information_stays_for_the_whole_time(self):
		"""The days count from the message as it stands now, not from the day the question was asked."""
		with patch.object(sys.modules["smk.ledger.store"], "ts_now", lambda: "2026-01-02T10:00:00+00:00"):
			n = self.ledger.q_add("Old one?", title="Old one")
		first = next(ev for ev in self.ledger.ledger_events(False) if ev["kind"] == "q" and ev["id"] == n and ev["event"] == "add")
		self.assertTrue(first["ts"].startswith("2026-01-02"), first["ts"])
		F.cli("q-write", n, "--replace", "--no-answer-needed", "--", "It is settled.", check=True)
		F.cli("q-read", n, check=True)
		self.assertNotIn(n, self.idle(6 * 86400))
		self.assertIn(n, self.idle())

	def test_what_stays_open(self):
		"""Unread, a choice for the author, a waiting author, an unfinished task and the setting 0 keep a question."""
		unread = self.answered("Unread", read=False)
		asks = self.answered("Asks")
		F.cli("q-write", asks, "--ask", "Which?\n(a) one\n(b) two", check=True)
		F.cli("q-read", asks, check=True)
		waiting = self.answered("Waits for master")
		self.post(waiting, "followup", text="And now?")
		busy = self.answered("Busy")
		F.cli("t-add", "--title", "Still open", "--question", busy, "work on it", check=True)
		author = self.send("POST", 0, "", {"text": "My own question", "project": "First"}, 201)["question_id"]
		F.cli("q-reply", author, "--ask", "Which?\n(a) one\n(b) two", check=True)
		F.cli("q-read", author, check=True)
		closed = self.idle()
		for n in (unread, asks, waiting, busy, author):
			self.assertNotIn(n, closed)
		approval = self.ledger.q_add("Use this picture?", title="Picture", approval=True, pictures=[self.picture()])
		self.send("POST", approval, "/review", {"action": "redo", "note": "darker", "revision": self.get(approval)["revision"]})
		F.cli("q-reply", approval, "Painted darker", check=True)
		F.cli("q-read", approval, check=True)
		self.assertNotIn(approval, self.idle())
		n = self.answered("Switched off")
		with patch.dict(self.client.api.D.M.CONFIG, {"questions": {"close_after_days": True}}):
			self.assertNotIn(n, self.idle(3 * 86400))
		with patch.dict(self.client.api.D.M.CONFIG, {"questions": {"close_after_days": 0}}):
			self.assertEqual(self.idle(), [])
		with patch.dict(self.client.api.D.M.CONFIG, {"questions": {"close_after_days": 2}}):
			self.assertIn(n, self.idle(3 * 86400))
		self.assertEqual(self.get(n)["closure_days"], 2)

	def picture(self):
		"""A small picture inside the fixture project."""
		path = os.path.join(F.PROJ, "shot.png")
		with open(path, "wb") as f:
			f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde")
		return path

	def test_a_finished_task_does_not_hold_a_question(self):
		"""A task in pre-release counts as finished."""
		n = self.answered("Pre-release")
		out = F.cli("t-add", "--title", "Shipped", "--question", n, "work", check=True)[1]
		tid = max(int(x) for x in re.findall(r"\bT(\d+)\b", out))
		self.assertNotIn(n, self.idle())
		F.cli("t-prerelease", tid, check=True)
		self.assertNotIn(n, self.idle())	# the task message is unread
		F.cli("q-read", n, check=True)
		self.assertIn(n, self.idle())

	def test_the_tick_closes_once_a_day_also_without_upkeep(self):
		"""The master's round names what it closed, with maintenance switched off too, and looks again a day later."""
		upkeep = self.client.api.D.M._submod("maintenance")
		later = time.time() + 30 * 86400
		first = self.answered("First round")
		with patch.dict(self.client.api.D.M.CONFIG, {"maintenance": {"enabled": False}}):
			self.assertIn(f"Q{first}", upkeep.loop_step(later) or "")
			second = self.answered("Second round")
			self.assertIsNone(upkeep.loop_step(later + 3600))
			self.assertEqual(self.get(second)["turn"], "answered")
			self.assertIn(f"Q{second}", upkeep.loop_step(later + 90000) or "")

	def test_a_new_prompt_after_a_conversation_stays_a_conversation(self):
		"""After an answer and a follow-up, asking again keeps the chat."""
		n = self.ledger.q_add("Talk?", title="Talk")
		self.post(n, "answer", answer="Yes")
		self.post(n, "followup", text="Also this")
		F.cli("q-reply", n, "Both done", check=True)
		F.cli("q-write", n, "One more: which?", check=True)
		self.assertTrue(self.get(n)["chat"])

	def test_older_events(self):
		"""An answer with an ID closes an older question without ending its flag; a close ends the flag."""
		n = self.ledger.q_add("Older?", title="Older")
		self.ledger.ledger_append([{"kind": "q", "id": n, "event": "continuous", "continuous": True}])
		self.ledger.ledger_append([{"kind": "q", "id": n, "event": "answer", "text": "Yes", "answer_id": "a" * 32}])
		self.assertEqual(self.get(n)["turn"], "answered")
		self.assertIn(n, self.ledger.continuous_questions(self.ledger.ledger_events(False)))
		self.post(n, "close")
		self.assertNotIn(n, self.ledger.continuous_questions(self.ledger.ledger_events(False)))

	def test_archive_keeps_what_is_needed(self):
		"""A closed conversation stays readable once archived; a follow-up keeps a question out of the archive."""
		done, again = self.answered("Archived one"), self.answered("Written again")
		for n in (done, again):
			self.post(n, "followup", text="Thanks")
			F.cli("q-reply", n, "Welcome", check=True)
			self.post(n, "close")
			F.cli("q-handled", n, check=True)
		self.post(again, "followup", text="Once more")
		F.cli("archive-state", "--only", "ledger", "--older-than", "0", check=True)
		self.assertIn("Welcome", F.cli("q-show", done, check=True)[1])
		self.assertEqual(self.get(done)["turn"], "closed")
		self.assertTrue(self.ledger.archived_question_events([done]))
		self.assertFalse(self.ledger.archived_question_events([again]))
		self.assertEqual(self.get(again)["turn"], "master")

	def test_a_closed_question_takes_no_second_close(self):
		"""Close on a closed question is refused and writes nothing."""
		n = self.answered("Closed twice")
		self.post(n, "close")
		before = self.get(n)["revision"]
		self.post(n, "close", status=409)
		self.assertEqual(self.get(n)["revision"], before)


if __name__ == "__main__":
	unittest.main()

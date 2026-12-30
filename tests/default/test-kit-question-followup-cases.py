"""Follow-ups and replies on questions: list place, approvals, exports, archived questions and the stored turn."""
import base64
import importlib
import json
import os
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client
sys.path.pop(0)

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
CHOICES = "Keep it?\n(a) yes\n(b) no"


class FollowupCases(unittest.TestCase):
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

	def send(self, method, path, body=None, status=200):
		"""Return the data (or error) of one JSON request below /api/v2/."""
		code, _, raw = self.client.request(method, "/api/v2/" + path,
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}, b"" if body is None else json.dumps(body).encode())
		if status is not None:
			self.assertEqual(code, status, raw[:400])
		return json.loads(raw)["data" if code < 400 else "error"]

	def get(self, n):
		"""The dashboard view of Q N."""
		return self.send("GET", f"questions/{n}")

	def post(self, n, verb, status=200, **body):
		"""POST VERB on Q N for its current revision."""
		current = self.get(n)
		if verb == "answer":
			body.update(prompt=current["prompt"], chosen=None)
		return self.send("POST", f"questions/{n}/{verb}", dict(body, revision=current["revision"]), status)

	def row(self, n):
		"""The list row of Q N."""
		data = self.send("GET", "questions")
		return next(row for row in data["open"] + data["other"] if row["id"] == n)

	def picture(self, name):
		"""A picture file of the fixture project."""
		path = os.path.join(F.PROJ, name)
		with open(path, "wb") as stream:
			stream.write(PNG)
		return path

	def reviewed(self, title):
		"""An approval question which the user approved."""
		n = self.ledger.q_add(title + "?", title=title, pictures=[self.picture(title + ".png")], approval=True)
		self.post(n, "review", action="approve", option="A")
		return n

	def test_a_reply_to_an_answer_sorts_as_a_reply(self):
		"""An answer the master replied to but did not mark as handled is an unread reply, not a waiting one."""
		n = self.send("POST", "questions", {"text": "My own question", "project": "First"}, 201)["question_id"]
		F.cli("q-reply", n, "--ask", CHOICES, check=True)
		self.post(n, "answer", answer="a")
		F.cli("q-write", n, "Done.", check=True)
		row = self.row(n)
		self.assertEqual((row["turn"], row["master_replied"], row["answer_handled"]), ("answered", True, False))
		self.assertEqual(row["rank"], [1, 4])

	def test_an_answer_before_a_new_ask_is_not_unhandled(self):
		"""The page takes `answer_handled: false` as waiting, so it never comes with a question to the user."""
		n = self.ledger.q_add("Again?", title="Again")
		self.post(n, "answer", answer="Yes")
		F.cli("q-reply", n, "--ask", "Which?", check=True)
		self.assertEqual((self.get(n)["turn"], self.get(n)["answer_handled"]), ("author", None))

	def test_a_plain_ask_after_a_followup_ends_the_approval(self):
		"""Its choices are offered and answered; the review buttons are gone."""
		for title, command in (("Replied", "q-reply"), ("Written", "q-write")):
			n = self.reviewed(title)
			self.post(n, "followup", text="One more thing")
			F.cli(command, n, "--ask", CHOICES, check=True)
			view = self.get(n)
			self.assertEqual((view["turn"], view["open"], view["approval"]), ("author", True, False), command)
			self.assertEqual(len(view["options"]), 2, view["options"])
			self.assertFalse(self.row(n)["approval"])
			self.post(n, "answer", answer="a")

	def test_a_plain_reopen_after_a_followup_ends_the_approval(self):
		"""q-write on a replied follow-up reopens the question with a plain prompt."""
		n = self.reviewed("Reopened")
		self.post(n, "followup", text="One more thing")
		F.cli("q-reply", n, "Noted", check=True)
		F.cli("q-write", n, "--default", "a", CHOICES, check=True)
		self.assertEqual((self.get(n)["open"], self.get(n)["approval"]), (True, False))
		self.post(n, "answer", answer="a")

	def test_new_pictures_after_a_followup_are_approved_again(self):
		"""A new draft keeps the review buttons."""
		n = self.reviewed("Redrawn")
		self.post(n, "followup", text="Other colour")
		F.cli("q-reply", n, "--ask", "--picture", self.picture("second.png"), "Approve the new draft?", check=True)
		self.assertTrue(self.get(n)["approval"])
		self.post(n, "review", action="approve", option="A")

	def test_a_new_ask_without_a_followup_stays_an_approval(self):
		"""Only a follow-up of the user turns the next ask into a plain one."""
		n = self.reviewed("Again approved")
		F.cli("q-reply", n, "--ask", "Once more?", check=True)
		self.assertTrue(self.get(n)["approval"])

	def test_followups_are_not_exported_as_decisions(self):
		"""Only answers are decisions; a follow-up of a master question and the reply to it are talk."""
		n = self.ledger.q_add("Colour?", title="Colour", topic="Paint")
		self.post(n, "answer", answer="red")
		self.post(n, "followup", text="is red in stock?")
		F.cli("q-write", n, "Yes, 40 cans.", check=True)
		self.post(n, "followup", text="what about delivery?")
		F.cli("q-write", n, "--ask", "Which day?", check=True)
		self.post(n, "answer", answer="Monday")
		closed = self.ledger.q_add("Size?", title="Size", topic="Paint")
		F.cli("q-done", closed, "dropped", check=True)
		self.post(closed, "followup", text="why did you drop it?")
		made = self.post(n, "export")
		with open(os.path.join(F.PROJ, made["path"]), encoding="utf-8") as stream:
			text = stream.read()
		for absent in ("is red in stock", "40 cans", "delivery", "why did you drop"):
			self.assertNotIn(absent, text)
		for present in ("Colour?", "> red", "Which day?", "Monday"):
			self.assertIn(present, text)
		self.assertEqual(text.count("**Decision"), 3)	# red, Monday and the q-done note

	def test_an_archived_question_says_so(self):
		"""The page shows no write box for it; a follow-up is refused."""
		n = self.ledger.q_add("Old?", title="Old")
		self.post(n, "answer", answer="Yes")
		F.cli("q-handled", n, check=True)
		F.cli("q-done", n, "done", check=True)
		self.assertIs(self.get(n)["archived"], False)
		F.cli("archive-state", "--older-than", "0", check=True)
		self.assertIs(self.get(n)["archived"], True)
		self.post(n, "followup", status=409, text="Still there?")

	def test_the_open_question_of_the_master_takes_no_followup(self):
		"""The writer refuses it, whoever calls."""
		n = self.ledger.q_add("Plain?", title="Plain")
		with self.assertRaisesRegex(Exception, "cannot accept followup"):
			self.ledger.chat_write("followup", n, "Not yet", revision=self.get(n)["revision"])

	def test_a_console_answer_to_a_followed_up_question_is_not_stale(self):
		"""A question which changes between reading and saving the answer refuses it."""
		n = self.ledger.q_add("Stale?", title="Stale")
		self.post(n, "answer", answer="Yes")
		self.post(n, "followup", text="Wait")
		F.cli("q-reply", n, "--ask", "Which?", check=True)
		cmds, urandom, changes = importlib.import_module("smk.ledger.question_cmds"), os.urandom, []

		def changed(size):
			if not changes:	# between reading the conversation and saving the answer
				changes.append(1)
				F.cli("q-write", n, "--replace", "Changed meanwhile", check=True)
			return urandom(size)
		with patch.object(cmds.os, "urandom", changed), self.assertRaisesRegex(Exception, "changed"):
			self.ledger.q_answer(n, "a")

	def test_the_stored_record_of_a_followed_up_question(self):
		"""An answer of an older kit (no `stays`) after a follow-up leaves the stored turn with the master."""
		n = self.ledger.q_add("Stored?", title="Stored")
		self.post(n, "answer", answer="Yes")
		self.post(n, "followup", text="Also this")
		revisions, places = (importlib.import_module("smk.ledger." + name) for name in ("revisions", "places"))

		def stored():
			return revisions.load(places.ledger_path(), fresh=True).values[f"Q{n}"]
		self.assertEqual((stored()["turn"], stored()["chat"]), ("master", True))
		F.cli("q-reply", n, "--ask", "Which?", check=True)
		self.ledger.ledger_append([{"kind": "q", "id": n, "event": "answer", "text": "a", "answer_id": "0" * 32}])
		self.assertEqual((stored()["turn"], stored()["chat"]), ("master", True))


if __name__ == "__main__":
	unittest.main()

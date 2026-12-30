"""One-click answers and questions for information: a text to be answered offers two real choices or none, and
`--no-answer-needed` marks a confirmation or status update which never waits for the user."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
import dashfix as F
from dash_request import Client
import fixture_cli
sys.path.pop(0)

ONE = "exactly one"
NOT_FOR = "--no-answer-needed is for"
TWO = "Which? (a) blue (b) green"
CHOICES = {	# text: the letters of its choices
	"(a) red\n(b) blue": "ab", "How many item(s)? (a) one (b) two": "ab", "*(a) red* or *(b) blue*": "ab", "_(a) red_ _(b) blue_": "ab",
	'Take "(a) red (b) blue': "ab", "Choose:(a) red;(b) blue": "ab", "word(a) red (b) blue (c) green": "bc",
	"Which file(s) do you want?": "", "The fault(e) and the part(b) of it?": "", "Version 2(b) or 3(c)?": ""}


class Information(unittest.TestCase):
	"""One isolated project; each case uses questions of its own."""

	@classmethod
	def setUpClass(cls):
		F.build(data=False)
		isolated = patch.dict(os.environ, F.ENV)
		isolated.start()
		cls.addClassCleanup(isolated.stop)
		cls.client = Client(F.KIT)
		run = subprocess.run

		def writers_here(cmd, **options):
			if list(cmd[1:3]) == ["-I", "-c"]:
				return fixture_cli.code(cmd[3], cmd[4:], **options)
			return run(cmd, **options)
		writers = patch.object(subprocess, "run", writers_here)
		writers.start()
		cls.addClassCleanup(writers.stop)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	# helpers
	def ok(self, *args):
		code, out = F.cli(*args)
		self.assertEqual(code, 0, (args, out))
		return out

	def add(self, text, *options):
		out = self.ok("q-add", "--title", "T", *options, "--", text)
		return int(out.split("added Q")[1].split(":")[0])

	def refused(self, why, *args):
		"""The command fails with WHY and writes nothing."""
		before = self.ledger.ledger_events(False)
		code, out = F.cli(*args)
		self.assertNotEqual(code, 0, (args, out))
		self.assertIn(why, out, args)
		self.assertEqual(len(self.ledger.ledger_events(False)), len(before), (args, out))

	def thread(self, n):
		return self.ledger.question_threads(self.ledger.ledger_events(False))[n]

	def state(self, n):
		t = self.thread(n)
		return t["turn"], bool(t.get("info"))

	def request(self, method, path, body=None):
		code, _, raw = self.client.request(method, "/api/v2" + path, {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
		                                   b"" if body is None else json.dumps(body).encode())
		self.assertLess(code, 300, raw)
		return json.loads(raw)["data"]

	def rows(self):
		data = self.request("GET", "/questions")
		return {group: {row["id"]: row for row in data[group]} for group in ("open", "other")}

	def waits_for_user(self, n):
		return n in self.rows()["open"] or ("Q%d " % n) in self.ok("q-list")

	# one one-click answer
	def test_one_answer_is_refused_everywhere(self):
		add = ("q-add", "--title", "T")
		for text in ("All done. (a) OK", "All done. (a) OK, go on (b) Change something: write it here",
		             "Ready. (a) OK, go on (b) something else", "Ready.\n(a) Go on\n(b) Other: tell me what to change",
		             "Ready. (A) Start", "Ready. (A) Start (B) Something else", "Ready. (f) Start", "Ready.\n(a)\nStart"):
			with self.subTest(text=text):
				self.refused(ONE, *add, "--", text)
		self.refused(ONE, *add, "--default", "keep it", "--", "Keep it or not.")
		self.refused(ONE, *add, "--default", "keep it", "--", "Keep it? (a) Something else")	# the default is the one real answer
		n = self.add(TWO)
		self.refused(ONE, "q-edit", str(n), "--text", "Fine? (a) OK")
		self.refused(ONE, "q-write", str(n), "--replace", "--", "Fine? (a) OK")
		self.refused(ONE, "q-write", str(n), "--replace", "--default", "a", "--", "Fine? (a) OK")
		self.refused(ONE, "q-split", str(n), "--", "Fine? (a) OK")
		self.ok("q-answer", str(n), "a")
		self.refused(ONE, "q-reply", str(n), "--ask", "--", "Sure? (a) yes")
		self.refused(ONE, "q-reply", str(n), "--ask", "--default", "yes", "--", "Sure?")
		self.ok("q-reply", str(n), "--", "Noted.")
		self.refused(ONE, "q-write", str(n), "--", "Again? (a) yes")
		self.refused(ONE, "q-reopen", str(n), "--", "Again? (a) yes")

	def test_an_edit_counts_the_default_that_stays(self):
		"""A new text without options leaves the default as the only answer; with an empty default there is none."""
		n = self.add(TWO, "--default", "a")
		for command in (("q-edit", str(n), "--text", "What now?"), ("q-write", str(n), "--replace", "--", "What now?")):
			self.refused("keeps its default", *command)
		self.ok("q-edit", str(n), "--text", "Now? (a) red (b) black")
		self.ok("q-edit", str(n), "--text", "What now?", "--default", "")
		self.assertNotIn("Default", self.ok("q-show", str(n)))
		self.ok("q-edit", str(n), "--text", "What then?")

	def test_the_check_reads_the_options_the_dashboard_shows(self):
		"""Each text has as many answers for the check as buttons in the dashboard; a plural "(s)" is no answer."""
		from smk.cli import options
		from smk.dashboard import questions
		for text in (TWO, "(A) yes (B) no", "(a)\nyes\n(b)\nno", "(f) one; (z) two", "None at all.", "(a)\n(b) two", "Choose:(a) x (b) y", *CHOICES):
			with self.subTest(text=text):
				self.assertEqual(len(options.labelled_options(text)), len(questions.question_options(text)))

	def test_a_letter_directly_behind_a_word_is_no_choice(self):
		"""One table of texts for the check of the commands, the ledger and the buttons."""
		from smk.cli import options
		from smk.dashboard import questions
		from smk.ledger import merge
		for text, letters in CHOICES.items():
			with self.subTest(text=text):
				self.assertEqual("".join(options.labelled_options(text)), letters)
				self.assertEqual("".join(options.q_options(text)), letters if len(letters) > 1 else "")
				self.assertEqual("".join(button[1] for button in questions.question_options(text)), letters)
				asked = [{"kind": "q", "id": 1, "event": "reopen", "text": text}]
				self.assertEqual(merge._asks_choice(asked, 1, {"author_wrote": True, "approval": False}), bool(letters))
		self.assertEqual(questions.question_options("(a) keep the file(s) here (b) delete"), ["(a) keep the file(s) here", "(b) delete"])
		self.assertEqual(options.q_options("(a) mend the fault(e) now (b) wait"), {"a": "mend the fault(e) now", "b": "wait"})
		words = "Keep the file (including its history); archive the previous version in a separate folder"
		text = "(a) " + words + " (b) wait"
		self.assertEqual(questions.question_options(text), ["(a) " + words, "(b) wait"])
		self.assertEqual(options.q_options(text)["a"], words)

	def test_two_answers_none_and_free_text_beside_two_are_accepted(self):
		for text in (TWO, "What name should it have?", "(a) blue (b) green (c) something else", "(a) write the file (b) delete it",
		             "See `(a)` in the guide. What now?", "Which file(s) do you want?", "You wrote \u201cline 1\n(a) 2\u201d. What now?", "(A) blue (B) green"):
			with self.subTest(text=text):
				self.assertEqual(self.state(self.add(text)), ("author", False))

	# the flag
	def test_flag_is_refused_where_an_answer_is_needed(self):
		add = ("q-add", "--title", "T", "--no-answer-needed")
		for why, args in (("excludes --ask", ("--default", "a", "--", "Done.")),
		                  ("labelled options", ("--", "Done. (a) OK")),
		                  ("labelled options", ("--", TWO)), ("labelled options", ("--", "Done. (A) yes (B) no")),
		                  ("stands in the text", ("--", "Done --no-answer-needed")),
		                  ("question mark", ("--", "Done. Is that right?")),
		                  ("question mark", ("--", "Shall I go on?\nThe rest is done.")),
		                  ("action buttons", ("--action", "Run", "x.sh", "--", "Done.")),
		                  ("--blocks", ("--blocks", "1", "--", "Done."))):
			with self.subTest(why=why, args=args):
				self.refused(why, *add, *args)
		n = self.add(TWO)
		self.refused("excludes --ask", "q-write", str(n), "--replace", "--ask", "--no-answer-needed", "--", "Done.")
		self.refused("question mark", "q-write", str(n), "--replace", "--no-answer-needed", "--", "Done?")
		self.refused("--replace", "q-write", str(n), "--no-answer-needed", "--", "Done.")
		for command in (("q-write", str(n), "--replace"), ("q-reply", str(n)), ("q-write", str(n), "--note"), ("q-split", str(n))):
			self.refused("stands in the text", *command, "--", "Ready --no-answer-needed")
		self.refused("stands in the text", "q-add", "--title", "T", "--", "Ready --no-answer-needed")
		self.refused("action buttons", "q-add", "--title", "T", "--action", "Run", "x.sh", "--no-answer-needed", "--", "Done.")	# no argument of the script

	def test_a_cited_question_is_no_question(self):
		for text in ('You asked "why?" and it is fixed.', 'You asked: "Is it done?"', "> Is it done?\nYes, it is.",
		             "Done, see `a?` and:\n```\nwhy?\n```", "It's done; you asked 'really?' It's real."):
			with self.subTest(text=text):
				self.assertEqual(self.state(self.add(text, "--no-answer-needed")), ("answered", True))

	# state
	def check_information(self, n, text):
		self.assertEqual(self.state(n), ("answered", True))
		self.assertFalse(self.waits_for_user(n))
		row, detail = self.rows()["other"][n], self.request("GET", f"/questions/{n}")
		for found in (row, detail):
			self.assertEqual((found["info"], found["turn"], found["read"]), (True, "answered", False), found)
		self.assertEqual((detail["options"], detail["default"], detail["open"]), ([], "", False))
		self.assertIn(text, detail["messages"][-1]["text"])
		self.assertIn("For information", self.ok("q-list", "--all"))

	def test_new_question_for_information_and_the_user_writes_into_it(self):
		out = self.ok("q-add", "--title", "Status", "--no-answer-needed", "--", "The build is done.")
		n = int(out.split("added Q")[1].split(":")[0])
		self.assertIn("does not wait for the author", out)
		self.check_information(n, "The build is done.")
		self.assertNotIn(f"ASK NEXT: Q{n} ", self.ok("q-list"))
		revision = self.thread(n)["revision"]
		self.request("POST", f"/questions/{n}/followup", {"text": "And the tests?", "revision": revision})
		self.assertEqual(self.state(n), ("master", False))
		self.assertNotIn("info", self.rows()["other"][n])
		self.ok("q-reply", str(n), "--no-answer-needed", "--", "Green too.")
		self.check_information(n, "Green too.")

	def test_waiting_question_leaves_the_list_and_can_ask_again(self):
		n = self.add(TWO, "--default", "a")
		self.assertTrue(self.waits_for_user(n))
		self.ok("q-write", str(n), "--replace", "--no-answer-needed", "--", "Decided already: blue.")
		self.check_information(n, "Decided already: blue.")
		self.assertNotIn("Default", self.ok("q-show", str(n)))
		self.ok("q-write", str(n), "--", "Change it? (a) keep (b) change")
		self.assertEqual(self.state(n), ("author", False))
		self.assertTrue(self.waits_for_user(n))
		self.ok("q-answer", str(n), "a")

	def test_reopen_and_write_on_an_answered_question(self):
		for command in ("q-reopen", "q-write"):
			with self.subTest(command=command):
				n = self.add(TWO)
				self.ok("q-answer", str(n), "a")
				self.ok("q-handled", str(n))
				out = self.ok(command, str(n), "--no-answer-needed", "--", "Painted blue.")
				self.assertNotIn("asks the author again", out)
				self.check_information(n, "Painted blue.")
				self.ok("q-done", str(n))
				self.assertEqual(self.state(n)[0], "closed")
				self.ok("q-reopen", str(n), "--", "Again: (a) keep (b) change")
				self.assertEqual(self.state(n), ("author", False))

	# tasks
	def test_no_task_waits_for_information(self):
		self.ok("t-add", "--title", "Paint", "--", "Paint it")
		task = max(e["id"] for e in self.ledger.ledger_events(False) if e["kind"] == "t")
		told = self.add("Blue is in stock.", "--no-answer-needed")
		self.refused("for information", "t-block", str(task), "--on", f"Q{told}")
		n = self.add(TWO)
		self.ok("t-block", str(task), "--on", f"Q{n}")
		out = self.ok("q-write", str(n), "--replace", "--no-answer-needed", "--", "No choice is left.")
		self.assertIn(f"T{task} waits for Q{n}: no answer will come", out)
		self.assertIn(f"Q{n}", self.ok("t-show", str(task)))
		self.assertIn("Blocked by", self.ok("t-show", str(task)))

	def test_merge_keeps_the_waiting_state(self):
		waiting, told = self.add(TWO), self.add("Blue is in stock.", "--no-answer-needed")
		self.ok("q-merge", str(waiting), str(told))
		self.assertEqual(self.state(waiting), ("author", False))
		self.assertTrue(self.waits_for_user(waiting))

	def test_records_without_the_field_read_as_before(self):
		events = [{"kind": "q", "id": 1, "event": "add", "title": "Old", "text": "Old one? (a) OK", "ts": "2026-01-01T10:00:00"}]
		thread = self.ledger.question_threads(events)[1]
		self.assertEqual((thread["turn"], thread.get("info")), ("author", None))
		events.append({"kind": "q", "id": 1, "event": "edit", "text": "Told.", "no_answer": True, "ts": "2026-01-02T10:00:00"})
		thread = self.ledger.question_threads(events)[1]
		self.assertEqual((thread["turn"], thread.get("info")), ("answered", True))


if __name__ == "__main__":
	unittest.main()

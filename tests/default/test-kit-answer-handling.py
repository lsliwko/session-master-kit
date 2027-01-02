"""Offline checks for answer delivery, handling receipts and reminders."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import dashfix as F
from dash_request import Client

tp = tkit.load_path("task_progress", ROOT / "examples/plugins/task_progress.py")


class AnswerHandling(unittest.TestCase):
	"""Check answer delivery, handling receipts and reminders across master sessions."""

	@classmethod
	def setUpClass(cls):
		"""Load the dashboard client and ledger from a temporary kit copy."""
		tkit.copy_kit(F.KIT, tkit.kit_dir(root=ROOT), skip=(".state", "__pycache__", "plugins", ))
		Path(F.ENV["HOME"]).mkdir()
		F.ENV["MASTER_LEDGER_FILE"] = str(Path(F.ENV["MASTER_QUESTIONS_FILE"]).with_name("ledger.jsonl"))
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.master = cls.client.api.D.M
		cls.ledger = cls.master._submod("ledger")

	def setUp(self):
		"""Reset the ledger, inbox, cursor and ownership files before each test."""
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		for path in (self.master.INBOX, self.master.INBOX + ".offset", self.master.INBOX + ".top", self.master.CURSOR, self.master.LOCK, self.master.FENCE_FILE):
			Path(path).unlink(missing_ok=True)
		shutil.rmtree(Path(self.master.INBOX).parent / "archive", ignore_errors=True)

	def cli(self, *args):
		"""Run a fixture CLI command and return its output after checking success."""
		return F.cli(*args, check=True)[1]

	def request(self, path="", body=None, expected=200):
		"""Send a question API request, assert the expected status and return its data."""
		if path.endswith("/answer") and body is not None:
			current = self.request(path.removesuffix("/answer"))
			if "prompt" in current:
				body = dict({"revision": current["revision"], "prompt": current["prompt"], "chosen": None}, **body)
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		code, _, data = self.client.request("GET" if body is None else "POST", "/api/v2/questions" + path,
		                                    headers, b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, expected, data)
		return json.loads(data).get("data")

	def add(self, title, *flags):
		"""Add a question through the CLI and return its numeric ID."""
		return int(re.search(r"added Q(\d+)", self.cli("q-add", "--title", title, *flags, "Choose an option"))[1])

	def test_dashboard_thread_handover(self):
		"""A detached dashboard follows a new thread while stale or sibling writers remain blocked."""
		with patch.dict(F.ENV, SESSION_MASTER_PROVIDER="gpt", CODEX_SESSION_ID="root", CODEX_THREAD_ID="old"), \
		     patch.dict(os.environ, F.ENV):
			self.cli("claim", "first")
			old_env, _ = self.client.api.D._master_env()
			with patch.dict(F.ENV, CODEX_THREAD_ID="new"):
				self.cli("claim", "second")
			with patch.dict(F.ENV, old_env):
				self.assertIn("stale fence", F.cli("q-add", "--title", "Stale writer", "Blocked?")[1])
			self.assertIn("thread mismatch", F.cli("q-add", "--title", "Sibling writer", "Blocked?")[1])
			n = self.request("", {"text": "Question after handover"}, 201)["question_id"]
			self.assertEqual(self.request(f"/{n}")["messages"][0]["text"], "Question after handover")
			self.assertEqual(os.environ["CODEX_THREAD_ID"], "old")
			self.assertEqual(self.client.api.D._master_env()[0]["CODEX_THREAD_ID"], "new")

	def test_dashboard_chat_and_ack_across_fences(self):
		"""Check that dashboard answers survive a master change and require a handling receipt beyond inbox acknowledgment."""
		n = self.add("Routing")
		self.cli("claim", "previous")
		dashboard = self.client.api.D
		old_env, old_lock = dashboard._master_env()
		lock = dict(old_lock, pid=os.getpid(), lstart=self.master.proc_start_time(os.getpid()), name="other",
		            fence_token=old_lock["fence_token"] + 1)
		self.master.write_lock(lock)
		self.assertIn("BLOCKED (master lock)", F.cli("q-answer", n, "Incorrect session")[1])
		path = f"/{n}"
		revision = self.request(path)["revision"]
		with patch.object(dashboard, "_master_env", return_value=(old_env, old_lock)):
			self.request(path + "/answer", {"answer": "Proceed", "revision": revision})
			self.request(path + "/answer", {"answer": "Duplicate", "revision": revision}, 409)
		self.assertFalse(self.request(path)["answer_handled"])
		self.assertFalse(next(q for q in self.request()["other"] if q["id"] == n)["answer_handled"])
		self.assertIn(f"Answer for Q{n}: Proceed", self.cli("inbox"))
		posts, _ = self.master.read_inbox()
		self.assertEqual(len(posts), 2)
		self.assertEqual(posts[0]["from"], "master-hooks")
		self.assertEqual(posts[1]["answer_id"], self.ledger.unhandled_answers()[0]["answer_id"])
		self.assertIn(f"ANSWERED, NOT HANDLED: Q{n} Routing: Proceed", self.cli("claim", "next"))
		self.cli("ack", 3)
		self.assertIn("inbox empty", self.cli("inbox"))
		self.assertIn(f"Q{n} Routing: Proceed", self.cli("status-all"))
		self.assertIn(f"Q{n} Routing: Proceed", self.cli("q-list", "--master"))
		self.cli("q-handled", f"Q{n},Q{n}", "Applied the answer")
		self.cli("q-handled", n)
		self.assertNotIn("ANSWERED, NOT HANDLED", self.cli("q-list"))
		message = self.request(path)["messages"][-1]
		self.assertEqual((message["handled"], message["handled_by"]), (True, "next"))
		self.assertTrue(message["handled_at"])
		events = [e for e in self.ledger.ledger_events() if e["event"] == "handled"]
		self.assertEqual([(e["id"], e["note"]) for e in events], [(n, "Applied the answer")])

	def test_unclaimed_and_linked_task_events(self):
		"""Check that linked task changes leave answers pending until explicitly handled by the master."""
		self.cli("t-add", "--title", "Linked work", "Work")
		self.cli("t-add", "--title", "Other work", "Work")
		a = self.add("Provenance", "--task", "T1")
		b = self.add("Dependency")
		self.cli("t-block", 1, "--on", f"Q{b}")
		self.cli("q-answer", a, "First")
		self.request(f"/{b}/answer", {"answer": "Second"})
		self.assertIsNone(self.master.read_lock())
		self.assertIn(f"Answer for Q{a}: First", self.cli("inbox"))
		self.assertIn(f"Q{a} (T1) Provenance: First", self.cli("q-list"))
		self.assertIn("needs the claimed master", F.cli("q-handled", a)[1])
		self.cli("t-status", 1, "Updated before claim")
		self.assertEqual([e["id"] for e in self.ledger.unhandled_answers()], [b, a])
		self.cli("claim", "worker")
		self.cli("t-status", 2, "Unrelated")
		with patch.dict(F.ENV, SESSION_MASTER_DASHBOARD_WRITE="1"):
			self.cli("t-status", 1, "Dashboard task action")
		self.assertEqual([e["id"] for e in self.ledger.unhandled_answers()], [b, a])
		self.cli("t-status", 1, "Acted on both answers")
		self.assertEqual([e["id"] for e in self.ledger.unhandled_answers()], [b, a])
		self.cli("q-handled", f"{a},{b}")
		self.assertEqual(self.ledger.unhandled_answers(), [])
		self.assertTrue(self.request(f"/{a}")["answer_handled"])
		self.assertTrue(self.request(f"/{b}")["answer_handled"])
		linked = self.add("Linked after answer")
		self.request(f"/{linked}/answer", {"answer": "Use T2"})
		self.cli("t-link", 2, "--q", linked)
		self.assertFalse(self.request(f"/{linked}")["answer_handled"])
		self.cli("q-handled", linked)
		self.assertTrue(self.request(f"/{linked}")["answer_handled"])

	def test_claimed_cli_answer_and_inbox_deduplication(self):
		"""A claimed master recording an answer must receive one notice and explicitly handle the answer."""
		self.cli("claim", "worker")
		n = self.add("From chat")
		self.cli("q-answer", n, "Recorded by the master")
		self.assertFalse(self.request(f"/{n}")["answer_handled"])
		self.assertIn(f"ANSWERED, NOT HANDLED: Q{n}", self.cli("q-list"))
		answer, = self.ledger.unhandled_answers()
		receipt, post = self.master.read_inbox()[0]
		self.assertEqual(receipt["from"], "master-hooks")
		self.assertEqual((post["from"], post["answer_id"]), ("question-answer", answer["answer_id"]))
		self.assertIn(f"Answer for Q{n}: Recorded by the master", post["text"])
		self.assertNotEqual(F.cli("q-answer", n, "Duplicate")[0], 0)
		self.ledger._notice_answer(n, answer["text"], answer, None, False)
		self.assertEqual(self.master.read_inbox()[0], [receipt, post])
		self.cli("ack", post["inbox_id"])
		self.ledger._notice_answer(n, answer["text"], answer, None, False)
		self.assertEqual(self.master.read_inbox(), ([receipt, post], 2))
		self.assertIn("archived 2", self.cli("archive-state", "--only", "inbox", "--older-than", 0))
		self.ledger._notice_answer(n, answer["text"], answer, None, False)
		self.assertEqual(self.master.read_inbox()[0], [])
		self.assertFalse(self.request(f"/{n}")["answer_handled"])
		self.cli("q-handled", n)
		self.assertTrue(self.request(f"/{n}")["answer_handled"])
		self.cli("q-reopen", n, "Decide again")
		self.cli("q-answer", n, "New answer")
		new, = self.ledger.unhandled_answers()
		self.assertNotEqual(new["answer_id"], answer["answer_id"])
		self.assertEqual([p["answer_id"] for p in self.master.read_inbox()[0]], [new["answer_id"]])
		self.assertFalse(self.request(f"/{n}")["answer_handled"])
		closed = self.add("No decision needed")
		self.cli("q-done", closed, "Obsolete")
		self.assertIsNone(self.request(f"/{closed}")["answer_handled"])
		self.assertEqual([p["answer_id"] for p in self.master.read_inbox()[0]], [new["answer_id"]])

	def test_answer_to_author_conversation_prompt(self):
		"""An answer to a master prompt within an author conversation is tracked too."""
		self.cli("claim", "worker")
		n = self.request("", {"text": "Question for master", "project": "General"}, 201)["question_id"]
		self.cli("q-reply", n, "--ask", "Choose a value")
		self.request(f"/{n}/answer", {"answer": "One"})
		answer, = self.ledger.unhandled_answers()
		self.assertEqual(answer["id"], n)
		self.assertFalse(self.request(f"/{n}")["answer_handled"])
		self.assertIn(f"ANSWERED, NOT HANDLED: Q{n}", self.cli("q-list", "--project", "General"))
		self.assertEqual(self.master.read_inbox()[0][-1]["answer_id"], answer["answer_id"])
		self.cli("q-handled", n)
		self.assertTrue(self.request(f"/{n}")["answer_handled"])

	def test_warning_limit_and_old_ledgers(self):
		"""Check warning order, truncation and limits while legacy answers remain untracked."""
		rows = [{"kind": "q", "id": 99, "event": "add", "title": "Old"},
		        {"kind": "q", "id": 99, "event": "answer", "text": "Previously recorded"}]
		for n in range(1, 13):
			rows += [{"kind": "q", "id": n, "event": "add", "title": f"Title {n}"},
			         {"kind": "q", "id": n, "event": "answer", "text": "x" * 90 + "\ncontinued",
			          "answer_id": str(n), "answer_title": f"Title {n}", "answer_tasks": [34]}]
		lf.append(F.ENV["MASTER_LEDGER_FILE"], *rows)
		warnings = [l for l in self.cli("q-list").splitlines() if l.startswith("ANSWERED, NOT HANDLED")]
		self.assertEqual(warnings, [f"ANSWERED, NOT HANDLED: Q{n} (T34) Title {n}: " + "x" * 80
		                            for n in range(12, 2, -1)] + ["ANSWERED, NOT HANDLED: 2 more"])
		self.assertIsNone(self.request("/99")["answer_handled"])
		self.assertIn("archived 1 closed item", self.cli("archive-state", "--only", "ledger", "--older-than", 0))
		self.assertEqual(len(self.ledger.unhandled_answers()), 12)

	def test_reopen_or_ask_after_an_answer_is_not_reported(self):
		"""An answer followed by a q-reopen or a q-reply --ask is not outstanding; a new answer after it is, until handled."""
		self.cli("claim", "boss")
		n = self.add("Reopen me")
		warned = lambda: [l for l in self.cli("q-list").splitlines() if l.startswith("ANSWERED, NOT HANDLED")]
		self.request(f"/{n}/answer", {"answer": "First"})
		self.assertEqual(len(self.ledger.unhandled_answers()), 1)
		self.assertEqual(len(warned()), 1)
		self.assertIs(self.request(f"/{n}")["answer_handled"], False)
		self.cli("q-reopen", n, "Please decide again")
		self.assertEqual(self.ledger.unhandled_answers(), [])
		self.assertIs(self.request(f"/{n}")["answer_handled"], None)
		self.assertEqual(warned(), [])
		self.request(f"/{n}/answer", {"answer": "Second"})
		self.assertEqual([e["text"] for e in self.ledger.unhandled_answers()], ["Second"])
		self.assertEqual(len(warned()), 1)
		self.assertIs(self.request(f"/{n}")["answer_handled"], False)
		self.cli("q-handled", n)
		self.assertIs(self.request(f"/{n}")["answer_handled"], True)
		self.assertEqual(self.ledger.unhandled_answers(), [])
		self.assertEqual(warned(), [])
		answer = lambda i, ref: {"kind": "q", "id": i, "event": "answer", "text": "A" + ref, "answer_id": ref, "answer_title": "T"}
		ask = {"kind": "q", "id": 7, "event": "reply", "text": "decide again", "ask": True}
		plain = {"kind": "q", "id": 7, "event": "reply", "text": "just a note"}
		base = [{"kind": "q", "id": 7, "event": "add", "title": "T"}, answer(7, "a1")]
		other = [{"kind": "q", "id": 8, "event": "add", "title": "U"}, answer(8, "b1")]
		texts = lambda rows: sorted(e["text"] for e in self.ledger.unhandled_answers(rows))
		self.assertEqual(texts(base + other), ["Aa1", "Ab1"])
		self.assertEqual(texts(base + [plain] + other), ["Aa1", "Ab1"])
		self.assertEqual(texts(base + [ask] + other), ["Ab1"])
		self.assertEqual(texts(base + [ask, answer(7, "a2")]), ["Aa2"])

	def test_reminder_age_fence_and_unread_post(self):
		"""Check reminder age, master ownership, repeat limits and recovery from a missed inbox post."""
		self.cli("claim", "first")
		n = self.add("Reminder")
		self.request(f"/{n}/answer", {"answer": "Choose A"})
		ev, = self.ledger.unhandled_answers()
		answered = self.ledger._epoch(ev["answered_at"])
		fence = self.master.read_lock()["fence_token"]
		age = tp._loop_settings({"task_loop": {"unhandled_answer_seconds": 900}})["unhandled_answer_seconds"]
		def tick(at, expected):
			"""Run the reminder check at an offset from the answer time and assert the inbox count."""
			tp._nudge_answers(self.master, fence, answered + at, age)
			self.assertEqual(sum(p["from"] != "master-hooks" for p in self.master.read_inbox()[0]), expected)
		tick(900, 1)
		self.cli("ack", 2)
		tick(899, 1)
		self.cli("claim", "next")
		tick(900, 1)
		fence = self.master.read_lock()["fence_token"]
		tick(900, 2)
		self.assertTrue(self.master.read_inbox()[0][-1]["text"].startswith(f"ANSWERED, NOT HANDLED: Q{n}"))
		self.cli("ack", 4)
		self.assertIn("archived 3", self.cli("archive-state", "--only", "inbox", "--older-than", 0))
		tick(900 + 21599, 1)
		tick(900 + 21600, 2)
		self.cli("q-handled", n)
		tick(900 + 43200, 2)
		missing = self.add("Missing post")
		with patch.object(self.master, "post", side_effect=OSError("unavailable")):
			self.ledger.q_answer(missing, "Persisted", dashboard=True)
		answered = self.ledger._epoch(self.ledger.unhandled_answers()[0]["answered_at"])
		tick(900, 3)
		self.assertIn(f"Q{missing} Missing post: Persisted", self.master.read_inbox()[0][-1]["text"])

	def test_words_typed_in_chat_answer_a_question(self):
		"""q-said records only words the author typed, whole and after the last change; a letter chooses the option."""
		folder = Path(F.ENV["HOME"], "transcripts", "p")
		folder.mkdir(parents=True, exist_ok=True)
		def said(n, text, words, at="2099-01-01T00:00:00Z"):
			F.write_jsonl(str(folder / "s.jsonl"), [{"type": "user", "cwd": str(F.KIT), "timestamp": at, "message": {"content": text}}])
			env = F.ENV.copy()
			del env["MASTER_LEDGER_FILE"]  # use the installed command's default ledger lookup
			_, out, err = tkit.run_script(F.MASTER, "q-said", n, words, cwd=F.PROJ, env=env)
			return out + err
		pictures = []
		for name in ("one.gif", "two.gif"):
			Path(F.PROJ, name).write_bytes(b"GIF89a\1\0\1\0" + name.encode())
			pictures += ["--picture", name]
		with patch.dict(F.ENV, CLAUDE_TRANSCRIPTS_DIR=str(folder.parent)):
			self.cli("claim", "chatmaster")
			with patch.object(time, "time", return_value=1.7e9):	# asked in 2023
				n = int(re.search(r"added Q(\d+)", self.cli("q-add", "--title", "Chat", "Which one?\n(a) Keep it\n(b) Lose it"))[1])
				review = self.add("Review", "--approval", *pictures)
			for text, words in ((f"Q{n}aQ{n + 50}b", f"aQ{n + 50}b"), (f"Q{n} --help", "-help"), (f"Q{n}:: a", ": a"), (f"Q{n}: -b", "-b"), (f"Q{n}: A  B.jpg", "A B.jpg"),
			                    (f"Q{n}: Yes\nQ{review} must be resolved first or my answer is no.", "Yes")):
				self.assertIn("with its number alone", said(n, text, words))
			self.cli("q-edit", n, "--title", "Chat revised")
			self.assertIn("since the question last changed", said(n, f"Q{n}b", "b", "2024-01-01T00:00:00Z"))
			self.cli("q-edit", n, "--text", "Which one?\n(a) Keep it\n(b) Drop it")
			self.cli("q-edit", review, *pictures[2:], *pictures[:2])
			for number, words in ((n, "b"), (review, "A")):
				self.assertIn("since the question last changed", said(number, f"Q{number}{words}", words, "2024-01-01T00:00:00Z"))
			self.assertIn(f"Q{n} answered", said(n, f"Q{n}b\nQ{review}: A", f"Q{n}b"))
		turn = self.request(f"/{n}")["messages"][-1]
		self.assertEqual(turn["text"], "Drop it")
		self.assertIn(f"source=chat", self.cli("q-show", n))

	def test_page_has_no_second_label_for_an_unhandled_answer(self):
		"""Check that the page shows no badge beside the state of a question."""
		page = (ROOT / "session-master-kit/assets/v2/index.html").read_text(encoding="utf-8")
		self.assertNotIn("not handled yet", page)


if __name__ == "__main__":
	unittest.main()

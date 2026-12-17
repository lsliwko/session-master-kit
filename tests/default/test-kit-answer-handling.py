"""Offline checks for answer delivery, handling receipts and reminders."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import dashfix as F
from dash_request import Client

spec = importlib.util.spec_from_file_location("task_progress", ROOT / "examples/plugins/task_progress.py")
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)


class AnswerHandling(unittest.TestCase):
	"""Check answer delivery, handling receipts and reminders across master sessions."""

	@classmethod
	def setUpClass(cls):
		"""Load the dashboard client and ledger from a temporary kit copy."""
		shutil.copytree(ROOT / "session-master-kit", F.KIT, ignore=shutil.ignore_patterns(".state", "__pycache__", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.master = cls.client.api.D.M
		cls.ledger = cls.master._submod("ledger")

	def setUp(self):
		"""Reset the ledger, inbox, cursor and ownership files before each test."""
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		for path in (self.master.INBOX, self.master.CURSOR, self.master.LOCK, self.master.FENCE_FILE):
			Path(path).unlink(missing_ok=True)

	def cli(self, *args):
		"""Run a fixture CLI command and return its output after checking success."""
		return F.cli(*args, check=True)[1]

	def request(self, path="", body=None, expected=200):
		"""Send a question API request, assert the expected status and return its data."""
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		code, _, data = self.client.request("GET" if body is None else "POST", "/api/v2/questions" + path,
		                                    headers, b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, expected, data)
		return json.loads(data).get("data")

	def add(self, title, *flags):
		"""Add a question through the CLI and return its numeric ID."""
		return int(re.search(r"added Q(\d+)", self.cli("q-add", "--title", title, *flags, "Choose an option"))[1])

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
		self.assertEqual(len(posts), 1)
		self.assertIn(f"ANSWERED, NOT HANDLED: Q{n} Routing: Proceed", self.cli("claim", "next"))
		self.cli("ack", 1)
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
		"""Check that only qualifying master actions handle answers and that direct master answers skip the inbox."""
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
		self.assertEqual(self.ledger.unhandled_answers(), [])
		self.assertTrue(self.request(f"/{a}")["answer_handled"])
		self.assertTrue(self.request(f"/{b}")["answer_handled"])
		linked = self.add("Linked after answer")
		self.request(f"/{linked}/answer", {"answer": "Use T2"})
		self.cli("t-link", 2, "--q", linked)
		self.assertTrue(self.request(f"/{linked}")["answer_handled"])
		n = self.add("From chat")
		posts_before = self.master.read_inbox()
		self.cli("q-answer", n, "Recorded by the master")
		self.assertTrue(self.request(f"/{n}")["answer_handled"])
		self.assertEqual(self.master.read_inbox(), posts_before)

	def test_warning_limit_and_old_ledgers(self):
		"""Check warning order, truncation and limits while legacy answers remain untracked."""
		rows = [{"kind": "q", "id": 99, "event": "add", "title": "Old"},
		        {"kind": "q", "id": 99, "event": "answer", "text": "Previously recorded"}]
		for n in range(1, 13):
			rows += [{"kind": "q", "id": n, "event": "add", "title": f"Title {n}"},
			         {"kind": "q", "id": n, "event": "answer", "text": "x" * 90 + "\ncontinued",
			          "answer_id": str(n), "answer_title": f"Title {n}", "answer_tasks": [34]}]
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], rows)
		warnings = [l for l in self.cli("q-list").splitlines() if l.startswith("ANSWERED, NOT HANDLED")]
		self.assertEqual(warnings, [f"ANSWERED, NOT HANDLED: Q{n} (T34) Title {n}: " + "x" * 80
		                            for n in range(12, 2, -1)] + ["ANSWERED, NOT HANDLED: 2 more"])
		self.assertIsNone(self.request("/99")["answer_handled"])
		self.assertIn("archived 1 closed item", self.cli("archive-state", "--only", "ledger", "--older-than", 0))
		self.assertEqual(len(self.ledger.unhandled_answers()), 12)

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
			self.assertEqual(len(self.master.read_inbox()[0]), expected)
		tick(900, 1)
		self.cli("ack", 1)
		tick(899, 1)
		self.cli("claim", "next")
		tick(900, 1)
		fence = self.master.read_lock()["fence_token"]
		tick(900, 2)
		self.assertTrue(self.master.read_inbox()[0][-1]["text"].startswith(f"ANSWERED, NOT HANDLED: Q{n}"))
		self.cli("ack", 2)
		self.assertIn("archived 1", self.cli("archive-state", "--only", "inbox", "--older-than", 0))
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

	def test_badge_uses_tabler_theme_class(self):
		"""Check that explicitly unhandled answers display the themed warning badge."""
		page = (ROOT / "session-master-kit/assets/v2/index.html").read_text(encoding="utf-8")
		self.assertRegex(page, r'x-show="q.answer_handled === false" class="badge bg-yellow-lt" title="[^"]+">not handled yet')


if __name__ == "__main__":
	unittest.main()

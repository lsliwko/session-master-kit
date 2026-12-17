"""Offline checks for picture approvals, decision exports and question bookmarks."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client


GIF = base64.b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAA=")


class QuestionDecisions(unittest.TestCase):
	"""Exercise real CLI and REST entry points in a private fixture without a server."""

	@classmethod
	def setUpClass(cls):
		"""Copy only the kit and seed the two task and question views with an empty ledger."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT,
		                ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		for name in ("A variant.gif", "B variant.gif", "C variant.gif"):
			(Path(F.PROJ) / name).write_bytes(GIF)

	def request(self, path="", body=None, status=200, method=None):
		"""Call the Questions API and check the status before decoding the response."""
		code, _, raw = self.client.request(method or ("GET" if body is None else "POST"), "/api/v2/questions" + path,
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
			b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw)
		return json.loads(raw)["data" if code < 400 else "error"]

	def add(self, title, prompt, *flags):
		"""Create a master question and return its assigned number."""
		_, out = F.cli("q-add", "--title", title, *flags, prompt, check=True)
		return int(re.search(r"added Q(\d+)", out)[1])

	def test_approval(self):
		"""The explicit attachment order defines the letters even when the prompt mentions them in reverse."""
		n = self.add("Choose layout", 'Compare "C variant.gif" to "A variant.gif".', "--approval", "--topic", "Layout",
		             "--picture", "A variant.gif", "--picture", "B variant.gif", "--picture", "C variant.gif")
		path = f"/{n}"
		q = self.request(path)
		self.assertTrue(q["approval"])
		self.assertEqual([(p["option"], p["name"]) for p in q["pictures"]],
		                 [(letter, f"{letter} variant.gif") for letter in "ABC"])
		self.assertEqual(q["options"], [])
		self.assertEqual(next(q for q in self.request()["open"] if q["id"] == n)["topic"], "Layout")
		review = path + "/review"
		self.request(path + "/answer", {"answer": "B"}, 409)
		self.request(review, {"action": "approve", "option": "B"}, 400)
		self.request(review, {"action": "approve", "option": "D", "revision": q["revision"]}, 422)
		self.request(review, {"action": "approve", "option": "B", "revision": q["revision"], "note": "Readable"})
		result = self.request(path)
		self.assertFalse(result["open"])
		self.assertFalse(result["answer_handled"])
		self.assertEqual(result["messages"][-1]["decision"],
		                 {"action": "approve", "option": "B", "picture": "B variant.gif", "note": "Readable"})
		self.assertIn("Approved B (B variant.gif)", F.cli("q-show", n, check=True)[1])
		self.assertIn(f"Picture review for Q{n}: approve", F.cli("inbox", check=True)[1])
		self.request(review, {"action": "redo", "note": "Late", "revision": q["revision"]}, 409)

	def test_bookmark_archive(self):
		"""A master question stays available through archiving, unbookmarking and bookmarking again."""
		n = self.add("Archived bookmark", "Initial prompt")
		path = f"/{n}"
		open_question = self.request(path)
		self.request(path + "/bookmark", {"bookmarked": True}, method="PATCH")
		row = next(q for q in self.request()["open"] if q["id"] == n)
		self.assertTrue(row["bookmarked"])
		self.assertEqual(row["exchange_count"], 1)
		self.request(path + "/answer", {"answer": "Proceed", "revision": open_question["revision"]})
		F.cli("q-reopen", n, "Second prompt", check=True)
		self.assertEqual(self.request(path)["exchange_count"], 2)
		F.cli("q-answer", n, "--date", "2020-01-02", "Approved", check=True)
		F.cli("claim", "reviewer", check=True)
		F.cli("q-handled", n, check=True)
		before = self.request(path)
		self.assertIn("archived 1 closed item", F.cli("archive-state", "--only", "ledger", "--older-than", 1, check=True)[1])
		archived = self.request(path)
		self.assertEqual(archived["revision"], before["revision"])
		self.assertEqual(archived["exchange_count"], 2)
		self.assertTrue(archived["can_bookmark"])
		self.assertTrue(next(q for q in self.request()["other"] if q["id"] == n)["bookmarked"])
		self.request(path + "/bookmark", {"bookmarked": False}, method="PATCH")
		self.assertFalse(self.request(path)["bookmarked"])
		self.assertNotIn(n, [q["id"] for q in self.request()["other"]])
		self.request(path + "/bookmark", {"bookmarked": True}, method="PATCH")
		self.assertIn(n, [q["id"] for q in self.request()["other"]])
		self.assertEqual(self.request(path)["revision"], before["revision"])

	def test_bookmark_chat(self):
		"""Bookmarking preserves the revision, the master inbox and the number of exchanges."""
		n = self.request("", {"text": "First question", "project": "First"}, 201)["question_id"]
		path = f"/{n}"
		master = self.client.api.D.M
		inbox_before = master.read_inbox()
		before = self.request(path)
		for body in ({}, {"bookmarked": 1}, {"bookmarked": "true"}, {"bookmarked": True, "revision": 1}):
			self.request(path + "/bookmark", body, 400, "PATCH")
		self.request("/999999999/bookmark", {"bookmarked": True}, 404, "PATCH")
		self.assertEqual(self.request(path + "/bookmark", {"bookmarked": True}, method="PATCH"),
		                 {"question_id": n, "bookmarked": True})
		self.assertEqual(master.read_inbox(), inbox_before)
		self.assertEqual(self.request(path), dict(before, bookmarked=True))
		F.cli("q-reply", n, "First reply", check=True)
		answered = next(q for q in self.request()["other"] if q["id"] == n)
		self.assertEqual((answered["turn"], answered["bookmarked"], answered["exchange_count"]), ("answered", True, 1))
		self.request(path + "/followup", {"text": "Second question", "revision": answered["revision"]})
		self.assertEqual(self.request(path)["exchange_count"], 2)
		F.cli("q-reply", n, "Second reply", check=True)
		q = self.request(path)
		self.request(path + "/close", {"revision": q["revision"]})
		q = self.request(path)
		self.assertEqual(q["exchange_count"], 2)
		self.request(path + "/bookmark", {"bookmarked": False}, method="PATCH")
		self.assertEqual(self.request(path), dict(q, bookmarked=False))

	def test_bookmark_view_preference(self):
		"""The saved Questions filter accepts a boolean and round-trips after a separate read."""
		path = "/api/v2/view-settings"
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		for value, expected in ((True, 200), ("true", 400), (False, 200)):
			layout = {"opts": {"questions": {"onlyBookmarks": value}}}
			code, _, raw = self.client.request("PATCH", path, headers, json.dumps({"layout": layout}).encode())
			self.assertEqual(code, expected, raw)
			if expected == 200:
				code, _, raw = self.client.request("GET", path)
				self.assertEqual(code, 200, raw)
				self.assertEqual(json.loads(raw)["data"]["layout"], layout)

	def test_redo(self):
		"""Missing choices stay labelled, and redo requires a note and releases the linked task."""
		picture = Path(F.PROJ) / "temporary.gif"
		picture.write_bytes(GIF)
		F.cli("t-add", "--title", "Review task", "Wait for the decision", check=True)
		n = self.add("Review variant", "Review this picture", "--approval", "--picture", picture.name)
		F.cli("t-block", 1, "--on", f"Q{n}", check=True)
		picture.unlink()
		path = f"/{n}"
		q = self.request(path)
		self.assertEqual(q["blocking_tasks"], [1])
		self.assertEqual([(p["option"], p["available"]) for p in q["pictures"]], [("A", False)])
		self.request(path + "/review", {"action": "approve", "option": "A", "revision": q["revision"]}, 422)
		self.request(path + "/review", {"action": "redo", "note": " ", "revision": q["revision"]}, 422)
		F.cli("q-review", n, "redo", "--note", "Use a wider margin", check=True)
		self.assertEqual(self.request(path)["messages"][-1]["decision"], {"action": "redo", "note": "Use a wider margin"})
		self.assertNotIn("BLOCKED", F.cli("t-show", 1, check=True)[1])
		self.assertNotEqual(F.cli("q-add", "--title", "No choices", "--approval", "Review?")[0], 0)

	def test_topic_export(self):
		"""Exports combine both conversation directions and archived decisions within one project."""
		topic = "Plan [spring]"
		n = self.add("Earlier question", "Archived prompt", "--topic", topic, "--project", "First")
		F.cli("q-answer", n, "--date", "2020-01-02", "Archived answer", check=True)
		F.cli("archive-state", "--only", "ledger", "--older-than", 1, check=True)
		other = self.add("Outside group", "Other project prompt", "--topic", topic, "--project", "Second")
		F.cli("q-answer", other, "Other project answer", check=True)
		author = self.request("", {"text": "Author prompt", "project": "First", "topic": topic}, 201)["question_id"]
		F.cli("q-reply", author, "Current answer\nSecond line", check=True)
		path = f"/{author}"
		q = self.request(path)
		self.request(path + "/followup", {"text": "Pending prompt", "revision": q["revision"]})
		result = self.request(path + "/export", {"revision": q["revision"] + 1})
		self.assertEqual(result["decisions"], 2)
		file = Path(F.PROJ) / result["path"]
		saved = file.read_text(encoding="utf-8")
		self.assertEqual(result["path"], f"decisions-Q{n}.md")
		self.assertIn(r"# Decisions for Plan \[spring\]", saved)
		self.assertIn("> Archived answer", saved)
		self.assertIn("> Current answer\n> Second line", saved)
		self.assertNotIn("Other project", saved)
		self.assertNotIn("Pending prompt", saved)
		self.assertIn(f"decisions-Q{n}-2.md", F.cli("q-export", n, check=True)[1])
		self.assertEqual(file.read_text(encoding="utf-8"), saved)

	def test_topic_edits(self):
		"""A topic edit preserves the conversation and rejects malformed or stale requests."""
		n = self.request("", {"text": "Question for the master", "project": "First"}, 201)["question_id"]
		path = f"/{n}"
		before = self.request(path)
		self.request(path + "/topic", {"topic": "two\nlines", "revision": before["revision"]}, 422)
		self.request(path + "/topic", {"topic": "Delivery", "revision": before["revision"]})
		self.request(path + "/topic", {"topic": "Stale", "revision": before["revision"]}, 409)
		q = self.request(path)
		self.assertEqual(q["topic"], "Delivery")
		self.assertEqual(q["messages"], before["messages"])
		self.assertEqual(q["turn"], before["turn"])
		F.cli("q-topic", n, "", check=True)
		self.assertEqual(self.request(path)["topic"], "")


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

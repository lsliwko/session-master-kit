"""Question titles can be renamed in any turn through the guarded dashboard route."""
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


class QuestionTitle(unittest.TestCase):
	"""Real ledger files and the in-memory dashboard handler."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture project once and run every test in its isolated environment."""
		F.build()
		isolated_env = patch.dict(os.environ, F.ENV)
		isolated_env.start()
		cls.addClassCleanup(isolated_env.stop)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")
		cls.server_id = json.loads(cls.client.request("GET", "/api/v2/meta")[2])["data"]["server_id"]

	def send(self, method, n, action, body=None, status=200, origin="http://127.0.0.1:8000"):
		"""Return the data (or error) of one JSON request."""
		code, _, raw = self.client.request(method, f"/api/v2/questions{'/' + str(n) if n else ''}{action}",
			{"Content-Type": "application/json", "Origin": origin}, b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw[:400])
		return json.loads(raw)["data" if code < 400 else "error"]

	def rename(self, n, title, status=200, **change):
		"""PATCH the title of Q N for its current revision."""
		body = dict({"title": title, "revision": self.send("GET", n, "")["revision"], "server_id": self.server_id}, **change)
		return self.send("PATCH", n, "/title", body, status)

	def test_open_and_closed_questions(self):
		"""Every turn renames in place; number, messages, turn and inbox stay, the ledger keeps the old title."""
		open_n = self.ledger.q_add("Which view?", title="Open title")
		closed_n = self.ledger.q_add("Which size?", title="Closed title")
		F.cli("q-answer", closed_n, "big", check=True)
		author_n = self.send("POST", 0, "", {"text": "Author question", "project": "First"}, 201)["question_id"]
		F.cli("q-reply", author_n, "Noted", check=True)
		self.send("POST", author_n, "/close", {"revision": 2})
		for n, new in ((open_n, "New open"), (closed_n, "Zebrafish"), (author_n, "New author")):
			before, inbox = self.send("GET", n, ""), self.ledger.M.read_inbox()
			self.assertTrue(before["can_edit_title"])
			self.rename(n, "  " + new + "  ")
			after = self.send("GET", n, "")
			self.assertEqual(after["title"], new)
			self.assertEqual(after["revision"], before["revision"] + 1)
			for field in ("id", "turn", "open", "messages", "starter", "project", "topic", "read", "bookmarked"):
				self.assertEqual(after[field], before[field], field)
			self.assertEqual(self.ledger.M.read_inbox(), inbox)
			self.assertIn(new, F.cli("q-show", n, check=True)[1])
		self.assertIn("title=Closed title", F.cli("q-history", closed_n, check=True)[1])
		hits = self.send("GET", 0, "/search?q=Zebrafish")
		self.assertEqual([item["id"] for item in hits["items"]], [closed_n])
		self.assertIn("New open", F.cli("q-list", check=True)[1])

	def test_rejections(self):
		"""Bad titles, stale revisions, a foreign origin and a stale server ID change nothing."""
		n = self.ledger.q_add("Which colour?", title="Colour")
		revision = self.send("GET", n, "")["revision"]
		good = {"title": "Hue", "revision": revision, "server_id": self.server_id}
		for title in ("", "   ", "a\nb", "x" * 121, "tab\there", 5, None):
			self.send("PATCH", n, "/title", dict(good, title=title), 400)
		for bad, status in (({"revision": revision + 1}, 409), ({"revision": "1"}, 400), ({"server_id": "other"}, 409), ({"extra": 1}, 400)):
			self.send("PATCH", n, "/title", dict(good, **bad), status)
		self.send("PATCH", n, "/title", good, 403, origin="http://evil.example")
		self.send("PATCH", 9999, "/title", good, 404)
		self.assertEqual(self.send("GET", n, "")["title"], "Colour")
		self.assertEqual(self.rename(n, "x" * 120)["question_id"], n)
		self.rename(n, "Hue", status=409, revision=revision)
		self.assertEqual(self.send("GET", n, "")["title"], "x" * 120)


if __name__ == "__main__":
	unittest.main()

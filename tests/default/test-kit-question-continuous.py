"""Continuous questions stay open until the user clears the flag in the dashboard; every closing write is refused meanwhile."""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client
sys.path.pop(0)

REFUSED = "is continuous: only the user can untick it in the dashboard"


class QuestionContinuous(unittest.TestCase):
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
		cls.server_id = json.loads(cls.client.request("GET", "/api/v2/meta")[2])["data"]["server_id"]

	def send(self, method, n, action, body=None, status=200, origin="http://127.0.0.1:8000"):
		"""Return the data (or error) of one JSON request; STATUS None accepts any status."""
		code, _, raw = self.client.request(method, f"/api/v2/questions{'/' + str(n) if n else ''}{action}",
			{"Content-Type": "application/json", "Origin": origin}, b"" if body is None else json.dumps(body).encode())
		if status is not None:
			self.assertEqual(code, status, raw[:400])
		return json.loads(raw)["data" if code < 400 else "error"]

	def get(self, n):
		"""The dashboard view of Q N."""
		return self.send("GET", n, "")

	def flag(self, n, continuous, status=200, **change):
		"""PATCH the Continuous flag of Q N for its current revision."""
		body = dict({"continuous": continuous, "revision": self.get(n)["revision"], "server_id": self.server_id}, **change)
		return self.send("PATCH", n, "/continuous", body, status)

	def row(self, n):
		"""The row of Q N in the questions panel: (group, row) with group "open" or "other"."""
		data = json.loads(self.client.request("GET", "/api/v2/questions")[2])["data"]
		for group in ("open", "other"):
			for row in data.get(group) or []:
				if isinstance(row, dict) and row.get("id") == n:
					return group, row
		return None, None

	def author_thread(self, text):
		"""An author question with one master status reply (turn answered)."""
		n = self.send("POST", 0, "", {"text": text, "project": "First"}, 201)["question_id"]
		F.cli("q-reply", n, "Working on it", check=True)
		return n

	def assertRefused(self, n, *args):
		"""The CLI command ARGS fails with the one continuous line and the question stays open."""
		rc, out = F.cli(*args)
		self.assertNotEqual(rc, 0, out)
		self.assertIn(f"Q{n} {REFUSED}", out)
		self.assertNotEqual(self.get(n)["turn"], "closed")

	def test_every_closing_path_refused(self):
		"""q-done, the dashboard Close button, supersession and archiving leave a continuous question open; q-handled only receipts."""
		master_n = self.ledger.q_add("Progress of the build?", title="Build progress")
		author_n = self.author_thread("Keep me posted on the release")
		for n in (master_n, author_n):
			self.flag(n, True)
			self.assertTrue(self.get(n)["continuous"])
			self.assertRefused(n, "q-done", n, "finished")
			revision = self.get(n)["revision"]
			error = self.send("POST", n, "/close", {"revision": revision}, None)
			self.assertIn(REFUSED, json.dumps(error))
			self.assertEqual(self.get(n)["revision"], revision)
		rc, out = F.cli("q-add", "--supersedes", master_n, "--title", "Replacement", "Newer question?")
		self.assertNotEqual(rc, 0, out)
		self.assertIn(f"Q{master_n} {REFUSED}", out)
		self.assertNotIn("Replacement", F.cli("q-list", "--all", check=True)[1])
		self.send("POST", master_n, "/answer", {"answer": "Half done", "revision": self.get(master_n)["revision"]})
		F.cli("q-handled", master_n, check=True)
		F.cli("archive-state", "--only", "ledger", "--older-than", "0", check=True)
		for n in (master_n, author_n):
			view = self.get(n)
			self.assertEqual((view["turn"], view["continuous"]), ("answered", True))
			self.assertIn("Continuous: yes", F.cli("q-show", n, check=True)[1])
		self.assertEqual(self.get(master_n)["answer_handled"], True)
		listing = F.cli("q-list", check=True)[1]
		self.assertIn(f"Q{master_n} [continuous, answered", listing)
		self.assertIn(f"Q{author_n} [continuous, Answered]", listing)
		self.assertIn(f"Q{author_n} [Answered, continuous]", F.cli("q-list", "--all", check=True)[1])
		self.assertIn("reopened", F.cli("q-reopen", master_n, "Next step: deploy?", check=True)[1])
		self.assertEqual(self.get(master_n)["turn"], "author")

	def test_status_reply_and_handled_stay_open(self):
		"""An answer, a status reply without choices and q-handled keep the thread in the open list without asking anyone."""
		n = self.send("POST", 0, "", {"text": "Running notes", "project": "First", "continuous": True}, 201)["question_id"]
		self.assertTrue(self.get(n)["continuous"])
		F.cli("q-reply", n, "--ask", "Which first?\n(a) docs\n(b) tests", check=True)
		self.send("POST", n, "/answer", {"answer": "a", "revision": self.get(n)["revision"]})
		F.cli("q-reply", n, "Docs are done.", check=True)
		F.cli("q-handled", n, check=True)
		view = self.get(n)
		self.assertEqual((view["turn"], view["continuous"], view["answer_handled"]), ("answered", True, True))
		group, row = self.row(n)
		self.assertEqual((group, row["turn"], row["continuous"]), ("other", "answered", True))
		self.assertNotIn(f"Q{n}", F.cli("q-list", "--master", check=True)[1])
		self.assertNotIn(f"Q{n} ", "\n".join(self.ledger.pending_questions()))

	def test_tick_reopens_and_untick_allows_closing(self):
		"""Ticking a closed question shows it as answered again; after unticking anyone can close it again."""
		closed_n = self.ledger.q_add("Old decision?", title="Old decision")
		F.cli("q-done", closed_n, "not needed", check=True)
		author_n = self.author_thread("Closed thread")
		self.send("POST", author_n, "/close", {"revision": self.get(author_n)["revision"]})
		for n in (closed_n, author_n):
			self.assertEqual(self.get(n)["turn"], "closed")
			before = self.get(n)
			self.flag(n, True)
			after = self.get(n)
			self.assertEqual((after["turn"], after["revision"], after["messages"]), ("answered", before["revision"] + 1, before["messages"]))
			self.assertEqual(self.row(n)[1]["turn"], "answered")
		self.flag(author_n, False)
		self.assertEqual((self.get(author_n)["continuous"], self.get(author_n)["turn"]), (False, "closed"))
		live_n = self.author_thread("Thread kept open")
		self.flag(live_n, True)
		self.send("POST", live_n, "/close", {"revision": self.get(live_n)["revision"]}, None)
		self.flag(live_n, False)
		self.assertEqual(self.get(live_n)["turn"], "answered")
		self.send("POST", live_n, "/close", {"revision": self.get(live_n)["revision"]})
		self.assertEqual(self.get(live_n)["turn"], "closed")
		open_n = self.ledger.q_add("Proceed?", title="Proceed")
		self.flag(open_n, True)
		self.assertRefused(open_n, "q-done", open_n)
		self.flag(open_n, False)
		F.cli("q-done", open_n, "dropped", check=True)
		self.assertEqual(self.get(open_n)["turn"], "closed")

	def test_rejections_and_two_dashboards(self):
		"""Only the dashboard writes the flag, for the current revision: a second dashboard with the same revision is refused."""
		n = self.ledger.q_add("Which colour?", title="Colour")
		revision = self.get(n)["revision"]
		good = {"continuous": True, "revision": revision, "server_id": self.server_id}
		for bad, status in (({"continuous": "yes"}, 400), ({"revision": "1"}, 400), ({"extra": 1}, 400), ({"server_id": "other"}, 409),
		                    ({"revision": revision + 1}, 409)):
			self.send("PATCH", n, "/continuous", dict(good, **bad), status)
		self.send("PATCH", n, "/continuous", good, 403, origin="http://evil.example")
		self.send("PATCH", 9999, "/continuous", good, 404)
		self.assertFalse(self.get(n)["continuous"])
		self.assertEqual(self.send("PATCH", n, "/continuous", good)["continuous"], True)
		error = self.send("PATCH", n, "/continuous", dict(good, continuous=False), 409)
		self.assertIn("changed", error["message"])
		self.assertTrue(self.get(n)["continuous"])
		with self.assertRaises(Exception) as caught:
			self.ledger.api.set_question_continuous(n, False, self.get(n)["revision"])
		self.assertIn("Only the user can change Continuous", str(caught.exception))
		self.assertTrue(self.get(n)["continuous"])

	def test_snapshot_and_restore(self):
		"""The flag is a ledger record: it survives a snapshot, a reload from sealed history and a copy of the ledger files."""
		n = self.ledger.q_add("Long running?", title="Long running")
		self.flag(n, True)
		other = self.ledger.q_add("Short?", title="Short")
		self.flag(other, True)
		self.flag(other, False)
		self.ledger.api.create_snapshot()
		self.assertIn(n, self.ledger.continuous_questions(self.ledger.ledger_events(False)))
		self.assertNotIn(other, self.ledger.continuous_questions(self.ledger.ledger_events(False)))
		self.assertTrue(self.get(n)["continuous"])
		path = self.ledger.ledger_path()
		copy = tempfile.mkdtemp(prefix="kit-continuous-")
		self.addCleanup(shutil.rmtree, copy, True)
		folder = os.path.dirname(path)
		for name in os.listdir(folder):
			source = os.path.join(folder, name)
			(shutil.copytree if os.path.isdir(source) else shutil.copy2)(source, os.path.join(copy, name))
		from smk.ledger import records, revisions
		restored = records.active(revisions.load(os.path.join(copy, os.path.basename(path))))
		self.assertEqual(self.ledger.continuous_questions(restored) & {n, other}, {n})
		thread = self.ledger.question_threads(restored)[n]
		self.assertTrue(thread["continuous"])

	def test_past_turns_and_archive_preview(self):
		"""A continuous question keeps its flag and every turn when a snapshot moves its old turns into `.past`; a fresh writer still
		refuses to close it, and the archive preview (without the master lock) and the locked archive run leave it open."""
		n = self.send("POST", 0, "", {"text": "Status thread for the nightly run?", "project": "First", "continuous": True}, 201)["question_id"]
		for i in range(4):
			F.cli("q-reply", n, "--ask", f"Nightly update {i}", check=True)
			self.send("POST", n, "/answer", {"answer": f"Any news {i}?", "revision": self.get(n)["revision"]})
		self.ledger.api.create_snapshot()
		folder = os.path.dirname(self.ledger.ledger_path())
		self.assertTrue([name for _, _, files in os.walk(folder) for name in files if name.endswith(".past")], "no .past file written")
		shown = F.cli("q-show", n, "--full", check=True)[1]
		self.assertIn("Continuous: yes", shown)
		for text in ("Status thread for the nightly run?", "Any news 0?", "Nightly update 0", "Nightly update 3"):
			self.assertIn(text, shown)
		self.assertRefused(n, "q-done", n, "finished")
		F.cli("archive-state", "--only", "ledger", "--older-than", "0", "--dry-run", check=True)
		F.cli("archive-state", "--only", "ledger", "--older-than", "0", check=True)
		view = self.get(n)
		self.assertEqual((view["turn"], view["continuous"]), ("master", True))
		self.assertIn("Nightly update 3", F.cli("q-show", n, check=True)[1])

	def test_rename_and_flag_share_the_revision(self):
		"""Renaming a continuous question keeps the flag and the open thread; a rename and a flag change each advance the shared
		revision, so a request built on the older one is refused and changes nothing."""
		n = self.author_thread("Weekly release notes")
		self.flag(n, True)
		stale = self.get(n)["revision"]
		body = {"title": "Release notes, weekly", "revision": stale, "server_id": self.server_id}
		self.send("PATCH", n, "/title", body)
		view = self.get(n)
		self.assertEqual((view["title"], view["continuous"], view["turn"]), ("Release notes, weekly", True, "answered"))
		self.assertTrue(view["can_edit_title"])
		self.assertEqual(self.flag(n, False, revision=stale, status=409)["code"], "conflict")
		self.assertTrue(self.get(n)["continuous"])
		renamed = self.get(n)["revision"]
		self.flag(n, False)
		self.send("PATCH", n, "/title", dict(body, title="Stale title", revision=renamed), 409)
		self.assertEqual((self.get(n)["title"], self.get(n)["continuous"]), ("Release notes, weekly", False))
		self.assertIn("Release notes, weekly", F.cli("q-show", n, check=True)[1])

	def blocked_question(self, title):
		"""A new task and a master question that blocks it: (task number, question number)."""
		tid = int(re.search(r"added T(\d+)", F.cli("t-add", "--title", title, "Waits for " + title, check=True)[1]).group(1))
		out = F.cli("q-add", "--title", title, "--blocks", tid, "Which way? (a) left (b) right", check=True)[1]
		n = int(re.search(r"added Q(\d+)", out).group(1))
		self.assertIn("waiting: question", F.cli("t-show", tid, check=True)[1])
		return tid, n

	def test_partial_answer_keeps_tasks_waiting(self):
		"""Q681 4: an answer to a continuous question leaves its tasks waiting; the same answer to a plain question frees them."""
		held, n = self.blocked_question("Held")
		self.flag(n, True)
		self.send("POST", n, "/answer", {"answer": "a", "revision": self.get(n)["revision"]})
		self.assertIn("waiting: question", F.cli("t-show", held, check=True)[1])
		freed, m = self.blocked_question("Freed")
		self.send("POST", m, "/answer", {"answer": "a", "revision": self.get(m)["revision"]})
		self.assertNotIn("waiting: question", F.cli("t-show", freed, check=True)[1])

	def test_one_inbox_post_per_answer(self):
		"""Q681 3: an answer that also frees a task makes one inbox post, which names the answer."""
		tid, n = self.blocked_question("Posts")
		before = len(self.ledger.M.read_inbox()[0])
		self.send("POST", n, "/answer", {"answer": "b", "revision": self.get(n)["revision"]})
		self.assertNotIn("waiting: question", F.cli("t-show", tid, check=True)[1])
		posts = self.ledger.M.read_inbox()[0][before:]
		self.assertEqual(len(posts), 1, posts)
		self.assertIn(f"Answer for Q{n}", json.dumps(posts[0]))

	def test_ledger_without_the_event(self):
		"""Questions of an older ledger have no flag and keep their usual turns."""
		n = self.ledger.q_add("Plain?", title="Plain")
		F.cli("q-answer", n, "yes", check=True)
		events = [ev for ev in self.ledger.ledger_events(False) if ev.get("event") != "continuous"]
		self.assertEqual(self.ledger.continuous_questions(events), set())
		self.assertEqual(self.ledger.question_threads(events)[n]["turn"], "closed")
		view = self.get(n)
		self.assertEqual((view["continuous"], view["turn"]), (False, "closed"))
		self.assertNotIn("Continuous:", F.cli("q-show", n, check=True)[1])


if __name__ == "__main__":
	unittest.main()

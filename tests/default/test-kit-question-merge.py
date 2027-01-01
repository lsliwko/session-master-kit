"""Merged, split and similar questions: ledger replay, waiting tasks, master commands and the dashboard API."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client
sys.path.pop(0)


class QuestionMerge(unittest.TestCase):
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

	# ---- helpers
	def send(self, method, path, body=None, status=200):
		code, _, raw = self.client.request(method, "/api/v2" + path,
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}, b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw[:600])
		return json.loads(raw)["data" if code < 400 else "error"]

	def get(self, n):
		return self.send("GET", f"/questions/{n}")

	def ok(self, *args):
		code, out = F.cli(*args)
		self.assertEqual(code, 0, out)
		return out

	def refused(self, *args):
		code, out = F.cli(*args)
		self.assertNotEqual(code, 0, out)
		return out

	def add(self, title, text="Which one?", *more):
		return int(self.ok("q-add", "--title", title, *more, text).split("added Q")[1].split(":")[0])

	def task(self, title, project=None):
		out = self.ok("t-add", "--title", title, "--category", "board", *(["--project", project] if project else []), title)
		return int(out.split("T")[1].split()[0].strip(":."))

	def wait_line(self, t):
		return next((line for line in self.ok("t-show", t).splitlines() if line.startswith("- Ledger:")), "")

	# ---- merge
	def test_merge_keeps_both_and_moves_the_reader(self):
		a, b = self.add("Keep one", "First question?"), self.add("Fold one", "Second question?")
		out = self.ok("q-merge", a, b)
		self.assertIn(f"Q{b} was merged into Q{a}.", out)
		self.assertIn("repeat it in", out)	# its choice is still open
		shown = self.ok("q-show", b)
		self.assertIn(f"Q{b} was merged into Q{a}", shown)
		self.assertIn(f"Closed (merged into Q{a})", shown)
		self.assertIn("Second question?", shown)
		self.assertIn(f"Merged questions: Q{b}", self.ok("q-show", a))
		self.assertNotIn(f"\nQ{b} [", "\n" + self.ok("q-list"))
		for cmd in (("q-reply", b, "hello"), ("q-write", b, "hello"), ("q-done", b, "a")):
			self.assertIn(f"merged into Q{a}", self.refused(*cmd))

	def test_note_to_the_master_about_an_open_choice(self):
		a, b = self.add("Note target"), self.add("Note source")
		self.ok("q-merge", a, b)
		self.assertIn(f"repeat it in Q{a}", self.ok("inbox", "--all"))

	def test_chain_and_circle(self):
		a, b, c = self.add("Chain a"), self.add("Chain b"), self.add("Chain c")
		self.ok("q-merge", b, c)
		self.ok("q-merge", a, b)
		self.assertIn(f"Closed (merged into Q{a})", self.ok("q-show", c))
		self.assertIn(f"merged into Q{a}", self.refused("q-reply", c, "x"))
		self.assertEqual(sorted(self.get(a)["merged"]), [b, c])
		for pair in ((c, a), (b, a), (a, c), (a, a)):
			self.refused("q-merge", *pair)

	def test_other_project_is_refused(self):
		a, b = self.add("Home one"), self.add("Elsewhere", "Which?", "--project", "otherproj")
		for pair in ((a, b), (b, a)):
			self.assertIn("different projects", self.refused("q-merge", *pair))
		self.assertNotIn("merged", self.ok("q-show", b))

	def test_question_without_a_project_takes_the_other(self):
		a = self.add("Has a project", "Which?", "--project", "otherproj")
		b = int(F.ask("No project chosen yet")[1].split("Q")[1].split()[0])
		self.ok("q-merge", a, b)
		self.assertEqual(self.get(b)["project"], self.get(a)["project"])

	def answer_member(self, root, owner):
		member = self.get(owner)
		self.send("POST", f"/questions/{root}/answer", {"root": root, "owner": owner, "revision": self.get(root)["revision"],
		          "other_revision": member["revision"], "prompt": member["prompt"], "chosen": None, "answer": "yes"})

	def test_waiting_tasks_follow(self):
		t, u = self.task("Waits by block"), self.task("Waits by t-block")
		a = self.add("Wait target")
		b = self.add("Wait source", "Which?", "--blocks", str(t))
		self.ok("t-block", u, "--on", f"Q{b}")
		self.ok("q-merge", a, b)
		self.assertIn("waiting: question", self.wait_line(t))
		self.assertIn(f"Q{a}", self.ok("t-show", u))
		self.assertIn(f"merged into Q{a}", self.refused("t-block", t, "--on", f"Q{b}"))
		self.ok("q-answer", a, "yes")
		self.ok("q-handled", a)
		self.assertIn(f"Q{b}/1@", self.ok("q-done", a, "noted"))
		self.assertIn("waiting: question", self.wait_line(t))
		self.assertIn("Blocked by", self.ok("t-show", u))
		self.answer_member(a, b)
		self.assertNotIn("waiting:", self.wait_line(t))
		self.assertNotIn("Blocked by", self.ok("t-show", u))

	def test_merge_keeps_an_answered_wait_released(self):
		t = self.task("Released by its answer")
		a, b = self.add("Stays open"), self.add("Answered first")
		self.ok("t-block", t, "--on", f"Q{b}")
		self.ok("q-answer", b, "yes")
		self.ok("q-handled", b)
		self.ok("q-merge", a, b)
		self.assertNotIn("Blocked by", self.ok("t-show", t))

	def test_notice_of_a_merge_names_only_an_open_choice(self):
		a, b = self.add("Notice target"), self.add("Asked and answered", "Which? (a) one (b) two")
		self.ok("q-answer", b, "a")
		self.ok("q-handled", b)
		self.ok("q-reply", b, "Noted.")
		self.assertIn("reopen", self.ok("q-write", b, "Done. Nothing to answer."))	# reopens it, asks nothing
		self.ok("q-write", b, "--note", "One more plain line.")
		out = self.ok("q-merge", a, b)
		self.assertNotIn("still asks", out)
		c = self.add("Asks again", "Which? (a) one (b) two")
		self.ok("q-answer", c, "a")
		self.ok("q-handled", c)
		self.ok("q-reply", c, "Noted.")
		self.ok("q-write", c, "And now? (a) this (b) that")
		self.assertIn("still asks", self.ok("q-merge", a, c))

	def test_bookmark_moves_to_the_target(self):
		a, b = self.add("Star target"), self.add("Starred source")
		self.send("PATCH", f"/questions/{b}/bookmark", {"bookmarked": True})
		self.ok("q-merge", a, b)
		target, source = self.get(a), self.get(b)
		self.assertEqual((target["bookmarked"], source["bookmarked"], source["can_bookmark"]), (True, False, False))
		rows = self.send("GET", "/questions")
		row = next(r for r in rows["other"] if r["id"] == b)
		self.assertEqual((row["bookmarked"], row["can_bookmark"]), (False, False))
		self.send("PATCH", f"/questions/{a}/bookmark", {"bookmarked": False})
		self.assertFalse(self.get(a)["bookmarked"])

	def test_closed_target_with_waiting_task_is_refused(self):
		t = self.task("Would wait for ever")
		a = self.add("Closed target")
		b = self.add("Blocking source", "Which?", "--blocks", str(t))
		self.ok("q-done", a, "yes")
		self.assertIn("reopen", self.refused("q-merge", a, b))

	def test_two_writers_at_once(self):
		a, b, c = self.add("Race a"), self.add("Race b"), self.add("Race c")
		with ThreadPoolExecutor(2) as pool:
			circle = list(pool.map(lambda pair: F.cli("q-merge", *pair)[0], [(a, b), (b, a)]))
		self.assertEqual(sorted(code == 0 for code in circle), [False, True], circle)
		open_one = a if circle[0] == 0 else b
		d = self.add("Race d")
		with ThreadPoolExecutor(2) as pool:
			twice = list(pool.map(lambda pair: F.cli("q-merge", *pair)[0], [(c, open_one), (d, open_one)]))
		self.assertEqual(sorted(code == 0 for code in twice), [False, True], twice)

	def test_answer_arriving_during_a_merge(self):
		a, b = self.add("Stale target"), self.add("Stale source")
		old = {"other": b, "revision": self.get(a)["revision"], "other_revision": self.get(b)["revision"]}
		self.send("POST", f"/questions/{b}/answer", {"answer": "late", "revision": old["other_revision"], "prompt": self.get(b)["prompt"], "chosen": None})
		self.send("POST", f"/questions/{a}/merge", old, 409)
		with patch.dict(os.environ, SESSION_MASTER_DASHBOARD_WRITE="1"), self.assertRaisesRegex(Exception, "changed"):	# the author's own merge
			self.ledger.ledger_append([{"kind": "q", "id": b, "event": "merge", "into": a, "_revisions": {a: old["revision"], b: old["other_revision"]}}])
		self.assertNotIn("merged into", self.ok("q-show", b))

	def between_check_and_write(self, change):
		"""CHANGE runs when a write has passed its first checks and has not taken the ledger lock yet."""
		from smk.ledger import append
		save = append.ledger_append

		def late(*args, **kwargs):
			with patch.object(append, "ledger_append", save):
				change()
			return save(*args, **kwargs)
		return patch.object(append, "ledger_append", late)

	def test_answer_just_before_the_write_is_shown_first(self):
		from smk.base.errors import KitError
		a, b = self.add("Late target"), self.add("Late source")

		def answer(text):
			self.send("POST", f"/questions/{b}/answer", {"answer": text, "revision": self.get(b)["revision"], "prompt": self.get(b)["prompt"], "chosen": None})
		with self.between_check_and_write(lambda: answer("Take the green one")), \
		     self.assertRaisesRegex(KitError, "(?s)Take the green one.*not shown to this session"):
			self.ledger.q_merge(a, b)
		self.ledger.q_merge(a, b)	# it was read with the refusal
		self.assertIn(f"act on it in Q{a}", self.ok("inbox", "--all"))
		b = self.add("Late source of a caller who is never shown messages")
		with patch.dict(os.environ, SESSION_MASTER_DASHBOARD_WRITE="1"), \
		     self.between_check_and_write(lambda: answer("Take the red one")), self.assertRaisesRegex(KitError, "changed"):
			self.ledger.q_merge(a, b)
		self.assertNotIn("merged_into", self.get(b))

	def test_waits_are_read_again_at_the_write(self):
		from smk.base.errors import KitError
		t = self.task("Waits through a merge")
		a, b, c = self.add("Closes meanwhile"), self.add("Asks for the task", "Which?", "--blocks", str(t)), self.add("Stays open")
		with self.between_check_and_write(lambda: self.ok("q-done", a, "yes")), self.assertRaisesRegex(KitError, "reopen"):
			self.ledger.q_merge(a, b)
		self.assertIn("waiting: question", self.wait_line(t))
		self.assertTrue(self.get(b)["open"])
		with self.between_check_and_write(lambda: self.ok("q-merge", b, self.add("Another"))), self.assertRaisesRegex(KitError, "changed"):
			self.ledger.q_merge(c, b)
		self.assertTrue(self.get(b)["open"])
		self.assertIn("waiting: question", self.wait_line(t))
		self.ledger.q_merge(c, b)
		self.assertIn("waiting: question", self.wait_line(t))
		self.assertIn(f"Q{b}/1@", self.ok("q-done", c, "yes"))
		self.assertIn("waiting: question", self.wait_line(t))
		self.answer_member(c, b)
		self.assertNotIn("waiting:", self.wait_line(t))

	def test_choices_of_a_merged_question(self):
		a, b = self.add("Choices target"), self.add("Choices source", "Which?\n(a) Red\n(b) Green", "--default", "a")
		self.ok("q-answer", b, "a")
		self.ok("q-show", b)
		self.ok("q-merge", a, b)
		self.assertEqual(self.get(b)["choices"], ["(a) Red", "(b) Green"])	# answered before the merge
		whole = self.add("Choices to copy", "Which?\n(a) Red\n(b) Green")
		n = self.send("POST", f"/questions/{whole}/split", {"text": "Another matter", "revision": self.get(whole)["revision"]})["question_id"]
		self.ok("q-show", n)
		self.ok("q-merge", a, n)	# its choices are those of the question it was split from
		self.assertEqual(self.get(n)["choices"], [])

	def test_merged_questions_are_not_archived(self):
		a, b = self.add("Old target"), self.add("Old source")
		self.ok("q-merge", a, b)
		self.ok("q-done", a, "yes")
		self.ok("archive-state", "--only", "ledger", "--older-than", "0")
		self.assertIn(f"Closed (merged into Q{a})", self.ok("q-show", b))
		self.assertEqual(self.get(a)["merged"], [b])

	# ---- API
	def test_api_merge(self):
		a, b = self.add("Api target"), self.add("Api source")
		self.add("Api elsewhere", "Which?", "--project", "otherproj")
		found = self.send("GET", f"/questions/search?q=Api&for={a}&keywords=1")
		self.assertEqual([row["id"] for row in found["items"]], [b])
		self.assertEqual(found["refused"], [f"Q{b + 1} belongs to otherproj. Only questions of the same project can be merged."])
		self.send("POST", f"/questions/{a}/merge", {"other": b, "revision": self.get(a)["revision"], "other_revision": self.get(b)["revision"]})
		target, source = self.get(a), self.get(b)
		self.assertEqual((target["merged"], source["merged_into"], source["open"], source["options"]), ([b], a, False, []))
		self.send("POST", f"/questions/{b}/answer", {"answer": "x", "revision": source["revision"]}, 409)

	def test_merged_notice_is_no_news(self):
		a, b = self.add("News target"), self.add("News source")
		self.ledger.q_message(b, "A plain message")
		self.ok("q-show", b)
		self.ok("q-merge", a, b)
		data = self.send("GET", "/questions")
		row = next(r for r in data["other"] if r["id"] == b)
		self.assertEqual((row["merged_into"], row["turn"], row.get("notice"), row["rank"]), (a, "closed", None, [6, 6]))

	# ---- split
	def test_split(self):
		t = self.task("Split task")
		a = self.add("Whole", "Both things?", "--task", str(t))
		out = self.ok("q-split", a, "--newlines", "The second thing\\nin detail")
		n = int(out.split(" split from")[0].split("Q")[-1])
		new, old = self.get(n), self.get(a)
		self.assertEqual((new["title"], new["split_from"], old["split_into"]), ("The second thing", a, [n]))
		self.assertEqual([m["parts"][0]["text"] for m in new["messages"]][0], "Both things?")
		self.assertIn("The second thing", new["messages"][-1]["parts"][-1]["text"])
		self.assertIn(f"Split from: Q{a}", self.ok("q-show", n))
		self.assertIn(f"Split into: Q{n}", self.ok("q-show", a))
		self.assertTrue(old["open"])
		self.assertIn(str(t), self.ok("q-show", a))

	def test_api_split(self):
		a = self.add("Api whole", "Both?")
		rev = self.get(a)["revision"]
		self.send("POST", f"/questions/{a}/split", {"text": "", "revision": rev}, 422)
		self.send("POST", f"/questions/{a}/split", {"text": "New part", "title": "Own title", "revision": rev})
		n = self.get(a)["split_into"][0]
		new = self.get(n)
		self.assertEqual((new["title"], new["chat"], new["split_from"]), ("Own title", True, a))
		self.send("POST", f"/questions/{a}/split", {"text": "Stale", "revision": rev - 1}, 409)

	def test_split_conversation(self):
		a = self.add("Material", "First?", "--topic", "Materials", "--new-topic")
		self.ok("q-answer", a, "Middle")
		self.ok("q-reply", a, "Last")
		old = self.get(a)
		self.assertEqual([m["text"] for m in old["messages"]], ["First?", "Middle", "Last"])
		reply = self.send("POST", f"/questions/{a}/split", {"text": "New draft", "revision": old["revision"]})
		child = self.get(reply["question_id"])
		self.assertEqual(child["topic"], "Materials")
		self.assertEqual(child["exchange_count"], 1)
		self.assertEqual([(m["side"], m["time"], m["text"], m["from"], m["copied"]) for m in child["messages"][:-1]],
		                 [(m["side"], m["time"], m["text"], a, True) for m in old["messages"]])
		last = child["messages"][-1]
		self.assertEqual((last["side"], last["text"], last.get("copied", False)), ("author", "New draft", False))
		self.assertEqual(self.get(a)["messages"], old["messages"])

	def test_split_after_merge(self):
		a, b = self.add("Main thread", "Mine?"), self.add("Tab only", "Theirs?")
		self.ok("q-merge", a, b)
		self.assertIn(f"merged into Q{a}", self.refused("q-split", b, "Wrong tab"))
		self.ok("q-split", a, "Next?")
		child, = self.get(a)["split_into"]
		self.ok("q-split", child, "Final?")
		last, = self.get(child)["split_into"]
		self.assertEqual([(m["text"], m.get("from")) for m in self.get(last)["messages"]],
		                 [("Mine?", a), ("Next?", child), ("Final?", None)])
		self.assertEqual(self.get(a)["merged"], [b])

	def test_split_media(self):
		from base64 import b64decode
		picture = Path(F.PROJ, "sample.gif")
		picture.write_bytes(b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAA="))
		Path(F.PROJ, "details.md").write_text("Brief notes", encoding="utf-8")
		a = self.add("Reference", "Read details.md", "--picture", str(picture))
		self.ok("q-split", a, "Separate notes")
		child, = self.get(a)["split_into"]
		self.ok("q-merge", child, a)
		for n in (a, child):
			q = self.get(n)
			p, = q["pictures"] + q["earlier_pictures"]
			self.assertEqual(p["name"], picture.name)
			for url, content in ((f"pictures/{p['index']}", picture.read_bytes()), ("file?reference=details.md", b"Brief notes")):
				code, _, raw = self.client.request("GET", f"/api/v2/questions/{n}/{url}")
				self.assertEqual((code, raw), (200, content))

	def test_tab_order(self):
		a, b, c, d = [self.add("Tab " + s) for s in "ABCD"]
		for target, source in ((a, d), (b, c), (a, b)):
			self.ok("q-merge", target, source)
		self.assertEqual(self.get(a)["merged"], [d, c, b])
		self.assertEqual(self.get(c)["merged_into"], a)

	def test_search_history(self):
		a, b = self.add("Current"), self.add("Prior", "Tamarind?")
		self.ok("q-merge", a, b)
		for query in (f"Q{b}", "Tamarind"):
			url = f"/questions/search?q={query}&keywords=1"
			found = {r["id"]: r for r in self.send("GET", url)["items"]}
			self.assertEqual(found[b]["merged_into"], a)
			self.assertNotIn(b, [r["id"] for r in self.send("GET", url + f"&for={a}")["items"]])
		self.assertIn(f"into={a}", self.ok("q-history", b))

	def test_pending_author(self):
		first, a, b = self.add("Opened first"), self.add("Receiving"), self.add("Pending", "Which one?", "--task", str(t := self.task("Work")))
		self.ok("q-answer", b, "Consider the estimate")
		self.send("POST", f"/questions/{b}/followup", {"text": "And the cost?", "revision": self.get(b)["revision"]})
		self.ok("q-show", b)
		self.ok("q-merge", a, b)
		self.assertIn(f"act on it in Q{a}", self.ok("inbox", "--all"))
		last = self.add("Opened after the merge")
		for args, handled in ((("q-handled", b, "Considered"), False), (("t-done", t, "Finished"), False), (("q-merge", last, a), False),
		                      (("q-write", last, "--note", "Noted."), True), (("q-merge", first, last), True)):
			self.ok(*args)
			self.assertIs(self.get(b)["answer_handled"], handled, args)

	def test_retry(self):
		a = self.add("Retry split")
		with patch.dict(F.ENV, SMK_REQUEST_ID="a" * 32):
			self.ok("q-split", a, "Only once")
			child, = self.get(a)["split_into"]
			tkit.drop_ledger_database(state=F.STATE)
			self.ok("q-split", a, "Only once")
		self.assertEqual(self.get(a)["split_into"], [child])
		self.assertEqual(self.get(child)["split_from"], a)

	def test_stale_target(self):
		a, b = self.add("Changed"), self.add("Untouched")
		body = {"other": b, "revision": self.get(a)["revision"], "other_revision": self.get(b)["revision"]}
		self.ok("q-answer", a, "Changed my mind")
		from smk.dashboard import actions_questions
		with patch.object(actions_questions, "_question_write") as writer:
			self.send("POST", f"/questions/{a}/merge", body, 409)
			writer.assert_not_called()
		self.assertTrue(self.get(b)["open"])

	def test_unknown_and_batch_numbers(self):
		a, missing = self.add("Known"), 99999999
		for args in (("q-merge", a, missing), ("q-merge", missing, a), ("q-split", missing, "Text"),
		             ("q-merge", a, f"{a},{missing}"), ("q-merge", a, a, missing)):
			self.refused(*args)
		self.assertNotIn("merged_into", self.get(a))
		self.assertNotIn("merged", self.get(a))

	def test_cross_project_api(self):
		a = self.add("Local only")
		b = self.add("Far away", "Where?", "--project", "otherproj")
		body = {"other": b, "revision": self.get(a)["revision"], "other_revision": self.get(b)["revision"]}
		self.send("POST", f"/questions/{a}/merge", body, 422)
		self.assertTrue(self.get(b)["open"])
		self.assertNotIn("merged", self.get(a))

	def test_read_and_bookmark(self):
		a, b = self.add("Read here"), self.add("Bookmarked there")
		self.ok("q-read", a)
		self.send("PATCH", f"/questions/{b}/bookmark", {"bookmarked": True})
		self.ok("q-merge", a, b)
		kept, tab = self.get(a), self.get(b)
		self.assertEqual((kept["read"], kept["bookmarked"]), (True, True))	# the bookmark went to the open one
		self.assertEqual((tab["read"], tab["bookmarked"]), (False, False))
		self.send("PATCH", f"/questions/{b}/bookmark", {"bookmarked": False})
		self.assertFalse(self.get(a)["bookmarked"])

	def test_closed_source_and_receipt(self):
		a, b = self.add("Live"), self.add("Already closed")
		self.ok("q-answer", b, "Yes")
		self.ok("q-handled", b, "Recorded")
		self.ok("q-done", b, "Finished")
		old = self.get(b)
		self.assertEqual(old["turn"], "closed")
		out = self.ok("q-merge", a, b)
		self.assertNotIn("act on it", out)
		self.assertNotIn("repeat it", out)
		self.assertEqual(self.get(b)["messages"], old["messages"])
		self.assertTrue(self.get(a)["open"])
		self.refused("q-reopen", b, "Again?")

	def test_decision_export(self):
		a = self.add("Unrelated topic")
		b = self.add("Exported", "Publish?", "--topic", "Editorial", "--new-topic")
		info = self.send("POST", f"/questions/{b}/export", {"auto": "on", "revision": self.get(b)["revision"]})
		path = Path(F.PROJ, info["decision_export"]["path"])
		self.ok("q-answer", b, "Publish in June")
		self.ok("q-show", b)
		self.ok("q-merge", a, b)
		self.assertEqual(self.get(b)["topic"], "Editorial")
		self.assertEqual(self.get(a)["topic"], "")
		self.assertEqual(path.read_text(encoding="utf-8").count("> Publish in June"), 1)

	def test_linked_tasks(self):
		t, u = self.task("Original link"), self.task("Added link")
		a = self.add("Recipient")
		b = self.add("Two links", "Ready?", "--task", str(t))
		self.ok("t-link", u, "--q", b)
		self.ok("q-split", b, "Other idea")
		child, = self.get(b)["split_into"]
		self.assertEqual(self.get(child)["linked_tasks"], [])
		self.ok("q-merge", a, b)
		self.assertEqual({r["id"] for r in self.get(b)["linked_tasks"]}, {t, u})
		before = self.get(b)["messages"]
		self.ok("t-done", u, "Delivered the result")
		self.assertIn("Delivered the result", self.get(a)["messages"][-1]["text"])
		self.assertEqual(self.get(b)["messages"], before)

	def test_script_buttons(self):
		Path(F.PROJ, "local.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
		Path(F.PROJ, "local.sh").chmod(0o755)
		a, b = self.add("No buttons"), self.add("Actions")
		self.ok("q-action", b, "--action", "Inspect", "local.sh")
		self.assertTrue(self.get(b)["scripts_active"])
		self.ok("q-merge", a, b)
		tab = self.get(b)
		self.assertEqual([s["label"] for s in tab["scripts"]], ["Inspect"])
		self.assertFalse(tab["scripts_active"])
		self.assertEqual(self.get(a)["scripts"], [])

	def test_imported_source(self):
		a = self.add("Current ledger")
		b = max(self.ledger.question_snapshot()[3]) + 1
		self.ledger.ledger_append([{"kind": "q", "id": b, "event": "add", "imported": True, "asked": "2020-04-01",
		                            "title": "Original", "text": "Earlier?", "raw": f"### Q{b} | Original\n- Question: Earlier?\n- Status: open\n"}])
		self.ok("q-merge", a, b)
		old = self.get(b)
		self.assertEqual(old["merged_into"], a)
		self.assertEqual([(m["text"], m["time"]) for m in old["messages"]], [("Earlier?", "2020-04-01")])

	def test_busy_merge(self):
		import sqlite3
		from contextlib import closing
		from smk.base.errors import KitError
		from smk.ledger import database, store
		a, b = self.add("Locked"), self.add("No partial merge")
		path = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = path.read_bytes()
		with closing(sqlite3.connect(store._database_for(str(path)))) as other, patch.object(database, "BUSY_MS", 0):
			other.execute("BEGIN IMMEDIATE")
			with self.assertRaisesRegex(KitError, "busy"):
				self.ledger.q_merge(a, b)
		self.assertEqual(path.read_bytes(), before)
		self.assertTrue(self.get(b)["open"])

	def test_interrupted_split(self):
		from smk.ledger import database
		a = self.add("Recover")
		path = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = path.read_bytes()
		# The text line has reached disk, but the index transaction has not committed.
		with patch.object(database, "_apply", side_effect=SystemExit("interrupted")), patch.object(database.busy, "cut_back"):
			with self.assertRaisesRegex(SystemExit, "interrupted"):
				self.ledger.q_split(a, "Recovered draft")
		self.assertEqual(len(path.read_bytes()[len(before):].splitlines()), 1)
		child, = self.get(a)["split_into"]
		self.assertEqual(self.get(child)["split_from"], a)
		self.ok("q-read", a)
		self.assertEqual(self.get(a)["split_into"], [child])
		self.assertEqual(self.get(child)["messages"][-1]["text"], "Recovered draft")

	def test_rebuild(self):
		from smk.ledger import database, store
		a, b = self.add("Retained"), self.add("Apricot")
		t = self.task("Dependent")
		self.ok("t-block", t, "--on", f"Q{b}")
		self.ok("q-merge", a, b)
		self.ok("q-split", a, "Apricot notes")
		child, = self.get(a)["split_into"]

		def snapshot():
			return ([self.get(n) for n in (a, b, child)], self.ok("t-show", t),
			        self.send("GET", "/questions/search?q=Apricot&keywords=1")["items"])

		before = snapshot()
		path = F.ENV["MASTER_LEDGER_FILE"]
		db = store._database_for(path)
		tkit.drop_ledger_database(ledger=path)
		self.assertFalse(Path(db).exists())
		database.rebuild(path, db)
		self.assertEqual(snapshot(), before)

	def test_split_requires_revision(self):
		a = self.add("Unsynchronised")
		self.send("POST", f"/questions/{a}/split", {"text": "Missing revision"}, 400)
		self.assertNotIn("split_into", self.get(a))

	def test_merged_controls(self):
		a, b = self.add("Keep"), self.add("Read only")
		self.ok("q-merge", a, b)
		tab = self.get(b)
		self.assertEqual((tab["can_edit_title"], tab["can_set_project"]), (False, False))

	def test_choice_buttons(self):
		a, b = self.add("Keep open"), self.add("Pick", "Which?\n(a) Red\n(b) Green")
		choices = self.get(b)["options"]
		self.assertEqual(len(choices), 2)
		self.ok("q-merge", a, b)
		tab = self.get(b)
		self.assertEqual((tab["options"], tab["choices"]), ([], choices))

	def test_late_wait(self):
		from smk.base.errors import KitError
		from smk.ledger import append
		t = self.task("Late dependency")
		a, b = self.add("Already done"), self.add("Still needed")
		self.ok("q-done", a, "Done")
		save = append.ledger_append

		def arrive(*args, **kwargs):
			self.ok("t-block", t, "--on", f"Q{b}")
			return save(*args, **kwargs)

		with patch.object(append, "ledger_append", arrive), self.assertRaises(KitError):
			self.ledger.q_merge(a, b)
		self.assertTrue(self.get(b)["open"])
		self.assertEqual(self.get(b)["blocking_tasks"], [t])

	def test_late_author_message(self):
		from smk.base.errors import KitError
		from smk.ledger import append
		a, b = self.add("Target"), self.add("Awaiting response")
		rev = self.get(b)["revision"]
		save = append.ledger_append

		def arrive(*args, **kwargs):
			self.send("POST", f"/questions/{b}/answer", {"answer": "New information", "revision": rev, "prompt": self.get(b)["prompt"], "chosen": None})
			return save(*args, **kwargs)

		with patch.object(append, "ledger_append", arrive), self.assertRaises(KitError):
			self.ledger.q_merge(a, b)
		source = self.get(b)
		self.assertNotIn("merged_into", source)
		self.assertEqual(source["messages"][-1]["text"], "New information")

	def test_open_dialog_links(self):
		"""A second page needs a change on the open row to know that its links are stale."""
		a, b = self.add("Still open"), self.add("Joined elsewhere")

		def row():
			return next(q for q in self.send("GET", "/questions")["open"] if q["id"] == a)

		before = row()
		self.ok("q-merge", a, b)
		merged = row()
		self.ok("q-split", a, "New branch")
		split = row()
		self.assertEqual((merged != before, split != merged), (True, True))

	def test_dashboard_retry(self):
		a = self.add("Page retry")
		url = f"/api/v2/questions/{a}/split"
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000", "X-SMK-Request-Id": "b" * 32}
		body = json.dumps({"text": "Once", "revision": self.get(a)["revision"]}).encode()
		code, _, raw = self.client.request("POST", url, headers, body)
		self.assertEqual(code, 200, raw)
		child = json.loads(raw)["data"]["question_id"]
		code, _, replayed = self.client.request("POST", url, dict(headers, **{"X-SMK-Request-Age": "1"}), body)
		self.assertEqual(code, 200, replayed)
		self.assertEqual(json.loads(replayed)["data"]["question_id"], child)
		self.assertEqual(self.get(a)["split_into"], [child])

	def test_search_passages(self):
		from smk.dashboard import embedding_queue, embedding_sources
		a, b = self.add("Curator", "Earlier prompt"), self.add("Gallery", "Tab text")
		cursor, _ = embedding_queue._changes(None)
		self.ok("q-merge", a, b)
		self.ok("q-split", a, "--title", "Branch", "Later draft")
		child, = self.get(a)["split_into"]
		self.assertIn(child, embedding_queue._changes(cursor)[1])
		self.assertIn("Tab text", "\n".join(embedding_sources.question_texts({b})))
		passages = "\n".join(embedding_sources.question_texts({child}))
		self.assertIn("Earlier prompt", passages)
		self.assertIn("Later draft", passages)

	def test_a_copied_answer_frees_no_task(self):
		t = self.task("Needs its own answer")
		a = self.add("Answered whole")
		self.ok("q-answer", a, "yes")
		self.ok("q-show", a)
		self.ok("q-split", a, "And the other part?")
		n, = self.get(a)["split_into"]
		self.ok("t-block", t, "--on", f"Q{n}")
		self.ok("q-done", n, "not needed")
		self.assertIn(f"Blocked by: Q{n}", self.ok("t-show", t))
		self.ok("q-reopen", n, "Which part?")
		self.ok("q-answer", n, "the second")
		self.ok("q-handled", n)
		self.ok("q-done", n, "noted")
		self.assertNotIn("Blocked by", self.ok("t-show", t))

	def test_split_takes_the_pictures_shown_now(self):
		from base64 import b64decode
		old, new = Path(F.PROJ, "split-old.gif"), Path(F.PROJ, "split-new.gif")
		for path in (old, new):
			path.write_bytes(b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAA="))
		a = self.add("Pictures to split", "Old prompt?", "--picture", str(old))
		self.ok("q-edit", a, "--picture", str(new))

		def shown(n):
			q = self.get(n)
			return [p["name"] for p in q["pictures"] + q["earlier_pictures"]]
		self.assertEqual(shown(a), [new.name])
		self.ok("q-split", a, "New master prompt?")
		by_author = self.send("POST", f"/questions/{a}/split", {"text": "New author prompt", "revision": self.get(a)["revision"]})["question_id"]
		by_master = self.get(a)["split_into"][0]
		self.assertEqual((shown(by_master), shown(by_author)), ([new.name], [new.name]))
		self.assertEqual((self.get(by_master)["question"], self.get(by_author)["question"]), ("New master prompt?", "New author prompt"))

	def test_the_page_tells_when_the_master_got_no_message(self):
		from smk.dashboard import actions_questions
		a, b = self.add("Inbox target"), self.add("Inbox source")
		run = actions_questions.subprocess.run

		def offline(command, *args, **kwargs):
			at = command.index("-c") + 1
			broken = "import master\ndef broken(*a, **k): raise OSError('offline')\nmaster.post = broken\n"
			return run([*command[:at], command[at].replace("import master\n", broken, 1), *command[at + 1:]], *args, **kwargs)
		with patch.object(actions_questions.subprocess, "run", offline):
			made = self.send("POST", f"/questions/{a}/split", {"text": "Unheard", "revision": self.get(a)["revision"]})
			merged = self.send("POST", f"/questions/{a}/merge", {"other": b, "revision": self.get(a)["revision"], "other_revision": self.get(b)["revision"]})
		for n, data in ((self.get(a)["split_into"][0], made), (b, merged)):
			self.assertEqual(data, {"question_id": n, "message": f"Q{n} saved. Inbox notification unavailable. Do not resend."})

	def test_an_answer_reaches_the_master_when_its_writer_ends_early(self):
		from smk.dashboard import actions_questions
		n, start = self.add("Writer ends early"), actions_questions._run_writer

		def cut(argv, *args):
			gone = "import master, os\nmaster.post = lambda *a, **k: os._exit(9)\n"
			return start([arg.replace("import master\n", gone, 1) for arg in argv], *args)
		q = self.get(n)
		with patch.object(actions_questions, "_run_writer", cut):
			self.send("POST", f"/questions/{n}/answer", {"answer": "Kept", "revision": q["revision"], "prompt": q["prompt"], "chosen": None})
		self.assertIn(f"Author message saved in Q{n}", self.ok("inbox", "--all"))

	# ---- similar
	def drain(self):
		"""What the dashboard's worker does after a write."""
		self.ledger.drain_similar()

	def similar(self, n):
		self.drain()
		return [row["id"] for row in self.get(n).get("similar", [])]

	def test_similar_by_words_and_master_entries(self):
		a = self.add("Zebra crossing paint", "Which zebra crossing paint?")
		b = self.add("Paint for the zebra crossing", "Zebra crossing paint again?")
		c = self.add("Lunar telescope", "Buy a telescope?")
		far = self.add("Zebra crossing paint elsewhere", "Which zebra crossing paint?", "--project", "otherproj")
		self.assertEqual(self.similar(a), [b])
		self.assertEqual(self.similar(c), [])
		self.assertNotIn(far, self.similar(b))
		self.ok("q-similar", a, c, "one order")
		self.drain()
		rows = self.get(a)["similar"]
		self.assertEqual([(r["id"], r["reason"]) for r in rows], [(c, "one order"), (b, "")])
		self.assertIn(f"Q{c}", self.ok("q-similar", a))
		self.ok("q-similar", a, c, "--remove")
		self.assertEqual(self.similar(a), [b])
		self.ok("q-merge", a, b)
		self.assertEqual(self.similar(a), [])

	def test_opening_a_question_computes_nothing(self):
		a = self.add("Quiet reading", "Read only?")
		path = Path(F.STATE, "question-similar.json")
		self.drain()
		before = path.read_bytes(), path.stat().st_mtime_ns
		self.get(a)
		self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))

	def test_a_write_only_notes_and_the_lists_equal_a_full_run(self):
		path = Path(F.STATE, "question-similar.json")
		self.drain()
		path.unlink(missing_ok=True)
		a = self.add("Harbour crane colour", "Which harbour crane colour?")
		b = self.add("Colour of the harbour crane", "Harbour crane colour again?")
		c = self.add("Harbour crane height", "How high is the harbour crane?")
		self.ok("q-show", a)
		self.ok("q-write", a, "Which colour has the harbour crane now?", "--replace")
		self.assertFalse(path.exists(), "a write made the lists itself")
		self.drain()
		made = json.loads(path.read_text(encoding="utf-8"))
		every = {int(n) for n in self.ledger.question_snapshot()[3]}
		path.unlink()
		self.ledger.api.refresh_similar(every)
		full = json.loads(path.read_text(encoding="utf-8"))
		for n in map(str, (a, b, c)):
			self.assertEqual(made[n], full[n])
		self.assertTrue(made[str(a)]["items"])
		d = self.add("Harbour crane driver", "Who drives the harbour crane?")
		self.assertIn(f"Q{d} ", self.ok("q-similar", a))	# the command makes the noted lists itself

	def test_the_dashboard_worker_makes_the_noted_lists(self):
		from threading import Event
		from smk.dashboard import embedding_queue, question_search
		self.drain()
		a = self.add("Orchard ladder rental", "Rent the orchard ladder?")
		b = self.add("Rental of an orchard ladder", "Orchard ladder rental again?")
		stop, wake = Event(), Event()
		with patch.object(wake, "wait", side_effect=lambda _delay: stop.set()), \
		     patch.object(embedding_queue, "page_open", return_value=True), \
		     patch.object(question_search, "embedding_plan", return_value=(None, False, False)):
			embedding_queue._run(stop, wake)
		self.assertIn(b, [row["id"] for row in self.get(a)["similar"]])

	def test_a_slower_run_takes_nothing_back(self):
		"""A run which read the ledger before another one keeps the later time and the later question of the other one."""
		from smk.ledger import similar
		a = self.add("Buoy light colour", "Which buoy light colour?")
		self.drain()
		path = Path(F.STATE, "question-similar.json")
		update = similar._update

		def later(change):
			data = json.loads(path.read_text(encoding="utf-8"))
			data[str(a)].update(last=last + 500, revision=99)
			data[str(a + 1)] = dict(data[str(a)], title="Added meanwhile", items=[])
			path.write_text(json.dumps(data), encoding="utf-8")
			return update(change)
		last = json.loads(path.read_text(encoding="utf-8"))[str(a)]["last"]
		with patch.object(similar, "_update", later):
			similar.refresh({a})
		data = json.loads(path.read_text(encoding="utf-8"))
		self.assertEqual(data[str(a)]["last"], last + 500)
		self.assertEqual(data.pop(str(a + 1))["title"], "Added meanwhile")
		path.write_text(json.dumps(data), encoding="utf-8")

	def test_similar_numbers_stay_noted_when_the_lists_fail(self):
		from smk.ledger import similar
		self.drain()
		a = self.add("Signal flag supplier", "Who supplies signal flags?")
		b = self.add("Supplier of the signal flag", "Signal flag supplier again?")
		with patch.object(similar, "refresh", side_effect=OSError("disk full")):
			self.assertRaises(OSError, self.drain)
		self.assertIn(b, self.similar(a))

	def test_similar_with_embeddings(self):
		a = self.add("Vehicle upkeep", "Who repairs it?")
		b = self.add("Automobile mechanic", "Whom do we call?")
		self.assertNotIn(b, self.similar(a))	# no shared words
		from smk.dashboard import embedding_sources, question_search
		close = ("Vehicle upkeep", "Automobile mechanic")

		def vectors(_key, texts, _deadline):
			return "model", [[1.0, 0.0] if any(word in text for word in close) else [0.0, 1.0] for text in texts]
		with patch.object(question_search, "local_vectors", side_effect=vectors):
			embedding_sources.similar_questions("key", [a])
		self.assertIn(b, self.similar(a))
		self.assertIn(a, self.similar(b))
		with patch.object(question_search, "local_vectors", return_value=None):
			embedding_sources.similar_questions("key", [a])	# no local model: the list stays
		self.assertIn(b, self.similar(a))

	# ---- similar: age limit and minimum score
	def age_lists(self, specs, merges=(), named=(), meaning=None, numbers=None, extra=()):
		"""Make the lists from made-up events. SPECS: {number: days after the start, or (days, text)}. Return (shown, lists)."""
		from datetime import datetime, timedelta, timezone
		from smk.ledger import merge, places, similar
		folder = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, folder)
		start = datetime(2026, 12, 1, tzinfo=timezone.utc)
		events = []
		for n, spec in specs.items():
			days, text = spec if isinstance(spec, tuple) else (spec, "harbour crane colour")
			events.append({"kind": "q", "id": n, "event": "add", "title": text, "text": text, "ts": (start + timedelta(days=days)).isoformat()})
		events += [{"kind": "q", "id": source, "event": "merge", "into": into} for into, source in merges]
		events += extra
		entries = [{"kind": "q", "id": a, "event": "similar", "other": b, "reason": "same"} for a, b in named]
		for target, value in ((similar, "_path"), (similar, "_noted")):
			p = patch.object(target, value, return_value=os.path.join(folder, value))
			p.start()
			self.addCleanup(p.stop)
		for p in (patch.object(merge, "stored", return_value=merge.direct(events)), patch.object(similar, "stored_entries", return_value=entries),
		          patch.object(places, "ledger_mode", return_value=True)):
			p.start()
			self.addCleanup(p.stop)
		similar.refresh(set(specs) if numbers is None else numbers, events=events, meaning=meaning)
		return (lambda n: [row["id"] for row in similar.shown(n)]), similar

	def test_similar_age_limit_to_the_second(self):
		second = 1 / 86400
		shown, _ = self.age_lists({9001: 20, 9002: 13, 9003: 13 - second, 9004: 90})
		self.assertEqual(sorted(shown(9001)), [9002, 9004])

	def test_similar_age_limit_follows_merges_and_splits(self):
		shown, similar = self.age_lists({9001: 30, 9002: 10, 9003: 5}, numbers={9001})
		self.assertEqual(shown(9001), [])
		shown, _ = self.age_lists({9001: 30, 9002: 10, 9003: 5, 9004: 11, 9005: 40}, merges=((9004, 9003), (9001, 9004)), numbers={9003})
		self.assertEqual(shown(9001), [9005, 9002])	# 9003, merged through 9004, moves the limit back; its note remakes 9001
		split = [{"kind": "q", "id": 9006, "event": "add", "title": "harbour crane colour", "text": "harbour crane colour", "split_from": 9001,
		          "ts": "2027-01-10T00:00:00+00:00"}, {"kind": "q", "id": 9001, "event": "split", "new": 9006}]
		shown, _ = self.age_lists({9001: 30, 9002: 10, 9003: 5, 9005: 40}, merges=((9001, 9003),), extra=split)
		self.assertIn(9002, shown(9001))
		self.assertNotIn(9002, shown(9006))	# the split off question has no old members
		self.assertIn(9005, shown(9006))

	def test_similar_old_questions_do_not_fill_the_list(self):
		specs = {n: (0, "harbour crane colour") for n in range(9001, 9013)}
		specs.update({9020: 30, 9000: (30, "harbour crane height"), 9050: (30, "lunar telescope")})
		shown, _ = self.age_lists(specs)
		self.assertEqual(shown(9020), [9000])

	def test_similar_list_of_an_older_version(self):
		shown, similar = self.age_lists({9001: 30, 9002: 29, 9003: 0})
		data = similar.load()
		for row in data.values():
			del row["last"]
		data["9001"]["items"].append([9003, 5])
		similar._update(lambda old: old.update(data))
		self.assertEqual(shown(9001), [])
		with patch.object(similar, "refresh") as refresh:
			similar.drain()
		refresh.assert_called_once_with(set())	# it finds the older lists itself

	def test_similar_damaged_row_is_made_again(self):
		from smk.ledger import similar
		ids = self.older_quartet("gneiss")
		similar._update(lambda data: data.update({str(ids[0]): None}))
		self.assertIn(f"Q{ids[1]}", self.ok("q-similar", ids[0], ids[1], "one stone"))

	def test_similar_mark_stays_over_two_word_refreshes(self):
		from smk.ledger import similar
		ids = self.older_quartet("schist")
		similar.drain()
		similar.refresh(ids[:2])
		similar.refresh(ids[:2])
		self.assertTrue(all(similar.load()[str(n)].get("embed") for n in ids), similar.load())

	def test_similar_late_refresh_keeps_newer_scores(self):
		"""A refresh which read the older lists and writes after another caller has made and scored them."""
		from smk.ledger import similar
		ids = self.older_quartet("dolomite")
		update = similar._update

		def late(change):
			with patch.object(similar, "_update", update):
				similar.refresh(ids, meaning=lambda a, b: 1.0)
			update(change)
		with patch.object(similar, "_update", late):
			similar.refresh(ids[:2])
		self.assertTrue(all(similar.load()[str(n)]["semantic"] for n in ids[2:]), similar.load())

	def test_similar_stale_events_do_not_replace_a_newer_list(self):
		"""Two callers make the list of one question: the one which read the ledger before the last change reads it again."""
		from smk.ledger import similar
		ids = self.older_quartet("gabbro")
		similar.refresh(ids)
		events = similar.store.ledger_events(False)
		self.ok("q-edit", ids[0], "--title", "Revised gabbro")
		similar.refresh({ids[0]})
		newer = similar.load()[str(ids[0])]
		similar.refresh({ids[0]}, events=events)
		row = similar.load()[str(ids[0])]
		self.assertEqual((row["title"], row["revision"]), ("Revised gabbro", newer["revision"]))

	def test_similar_older_lists_are_scored_again_after_a_miss(self):
		from smk.dashboard import embedding_queue, question_search
		from smk.ledger import similar
		ids = self.older_quartet("diorite")
		for name, pause, expected in (("soon", 1, 1), ("later", 100, 2)):
			with self.subTest(name):
				self.older_lists(*ids)
				clock, calls = [1000.0], []

				def vectors(_key, texts, _deadline):
					calls.append(clock[0])
					return None if len(calls) == 1 else ("model", [[1.0, 0.0] for _ in texts])
				with patch.object(question_search, "local_vectors", side_effect=vectors), \
				     patch.object(embedding_queue.time, "monotonic", side_effect=lambda: clock[0]):
					self.embedding_ticks(ticks=5, real=True, clock=(clock, pause))
				self.assertEqual(len(calls), expected)
				self.assertEqual(all(similar.load()[str(n)]["semantic"] for n in ids), expected == 2)

	def older_lists(self, *numbers):
		"""Put the lists into the form of version 15.10.0: entries [question, score], no "last"."""
		from smk.ledger import similar

		def change(data):
			for row in data.values():
				row.pop("last", None)
				row["semantic"] = True
				row["items"] = [item[:2] for item in row["items"]]
		similar._update(change)
		self.assertTrue(all(similar.load()[str(n)]["items"] for n in numbers))

	def older_quartet(self, word):
		self.drain()
		ids = [self.add(f"{word} orchard {i}", f"{word} juniper orchard") for i in range(4)]
		self.drain()
		self.older_lists(*ids)
		return ids

	def embedding_ticks(self, fail=False, ticks=3, real=False, clock=None):
		"""Run the dashboard's worker for TICKS ticks, the first batch failing when FAIL; return the numbers given to the embeddings."""
		from threading import Event
		from smk.dashboard import embedding_queue, embedding_sources, question_search
		stop, wake, waits, given = Event(), Event(), [], []

		def wait(delay):
			waits.append(delay)
			if clock:
				clock[0][0] += clock[1]
			if len(waits) == ticks:
				stop.set()

		def embed(_key, ids):
			given.append(set(ids))
			embedding_sources.shared.ledger.refresh_similar(ids, meaning=lambda a, b: 1.0)

		def warm(*_args):
			if fail and not waits:
				raise OSError("offline")
		with patch.object(wake, "wait", side_effect=wait), patch.object(embedding_queue, "page_open", return_value=True), \
		     patch.object(question_search, "embedding_plan", return_value=("test", True, False)), \
		     patch.object(embedding_sources, "question_texts", side_effect=lambda ids=None, **_kw: ["one"]), \
		     patch.object(embedding_sources, "warm_batch", side_effect=warm), \
		     patch.object(embedding_sources, "similar_questions", side_effect=embedding_sources.similar_questions if real else embed):
			embedding_queue._run(stop, wake)
		return given

	def test_similar_older_lists_named_before_the_first_run(self):
		from smk.ledger import similar
		a, b, c, d = self.older_quartet("kelp")
		self.ok("q-similar", a, b, "moss")
		self.older_lists(a, b, c, d)
		x, y = self.add("Chlorophyll"), self.add("Sunflower")
		self.ok("q-similar", x, y, "flowers")
		self.assertIn(f"Q{d}", self.ok("q-similar", c))
		self.assertTrue(all(len(item) == 3 for row in similar.load().values() for item in row["items"]))
		given = set().union(*self.embedding_ticks())	# made again by the CLI, still embedded
		self.assertTrue({a, b, c, d} <= given)

	def test_similar_older_lists_get_their_embeddings_once(self):
		ids = set(self.older_quartet("basalt"))
		given = self.embedding_ticks()
		self.assertEqual(len(given), 1)
		self.assertTrue(ids <= given[0])
		self.assertEqual(self.embedding_ticks(), [])

	def test_similar_older_lists_get_their_embeddings_after_a_failed_batch(self):
		ids = set(self.older_quartet("quartz"))
		self.assertTrue(ids <= set().union(*self.embedding_ticks(fail=True)))

	def test_similar_embeddings_of_a_merged_question_go_to_its_root(self):
		from smk.dashboard import embedding_sources, question_search
		a, b = self.add("Vellum binder", "Who binds it?"), self.add("Parchment stitcher", "Whom do we ask?")
		self.ok("q-merge", a, b)
		self.drain()
		with patch.object(question_search, "local_vectors", side_effect=lambda _k, texts, _d: ("model", [[1.0, 0.0] for _ in texts])), \
		     patch.object(embedding_sources.shared.ledger, "refresh_similar") as refresh:
			embedding_sources.similar_questions("key", [b])
		self.assertEqual(refresh.call_args.args[0], {a})

	def test_similar_age_limit_counts_from_the_newest_message(self):
		from smk.base import timefmt
		from smk.ledger import similar
		days = ["2026-12-01T00:00:00+00:00", "2026-12-21T00:00:00+00:00", "2026-12-30T00:00:00+00:00"]
		thread = {"messages": [{"time": days[1]}, {"time": days[0]}, {"time": "bad"}, {"time": days[2], "notice": True}]}
		self.assertEqual(similar.last_update(thread), timefmt.parse_local(days[1]))

	def test_similar_named_entry_outside_the_limit(self):
		shown, _ = self.age_lists({9001: 30, 9002: 0, 9003: 29}, named=((9001, 9002),))
		self.assertEqual(shown(9001), [9003])

	def test_similar_minimum_score(self):
		def close(a, b):
			return {(9001, 9002): 0.72495, (9001, 9003): 0.725}.get((min(a, b), max(a, b)), 0.0)
		texts = {9001: (0, "alpha"), 9002: (0, "bravo"), 9003: (0, "delta")}
		shown, _ = self.age_lists(texts, meaning=close)
		self.assertEqual(shown(9001), [9003])	# just below is left out, exactly the minimum is not
		self.assertEqual(shown(9002), [])
		shown, _ = self.age_lists(texts, named=((9001, 9002),), meaning=close)
		self.assertEqual(shown(9001), [9002, 9003])
		shown, _ = self.age_lists({9001: (0, "harbour crane"), 9002: (0, "harbour telescope pier quay dock"), 9003: (0, "moon")})
		self.assertEqual(shown(9001), [9002])	# words alone: no minimum score

	def min_score_setting(self, value):
		"""Write questions.similar_min_score into the home's settings file; the file is put back after the test."""
		from smk.ledger import host
		from smk.project import settings
		path = host.up("P").config_paths(host.up("PROJECT"), host.up("KIT_DIR"))[-1]
		if path not in self.__dict__.setdefault("saved", set()):
			self.saved.add(path)
			with open(path, "rb") as f:
				self.addCleanup(Path(path).write_bytes, f.read())
		settings._WARNED.clear()
		config = host.up("P").json5_load(path)
		config["questions"] = {"similar_min_score": value}
		Path(path).write_text(json.dumps(config), encoding="utf-8")

	def scored_lists(self):
		"""Stored lists with embedding scores 0.7 (9002), 0.85 (9003) and 1.3 (9004) against 9001."""
		def close(a, b):
			return {9002: 0.65, 9003: 0.725, 9004: 0.95}.get(max(a, b), 0.0) if min(a, b) == 9001 else 0.0
		return self.age_lists({9001: (0, "alpha"), 9002: (0, "bravo"), 9003: (0, "delta"), 9004: (0, "gamma")}, meaning=close)[0]

	def test_similar_minimum_score_setting_applies_to_stored_lists(self):
		shown = self.scored_lists()
		self.assertEqual(shown(9001), [9004, 9003])	# default 0.85
		for value, expected in ((0.5, [9004, 9003, 9002]), (1.0, [9004]), (0, [9004, 9003, 9002]), (2, [])):
			self.min_score_setting(value)
			self.assertEqual(shown(9001), expected, value)

	def test_similar_minimum_score_setting_wrong_value(self):
		shown = self.scored_lists()
		for value in ("high", -1, True, float("nan")):
			self.min_score_setting(value)
			with contextlib.redirect_stderr(io.StringIO()) as err:
				self.assertEqual(shown(9001), [9004, 9003], value)
			self.assertIn("questions.similar_min_score: expected a number of 0 or more; the default applies", err.getvalue())

	def test_similar_word_entry_survives_many_low_scores(self):
		specs = {9000 + i: (0, "word%d" % i) for i in range(1, 13)}
		specs.update({9001: (0, "harbour crane"), 9020: (0, "harbour telescope pier quay dock"), 9030: (0, "moon")})
		def close(a, b):
			return None if 9020 in (a, b) else 0.6
		shown, _ = self.age_lists(specs, meaning=close, numbers={9001})
		self.assertEqual(shown(9001), [9020])	# twelve embedding pairs with higher, too low scores do not push it out

	def test_q_similar_says_when_an_entry_is_outside_the_limit(self):
		from smk.ledger import similar
		a, b = self.add("Gravel heap one"), self.add("Unrelated kettle")
		self.drain()
		real = similar.last_update
		with patch.object(similar, "last_update", side_effect=lambda t: 0.0 if t["title"] == "Unrelated kettle" else real(t)), \
		     contextlib.redirect_stdout(io.StringIO()) as out:
			similar.name(a, b, "one pile")
		self.assertIn("more than 7 days", out.getvalue())
		similar.name(a, b, "")


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])

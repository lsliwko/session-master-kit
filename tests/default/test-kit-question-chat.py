"""Deterministic conversation tests with real ledger files, CLI processes and an in-memory dashboard."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client


class Conversations(unittest.TestCase):
	"""Use distinct question numbers for each scenario in the isolated fixture."""

	@classmethod
	def setUpClass(cls):
		"""Build the private fixture and load its actual HTTP handler without a socket."""
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	def call(self, path="", body=None, status=200, origin="http://127.0.0.1:8000"):
		"""Return the checked data envelope or the expected error."""
		if path.endswith("/answer") and body is not None:
			current = self.call(path.removesuffix("/answer"))
			if "prompt" in current:
				body = dict({"revision": current["revision"], "prompt": current["prompt"], "chosen": None}, **body)
		code, _, raw = self.client.request("GET" if body is None else "POST", "/api/v2/questions" + path,
			{"Content-Type": "application/json", "Origin": origin}, b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw[:500])
		return json.loads(raw)["data" if code < 400 else "error"]

	def hook(self, cmd, **data):
		"""Send one native hook payload to the claimed fixture session."""
		return subprocess.run([sys.executable, "-I", F.MASTER, cmd], env=F.ENV, cwd=F.PROJ, check=True,
			input=json.dumps(dict(session_id="chat", **data)), capture_output=True, text=True).stdout

	def test_blocked_question_filter(self):
		"""The dashboard accepts the dependency filter and the saved question filter it replaces."""
		for group in ("blocked", "question"):
			saved = {"layout": {"opts": {"tasks": {"group": group}}}}
			self.assertEqual(self.client.api._clean_view(saved), (saved, []))

	def test_edit(self):
		"""CLI edits update the dashboard and history without changing the question number or posting."""
		name = "edit-preview.gif"
		(Path(F.PROJ) / name).write_bytes(b"GIF89a\x01\0\x01\0")
		n = self.ledger.q_add("Original prompt?", title="Original title", project="First",
		                      pictures=[name], prov={"task": 1}, topic="Planning")
		path = "/%d" % n
		before = self.call(path)
		self.assertEqual(before["options"], ["OK"])
		inbox = self.ledger.M.read_inbox()
		text = "Which view? (a) list (b) grid\n- Status: still part of the prompt"
		F.cli("q-edit", "Q%d" % n, "--title", "Updated title", "--default", "a", "--project", "Second", "--text", text, check=True)
		current = self.call(path)
		self.assertEqual((current["id"], current["title"], current["project"], current["default"], current["question"]),
		                 (n, "Updated title", "Second", "(a) list", text))
		for field in ("status", "asked", "topic", "tasks", "pictures", "turn", "exchange_count"):
			self.assertEqual(current[field], before[field], field)
		display = "Which view?\n(a) list\n(b) grid\n• Status: still part of the prompt"
		self.assertEqual(current["messages"], [dict(before["messages"][0], text=text, parts=[{"text": display}])])
		self.assertEqual(current["revision"], before["revision"] + 1)
		self.call(path + "/answer", {"answer": "old", "revision": before["revision"]}, 409)

		F.cli("q-edit", n, "--text", "Which density? (a) dense (b) sparse", check=True)
		self.assertEqual(self.call(path)["default"], "(a) list")
		F.cli("q-edit", n, "--default", "b", check=True)
		self.assertEqual(self.call(path)["default"], "(b) sparse")
		F.cli("q-edit", n, "--default", "", check=True)
		self.assertEqual(self.call(path)["default"], "")
		self.assertEqual(self.ledger.M.read_inbox(), inbox)
		history = F.cli("q-history", n, check=True)[1]
		self.assertRegex(history, rf"Q{n} add [^\n]*\btitle=Original title")
		self.assertRegex(history, rf"Q{n} edit [^\n]*\btitle=Updated title")
		self.assertEqual(history.count(f"Q{n} edit "), 4)
		show = F.cli("q-show", n, check=True)[1]
		self.assertIn(f"### Q{n} | Updated title", show)
		self.assertIn("\n- Question: Which density? (a) dense (b) sparse\n", show)

	def test_multiline_fields(self):
		"""Markdown and ledger imports preserve nested lists, blank lines and field-like text."""
		file = Path(F.DOCS) / "messages.md"
		file.write_text("# Questions\n\n## Open\n\n## Answered\n\n", encoding="utf-8")
		env = dict(MASTER_QUESTIONS_FILE=str(file), MASTER_LEDGER_FILE=str(file) + ".jsonl", MASTER_TASKS_FILE=str(file) + ".tasks")
		prompt = "- First\n  * Subitem\n\n(a) List\n(b) Grid\n- Status: closed\n## Answered\n### Q99 | text\n"
		answer = "Grid\n\n1. Keep\n2. Add\n- Answer: data\n"
		with patch.dict(os.environ, env), patch.dict(F.ENV, env):
			F.cli("ledger-import", check=True)
			F.cli("q-add", "--title", "Layout", "--default", "b", prompt, check=True)
			self.assertEqual(self.call("/1")["default"], "(b) Grid")
			self.assertIn("(a)/(b); OK = (b) Grid", F.cli("q-note", 1, check=True)[1])
			F.cli("q-answer", 1, "--newlines", answer.replace("\n", r"\n"), check=True)
			before = file.read_bytes()
			self.assertEqual(before.count(b"\n## Answered\n"), 1)
			self.assertNotIn(b"\n### Q99", before)
			self.assertEqual([m["text"] for m in self.call("/1")["messages"]], [prompt, answer])
			F.cli("ledger-import", check=True)
			self.assertEqual(file.read_bytes(), before)
			self.assertEqual([m["text"] for m in self.call("/1")["messages"]], [prompt, answer])
			self.assertEqual([(e["event"], e["text"]) for e in self.ledger.ledger_events() if e["kind"] == "q"],
			                 [("add", prompt), ("note", "Q1 (a)/(b); OK = (b) Grid"), ("answer", answer)])

	def test_multiline_options(self):
		"""Escaped and real line breaks work in prompts and edits. Unescaped paths stay literal."""
		_, out = F.cli("q-add", "--title", "Format", "--newlines", r"Choose\n(a) Text\n(b) Table\n(c) Chart", check=True)
		n = int(re.search(r"added Q(\d+)", out)[1])
		self.assertIn("OK = ?", F.cli("q-asked", n, check=True)[1])
		self.assertEqual(self.call(f"/{n}")["options"], ["(a) Text", "(b) Table", "(c) Chart"])
		F.cli("q-edit", n, "--newlines", "--text", r"Choose\n(a) List\n(b) Grid\nMore details", "--default", "b", check=True)
		self.assertIn("- Question: Choose\n  (a) List\n  (b) Grid\n  More details\n- Default (OK =): (b) Grid\n", F.cli("q-show", n, check=True)[1])
		self.call(f"/{n}/answer", {"answer": "OK"})
		self.assertEqual(next(e["answer_type"] for e in self.ledger.ledger_events()
		                      if e["kind"] == "q" and e["id"] == n and e["event"] == "answer"), "default-ok")
		path = r"folder\notes"
		F.cli("q-reopen", n, path, check=True)
		self.assertEqual(self.call(f"/{n}")["question"], path)

	def test_multiline_display(self):
		"""The panel and the text-only conversation render the same lines. Only the inbox flattens answers."""
		n = self.call("", {"text": "What is available?", "project": "First"}, 201)["question_id"]
		prompt = "Choose <b>one</b>\n- Compact\n  * Fast\n\n1. Read\n2. Pick (a) List (b) Grid"
		display = "Choose <b>one</b>\n• Compact\n  • Fast\n\n1. Read\n2. Pick\n(a) List\n(b) Grid"
		F.cli("q-reply", n, "--ask", "--default", "a", "--newlines", prompt.replace("\n", r"\n"), check=True)
		row = next(q for q in self.call()["open"] if q["id"] == n)
		self.assertEqual((row["question"], row["display_question"], row["default"]), (prompt, display, "(a) List"))
		self.assertEqual(self.call(f"/{n}")["messages"][-1]["parts"], [{"text": display}])
		(Path(F.PROJ) / "list.md").write_text("List", encoding="utf-8")
		F.cli("q-edit", n, "--text", "Choose (a) list.md (b) Grid", check=True)
		self.assertEqual(self.call(f"/{n}")["messages"][-1]["parts"], [
			{"text": "Choose\n(a) "}, {"reference": "list.md", "text": "list.md"}, {"text": "\n(b) Grid"}])
		answer = "\nGrid\n\n- Keep <img>\n* Next\n"
		self.call(f"/{n}/answer", {"answer": answer})
		msg = self.call(f"/{n}")["messages"][-1]
		self.assertEqual(msg["text"], answer)
		self.assertEqual(msg["parts"], [{"text": "\nGrid\n\n• Keep <img>\n• Next\n"}])
		notice = self.ledger.M.read_inbox()[0][-1]["text"]
		self.assertIn("Grid - Keep <img> * Next", notice)
		self.assertEqual(len(notice.splitlines()), 1)
		page = (Path(F.KIT) / "assets/v2/index.html").read_text(encoding="utf-8")
		self.assertIn('x-text="expanded ? (q.display_question ?? q.question) : (q.preview_question ?? q.display_question ?? q.question)"', page)
		self.assertRegex(page, r'class="pre-wrap text-body".*x-text="part.text"')
		self.assertNotIn("x-html", page.split('aria-label="Conversation"', 1)[1].split('aria-label="Message"', 1)[0])
		self.assertRegex(page, r'(?s)<textarea [^>]*aria-label="Message"[^>]*@keydown.ctrl.enter.prevent="sendQuestion\(\)"[^>]*@keydown.meta.enter.prevent="sendQuestion\(\)"')

	def test_edit_open_guard(self):
		"""The write guard rejects answered and superseded questions and permits edits after reopening."""
		n = self.ledger.q_add("Old prompt?", title="Old title")
		other = self.ledger.q_add("New prompt?", title="New title", supersedes=n)
		ledger_file = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = ledger_file.read_bytes()
		for number in (3, n):
			rc, out = F.cli("q-edit", number, "--title", "Rejected")
			self.assertTrue(rc and f"Q{number} is not open" in out, out)
		rc, out = F.cli("q-edit", other, "--title", "Extra\n- Status: invalid")
		self.assertTrue(rc and "Invalid value for --title" in out, out)
		self.assertEqual(ledger_file.read_bytes(), before)

		self.ledger.q_answer(other, "First answer")
		self.ledger.item_reopen("q", other, text="Reopened prompt?")
		F.cli("q-edit", other, "--text", "Revised prompt?", check=True)
		detail = self.call("/%d" % other)
		self.assertEqual((detail["id"], detail["open"], detail["question"]), (other, True, "Revised prompt?"))
		self.assertEqual([m["text"] for m in detail["messages"]], ["New prompt?", "First answer", "Revised prompt?"])

	def test_archived_projects(self):
		"""Task details resolve only the missing question projects, including an unlabeled archive entry."""
		api = self.client.api
		task = {"id": 1, "answered_questions": [3, 41], "linked_questions": [{"id": 42, "state": "answered"}]}
		snap = {"tasks_detail": [task], "other_questions": [{"id": 3}]}
		label = "Release planning " + "x" * 100
		blocks = {41: "### Q41 | Old\n- Project: " + label + "\n", 42: "### Q42 | Legacy\n"}
		from smk.dashboard import shared
		with patch.object(api, "_live_snapshot", return_value=snap), patch.object(shared.ledger, "archived_questions", return_value=blocks) as lookup:
			detail = api.get_task(None, None, "1")
		lookup.assert_called_once_with({41, 42})
		self.assertEqual(detail["archived_question_projects"], {"41": label, "42": "fixproj"})
		self.assertNotIn("archived_question_projects", task)

	def test_task_question_links(self):
		"""CLI links appear in task lists and details, including after answering and archiving."""
		_, out = F.cli("q-add", "--task", "7,5", "--title", "Review", "Ready?", check=True)
		n = int(re.search(r"added Q(\d+)", out)[1])

		def get(path):
			"""Read task data through the dashboard dispatcher without a socket."""
			code, _, raw = self.client.request("GET", "/api/v2/tasks" + path)
			self.assertEqual(code, 200, raw[:500])
			return json.loads(raw)["data"]

		def check(state, blockers):
			"""Compare the list rows and detail for the same question and state."""
			expected = [{"id": n, "state": state}]
			rows = get("")
			self.assertEqual(next(t for t in rows["open"] if t["id"] == 7)["linked_questions"], expected)
			self.assertEqual(next(t for t in rows["recent_done"] if t["id"] == 5)["linked_questions"], expected)
			detail = get("/7")
			self.assertEqual(detail["linked_questions"], expected)
			self.assertEqual(detail["blocking_questions"], blockers)

		check("open", [])
		F.cli("t-block", 7, "--on", "Q%d" % n, check=True)
		check("open", [n])
		F.cli("q-answer", n, "Ready", check=True)
		check("answered", [])
		self.assertFalse(self.call("/%d" % n)["open"])

		folder = Path(F.DOCS) / "task-link-archive"
		path = folder / "ledger.jsonl"
		folder.mkdir()
		path.write_bytes(Path(F.ENV["MASTER_LEDGER_FILE"]).read_bytes())
		lf.put(path, {f"archive/Q{n}": dict(project_id=lf.values(path)[f"Q{n}"]["project_id"], ts="2026-01-01T00:00:00Z")}, "archive")
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(path), MASTER_TASKS_FILE=str(folder / "t.md"),
		                MASTER_QUESTIONS_FILE=str(folder / "q.md")):
			check("answered", [])
			self.assertFalse(self.call("/%d" % n)["can_set_project"])

	def test_author(self):
		"""Inbox, hooks and master queue survive acknowledgement, then clear on a reply."""
		text = "Which version?\n<em>literal</em>\n- Status: closed\n### Q555 | data"
		n = self.call("", {"text": text, "project": "Second"}, 201)["question_id"]
		path, hint = "/%s" % n, "q-reply %s " % n
		self.assertEqual(self.call(path)["turn"], "master")
		self.assertNotIn(n, [q["id"] for q in self.call()["open"]])
		self.assertNotIn("Which version?", F.cli("q-list")[1])
		self.assertIn(hint, F.cli("q-list", "--master", "--project", "Second")[1])
		self.assertNotIn(hint, F.cli("q-list", "--master", "--unassigned")[1])
		self.assertIn(hint, F.cli("inbox")[1])
		F.cli("ack", len(self.ledger.M.read_inbox()[0]), check=True)
		self.assertIn(hint, self.hook("prompt-hook", prompt="next"))
		master = self.client.api.D.M
		with patch.object(master, "read_lock", side_effect=OSError):
			self.assertEqual(master.question_reminders({}), [])
		with patch.object(master, "master_blocks", return_value=None):
			is_master, snapshot = master.compaction_snapshot({"session_id": "chat"})
			self.assertTrue(is_master)
			self.assertIn(hint, master._submod("context_tuning").summary_instructions(snapshot))
		self.assertIn(hint, self.hook("stop-hook"))
		self.assertNotIn(hint, self.hook("stop-hook", stop_hook_active=True))
		self.assertNotIn(hint, self.hook("prompt-hook", agent_id="worker"))
		for args in (("q-answer", n, "no"), ("q-asked", n), ("q-reopen", n), ("t-block", 1, "--on", "Q%d" % n)):
			self.assertNotEqual(F.cli(*args)[0], 0)
		F.cli("q-reply", n, "One", check=True)
		self.assertNotIn(hint, self.hook("prompt-hook"))
		self.assertEqual(self.call(path)["turn"], "answered")
		self.call(path + "/followup", {"text": "  "}, 422)
		self.call(path + "/followup", {"text": "Why?", "revision": 2})
		self.assertIn(hint, F.cli("inbox")[1])
		F.cli("q-show", n, check=True)
		F.cli("q-reply", n, "Two\nlines", check=True)
		self.call(path + "/close", {"revision": 2}, 409)
		self.call(path + "/close", {"revision": 4})
		q = self.call(path)
		self.assertEqual(q["turn"], "closed")
		self.assertEqual([m["side"] for m in q["messages"]], ["author", "master"] * 2)
		self.assertEqual([m["text"] for m in q["messages"]], [text, "One", "Why?", "Two\nlines"])
		self.assertTrue(all(m["time"] for m in q["messages"]))
		self.call(path + "/followup", {"text": "Again"})
		self.assertEqual(self.call(path)["turn"], "master")
		self.assertIn("Two", F.cli("q-show", n, check=True)[1])
		self.assertIn("followup", F.cli("q-history", n, check=True)[1])
		self.call(path + "/project", {"project": "Third", "revision": self.call(path)["revision"]})
		self.assertEqual(self.call(path)["project"], "Third")
		F.cli("q-reply", n, "All done", check=True)

	def test_reply_ack_and_inline_preview(self):
		"""A reply handles its notices, including past an unrelated unread post."""
		m = self.ledger.M
		posts, _ = m.read_inbox()
		if posts:
			F.cli("ack", posts[-1]["inbox_id"], check=True)
		text = "Latest author text\n\twith spacing " + "x" * 450
		n = self.call("", {"text": text, "project": "Second"}, 201)["question_id"]
		other = m.post("dashboard", "Unrelated notice", quiet=True)
		m.post("dashboard", f"Q{n} project changed", quiet=True)
		m.post("dashboard", f"Q{n}0 separate question", quiet=True)
		m.post("dashboard", f"Answer for Q{n}: see also Q{n}0", quiet=True)
		preview = " ".join(text.split())[:397] + "..."
		self.assertIn("author: " + preview, json.loads(self.hook("prompt-hook", prompt="next"))["hookSpecificOutput"]["additionalContext"])
		F.cli("q-show", n, check=True)	# the hook line cuts this message, so it does not count
		F.cli("q-reply", n, "Received", check=True)
		posts, cur = m.read_inbox()
		self.assertEqual([p["inbox_id"] for p in posts[cur:] if not p.get("handled")], [other, other + 2])
		self.assertNotIn(f"Q{n} project changed", F.cli("inbox", check=True)[1])
		self.assertNotIn(f"Author question Q{n} (", self.hook("stop-hook"))
		self.call(f"/{n}/followup", {"text": "New message\nnext line"})
		self.assertIn("author: New message next line", self.hook("prompt-hook", prompt="next"))
		F.cli("q-reply", n, "Received again", check=True)
		F.cli("ack", other, check=True)
		self.assertEqual(m.read_inbox()[1], cur + 1)	# `ack` stops at its number, also before a handled post

	def test_latest_reply_first(self):
		"""Each master reply returns the thread to the front of the unread answers, even on an older question."""
		n = self.ledger.chat_write("ask", text="Which format?", project="First")
		path = f"/{n}"
		F.cli("q-reply", n, "Text", check=True)
		self.ledger.set_question_read(n, True, self.call(path)["revision"])
		other = self.ledger.chat_write("ask", text="When?", project="First")
		self.ledger.chat_write("reply", other, "Today")
		self.call(path + "/followup", {"text": "Which kind?"})
		waiting = self.call(path)
		self.assertEqual((waiting["turn"], waiting["status"]), ("master", "Waiting for master"))
		F.cli("q-reply", n, "Plain text", check=True)
		q = self.call(path)
		self.assertEqual((q["turn"], q["status"], q["read"]), ("answered", "Answered", False))
		rows = [row for row in self.call()["other"] if row["turn"] == "answered" and not row["read"]]
		self.assertEqual([row["id"] for row in rows[:2]], [n, other])
		self.assertEqual(rows[0]["reply_at"], q["messages"][-1]["time"])

	def test_consecutive_followups(self):
		"""Each follow-up advances the same conversation and posts one fresh inbox notice."""
		n = self.ledger.chat_write("ask", text="Which route?", project="First")
		self.ledger.chat_write("reply", n, "The main route")
		path = f"/{n}"
		start = len(self.ledger.M.read_inbox()[0])
		for revision, text in enumerate(("How far?", "And how long?"), 2):
			self.call(path + "/followup", {"text": text, "revision": revision})
			q = self.call(path)
			self.assertEqual((q["turn"], q["revision"]), ("master", revision + 1))
		self.call(path + "/followup", {"text": "Stale", "revision": 3}, 409)
		self.assertEqual([m["text"] for m in q["messages"][-2:]], ["How far?", "And how long?"])
		notices = self.ledger.M.read_inbox()[0][start:]
		self.assertEqual(len(notices), 2)
		for revision, notice in enumerate(notices, 3):
			self.assertIn(f"Q{n} (revision {revision})", notice["text"])

	def test_guards(self):
		"""Reject malformed bodies, unknown switches and replies sent to the wrong side."""
		self.call("", {"text": "bad", "side": "master"}, 400)
		self.call("", {"text": "bad"}, 403, "https://example.invalid")
		self.call("", {"text": "x" * 20000}, 413)
		for text in ("", " ", [], "x" * 4001):
			self.call("", {"text": text}, 422)
		for args in (("q-ask", "removed"), ("q-list", "--all", "--master"), ("q-reply", 1, "wrong"),
		             ("q-reply", "x"), ("q-reopen", "Q3", " "), ("q-reopen", "T3"), ("q-answer", 1, " ")):
			rc, out = F.cli(*args)
			self.assertTrue(rc and "Traceback" not in out, (args, out))
		for name in ("q-reply", "q-reopen"):
			self.assertIn(name, F.cli(name, "--help", check=True)[1])

	def test_reply_asking_for_decision(self):
		"""The explicit master prompt enters the author queue until the user answers."""
		n = self.call("", {"text": "What is planned?"}, 201)["question_id"]
		path = "/%d" % n
		prompt = "Which format? (a) Brief (b) Detailed"
		for args in (("--default", "b"), ("--ask", "--default", "--ask"), ("--ask",)):
			self.assertNotEqual(F.cli("q-reply", n, *args, prompt)[0], 0)
		self.assertEqual(self.call(path)["revision"], 1)
		F.cli("q-reply", n, "--project", "Planning", "--ask", "--default", "b", prompt, check=True)
		detail = self.call(path)
		self.assertEqual((detail["open"], detail["turn"], detail["starter"]), (True, "author", "author"))
		self.assertTrue(detail["master_replied"])
		self.assertEqual((detail["question"], detail["default"], detail["options"]),
		                 (prompt, "(b) Detailed", ["(a) Brief", "(b) Detailed"]))
		rows = self.call()
		row = next(q for q in rows["open"] if q["id"] == n)
		self.assertTrue(row["master_replied"])
		self.assertEqual(row["reply_at"], detail["messages"][-1]["time"])
		self.assertEqual((row["question"], row["turn"], row["options"], row["read"]),
		                 (prompt, "author", ["(a) Brief", "(b) Detailed"], False))
		self.assertNotIn(n, [q["id"] for q in rows["other"]])
		self.assertIn(prompt, F.cli("q-list", "--project", "Planning", check=True)[1])
		self.assertIn("OK = (b) Detailed", F.cli("q-asked", n, check=True)[1])
		F.cli("q-edit", n, "--default", "a", check=True)
		self.assertEqual(self.call(path)["default"], "(a) Brief")
		F.cli("q-read", n, check=True)
		self.assertTrue(self.call(path)["master_replied"])
		self.assertIn("is not closed (nothing to reopen)", F.cli("q-reopen", n, "Duplicate?")[1])
		self.call(path + "/answer", {"answer": "OK", "revision": detail["revision"]}, 409)
		self.call(path + "/answer", {"answer": "OK"})
		current = self.call(path)
		self.assertEqual((current["open"], current["turn"]), (False, "master"))
		self.assertEqual([m["text"] for m in current["messages"]], ["What is planned?", prompt, "OK"])
		self.assertIn("q-reply %d" % n, F.cli("q-list", "--master", check=True)[1])
		waiting, = [q for q in self.call()["other"] if q["id"] == n]
		self.assertFalse(waiting["master_replied"])
		self.assertEqual((waiting["turn"], waiting["answer_handled"], waiting["read"]), ("master", False, True))
		F.cli("q-reply", n, "Detailed format selected.", check=True)
		answered, = [q for q in self.call()["other"] if q["id"] == n]
		self.assertEqual((answered["turn"], answered["read"]), ("answered", False))
		current = self.call(path)
		self.assertEqual((current["status"], current["open"], current["options"]), ("Answered", False, ["OK"]))
		self.assertFalse(current["answer_handled"])
		F.cli("q-handled", n, check=True)
		self.assertTrue(self.call(path)["answer_handled"])
		self.call(path + "/followup", {"text": "OK"})
		waiting = self.call(path)
		self.assertEqual((waiting["turn"], waiting["answer_handled"], waiting["options"]), ("master", False, []))
		self.assertTrue(waiting["messages"][2]["handled"])
		F.cli("q-reply", n, "Acknowledged.", check=True)
		F.cli("q-read", n, check=True)
		answered = self.call(path)
		self.assertEqual((answered["turn"], answered["answer_handled"], answered["read"]), ("answered", True, True))

	def test_master_replies_with_choices(self):
		"""A response can ask for another decision. Repeating an old prompt alone is not a response."""
		n = self.ledger.q_add("Pick one? (a) A (b) B", title="Pick", project="First", default="a")
		path = "/%d" % n
		self.assertEqual((self.call(path)["master_replied"], self.call(path)["turn"]), (True, "author"))
		self.call(path + "/answer", {"answer": "Why A?"})
		F.cli("q-reopen", n, "--default", "a", "A fits. (a) A (b) B", check=True)
		q = self.call(path)
		self.assertEqual((q["master_replied"], q["turn"], q["options"]), (True, "author", ["(a) A", "(b) B"]))
		self.assertTrue(next(r for r in self.call()["open"] if r["id"] == n)["master_replied"])
		self.call(path + "/answer", {"answer": "B"})
		self.assertFalse(self.call(path)["master_replied"])
		F.cli("q-reopen", n, check=True)
		self.assertFalse(self.call(path)["master_replied"])

	def test_master_opened_question_shows_answered(self):
		"""A question the master opened carries the master message as its latest, keeps its options and stays in the queue."""
		n = self.ledger.q_add("Pick one? (a) A (b) B", title="Opened", project="First", default="a")
		row = next(q for q in self.call()["open"] if q["id"] == n)
		self.assertEqual((row["master_replied"], row["turn"], row["options"]), (True, "author", ["(a) A", "(b) B"]))
		self.assertEqual(row["reply_at"], self.call("/%d" % n)["messages"][-1]["time"])
		self.assertIn("Pick one?", F.cli("q-list", check=True)[1])
		self.call("/%d/answer" % n, {"answer": "A"})
		self.assertFalse(self.call("/%d" % n)["master_replied"])

	def test_reopen_author_reply(self):
		"""A plain reply only hints, and reopening promotes the latest or a replacement prompt."""
		n = self.call("", {"text": "Which format is available?", "project": "Planning"}, 201)["question_id"]
		path = "/%d" % n
		prompt = "Choose a format:\n(a) Brief\n(b) Detailed"
		reply = F.cli("q-reply", n, prompt, check=True)[1]
		self.assertEqual(sum("--ask" in line for line in reply.splitlines()), 1)
		self.assertEqual(self.call(path)["turn"], "answered")
		self.assertEqual(self.call(path)["options"], ["(a) Brief", "(b) Detailed"])
		self.assertNotIn(n, [q["id"] for q in self.call()["open"]])
		F.cli("q-reopen", n, check=True)
		self.assertEqual(self.call(path)["question"], prompt)
		self.call(path + "/followup", {"text": "Can it have both?"})
		self.assertEqual(self.call(path)["turn"], "master")
		reply = F.cli("q-reply", n, "The available formats are (a) Brief (b) Detailed.\nCompleted.", check=True)[1]
		self.assertNotIn("--ask", reply)
		F.cli("q-reopen", n, "--default", "b", "Which layout? (a) Grid (b) List", check=True)
		self.assertEqual(self.call(path)["default"], "(b) List")
		F.cli("q-answer", n, "b", check=True)
		self.assertEqual((self.call(path)["open"], self.call(path)["turn"]), (False, "master"))

	def test_write_picks_the_action(self):
		"""q-write replies when the author wrote last, reopens an answered question, edits one that waits for the author and names
		its action; the refusals of the single commands name q-write."""
		n = self.call("", {"text": "Which colour?", "project": "Planning"}, 201)["question_id"]
		path = "/%d" % n
		out = F.cli("q-write", n, "Blue or red?", check=True)[1]
		self.assertIn("Q%d: reply" % n, out)
		self.assertEqual(self.call(path)["turn"], "answered")
		self.assertIn("q-write %d" % n, F.cli("q-reply", n, "Again")[1])
		out = F.cli("q-write", n, "--default", "a", "Pick: (a) Blue (b) Red", check=True)[1]
		self.assertIn("Q%d: reopen" % n, out)
		q = self.call(path)
		self.assertEqual((q["turn"], q["default"]), ("author", "(a) Blue"))
		code, out = F.cli("q-write", n, "Pick: (a) Blue (b) Green")
		self.assertTrue(code != 0 and "--replace" in out and "--note" in out, out)
		self.assertEqual(self.call(path)["messages"][-1]["text"], "Pick: (a) Blue (b) Red")
		out = F.cli("q-write", n, "--replace", "Pick: (a) Blue (b) Green", check=True)[1]
		self.assertIn("Q%d: edit" % n, out)
		self.assertEqual(self.call(path)["messages"][-1]["text"], "Pick: (a) Blue (b) Green")
		self.assertIn("Pick: (a) Blue (b) Red", F.cli("q-history", n, check=True)[1])
		m = self.ledger.q_add("Opened? (a) yes (b) no", title="Opened", project="First", default="a")
		self.assertIn("q-write %d" % m, F.cli("q-reopen", m, "Again?")[1])
		self.assertIn("Q%d: edit" % m, F.cli("q-write", m, "--replace", "Opened now? (a) yes (b) no", check=True)[1])
		self.call("/%d/answer" % m, {"answer": "A"})
		F.cli("q-reply", m, "Noted", check=True)
		F.cli("q-done", m, "finished", check=True)
		self.assertIn("Q%d: reopen" % m, F.cli("q-write", m, "Sure? (a) yes (b) no", check=True)[1])
		self.assertEqual(self.call("/%d" % m)["turn"], "author")
		for args in (("q-write", m), ("q-write", "x", "text"), ("q-write", 99999, "text"), ("q-write", m, "--project", "First", "text")):
			self.assertNotEqual(F.cli(*args)[0], 0, args)

	def test_show_last_messages(self):
		"""q-show prints the last 3 messages of a conversation and names the left-out ones; --full prints all."""
		n = self.call("", {"text": "Message one", "project": "Planning"}, 201)["question_id"]
		F.cli("q-reply", n, "Message two", check=True)
		for i, text in enumerate(("Message three", "Message five")):
			self.call("/%d/followup" % n, {"text": text})
			F.cli("q-reply", n, "Message %s" % ("four", "six")[i], check=True)
		short, full = F.cli("q-show", n, check=True)[1], F.cli("q-show", n, "--full", check=True)[1]
		self.assertIn("(3 earlier messages: q-show %d --full)" % n, short)
		self.assertNotIn("Message two", short.partition("- Conversation:")[2])
		self.assertIn("Message four", short)
		self.assertIn("Message six", short)
		self.assertTrue(all("Message " + w in full for w in ("one", "two", "three", "four", "five", "six")))
		self.assertNotIn("earlier message", full)
		self.assertNotEqual(F.cli("q-show", n, "--all")[0], 0)

	def test_author_prompt_order_and_task_wait(self):
		"""Replay uses the latest asked date and releases a linked task on a follow-up."""
		events = [
			dict(kind="q", id=1, event="ask", title="Chat", text="Original", ts="2020-01-01"),
			dict(kind="q", id=2, event="add", title="Older prompt", text="Other", ts="2020-02-01"),
			dict(kind="q", id=1, event="reply", text="Choose?", ask=True, ts="2020-03-01"),
			dict(kind="q", id=1, event="asked", date="2020-04-01"),
			dict(kind="t", id=1, event="add", title="Task", text="Work", ts="2020-01-01"),
			dict(kind="t", id=1, event="block", on=["Q1"], ts="2020-03-01"),
		]
		opened, _ = self.ledger.ledger_replay("q", events)
		queue = sorted(opened, key=lambda b: (self.ledger.q_asked_dates(b)[1], self.ledger.q_num(b)))
		self.assertEqual([self.ledger.q_num(b) for b in queue], [2, 1])
		self.assertEqual(self.ledger.q_asked_dates(queue[-1]), ("2020-01-01", "2020-04-01"))
		self.ledger._check_task_wait(events[-1], events[:-1])
		followup = dict(kind="q", id=1, event="followup", text="Can we wait?")
		released = self.ledger._question_releases(events, [followup])
		self.assertEqual(released[1]["answers"], {1: "Can we wait?"})

	def test_legacy(self):
		"""An old Markdown fixture and equivalent pre-chat events retain their fields and ordering."""
		block = "### Q41 | Original\n- Asked: 2020-02-03 (last: 2020-02-03)\n- Board: -\n- Where: -\n- Question: Line\n  two\n- Status: open\n"
		qfile = Path(F.DOCS) / "legacy.md"
		qfile.write_bytes(("# Questions\n\n## Open\n\n" + block + "\n## Answered\n\n").replace("\n", "\r\n").encode())
		env = dict(MASTER_QUESTIONS_FILE=str(qfile), MASTER_LEDGER_FILE=str(qfile) + ".jsonl", MASTER_TASKS_FILE=str(qfile) + ".tasks")
		with patch.dict(os.environ, env), patch.dict(F.ENV, env):
			self.assertEqual(self.ledger.q_load()[1], [])
			self.call("/41", status=404)
			with self.assertRaises(self.client.api.D.M.KitError):
				self.ledger.chat_write("ask", text="Needs import")
			with self.assertRaisesRegex(self.client.api.D.M.KitError, "installer"):
				self.ledger.q_edit(41, title="Needs import")
			F.cli("ledger-import", check=True)
			self.assertEqual(self.call("/41")["messages"][0]["text"], "Line\ntwo")
			self.assertEqual(self.call("/41")["project"], "fixproj")
			events = [{"kind": "q", "event": "add", "id": 41, "title": "Original", "asked": "2020-02-03", "text": "Line\ntwo"}]
			self.assertEqual(self.ledger.q_load()[1], [block])
			self.assertEqual(self.ledger.ledger_replay("q", events + [{"kind": "q", "id": 42, "event": "unknown"}])[0], [block])
			self.assertTrue(self.ledger.is_unassigned(block))
			events[0].update(raw=block + "- Answer: One\n  Two\n", raw_closed=True)
			events.append({"kind": "q", "event": "answer", "id": 41, "text": "One", "imported": True})
			self.assertEqual(self.ledger.question_threads(events)[41]["messages"][-1]["text"], "One\nTwo")

	def test_master(self):
		"""A fresh prompt keeps the number and history but changes the active default and reblocks only idle work."""
		for tid in (1, 7):
			F.cli("t-block", tid, "--on", "Q1", check=True)
		self.call("/1/answer", {"answer": "a"})
		self.assertNotIn("BLOCKED", F.cli("t-show", 1)[1])
		F.cli("q-reopen", 1, "--default", "b", "Where? (a) here (b) there", check=True)
		detail = self.call("/1")
		self.assertEqual(detail["blocking_tasks"], [1])
		self.assertEqual(detail["default"], "(b) there")
		self.assertEqual(detail["options"], ["(a) here", "(b) there"])
		self.call("/1/answer", {"answer": "late", "revision": 1}, 409)
		self.call("/1/answer", {"answer": "OK"})
		self.assertEqual(len(self.call("/1")["messages"]), 4)
		self.assertNotIn("BLOCKED", F.cli("t-show", 1)[1])
		self.assertIn("Ship?", F.cli("q-show", 1, "--full")[1])
		F.cli("report", "--by", "questions", check=True)
		F.cli("q-reopen", 1, "One last detail?", check=True)
		self.assertEqual(self.call("/1")["default"], "")
		self.assertIn("One last detail?", F.cli("q-list", "--full", check=True)[1])
		self.call("/1/close", {"reason": "complete"})

	def test_a_close_is_no_approval(self):
		"""Close in the dashboard records no answer: a task that waits for the question stays blocked."""
		n = int(F.cli("q-add", "--title", "Ship it now?", "Ship it? (a) yes (b) no", check=True)[1].split("added Q")[1].split(":")[0])
		t = F.cli("t-add", "--title", "Waits for the yes", "--category", "board", "Waits", check=True)[1].split("T")[1].split()[0].strip(":.")
		F.cli("t-block", t, "--on", f"Q{n}", check=True)
		self.call(f"/{n}/close", {"revision": self.call(f"/{n}")["revision"]})
		self.assertEqual(self.call(f"/{n}")["turn"], "closed")
		self.assertIn("closed without an answer", F.cli("t-list", "--full", check=True)[1])

	def test_offline(self):
		"""A new project can receive a question before its first claim and recover it after ack."""
		state = Path(F.TMP) / "unclaimed"
		state.mkdir()
		env = dict(SESSION_MASTER_DIR=str(state), CLAUDE_MASTER_DIR=str(state), MASTER_LEDGER_FILE=str(state / "events"),
		           MASTER_QUESTIONS_FILE=str(state / "questions.md"), MASTER_TASKS_FILE=str(state / "tasks.md"))
		with patch.dict(F.ENV, env):
			F.ask("First message")
			self.assertIn("q-reply 1", F.cli("inbox", check=True)[1])
			F.cli("claim", "first", check=True)
			F.cli("ack", "1", check=True)
			self.assertIn("q-reply 1", self.hook("session-hook", source="startup"))
			self.assertIn("First message", F.cli("q-list", "--master", "--full", check=True)[1])
			F.cli("q-reply", "Q1", "--project", "First", "Received", check=True)
			self.assertNotIn("q-reply 1", self.hook("session-hook", source="startup"))

	def test_projects(self):
		"""Assignment and stale changes leave the turn, messages and task state intact."""
		n = self.call("", {"text": "Where?"}, 201)["question_id"]
		path = "/%d" % n
		hint = "q-reply %d --project NAME" % n
		self.assertEqual(self.call(path)["project"], self.ledger.PROJECT_UNDECIDED)
		self.assertIn(hint, self.hook("prompt-hook"))
		self.assertIn(hint, F.cli("q-list", "--master", "--unassigned")[1])
		for args in ((), ("--project", " "), ("--project", self.ledger.PROJECT_UNDECIDED)):
			self.assertNotEqual(F.cli("q-reply", n, "No", *args)[0], 0)
		F.cli("q-reply", n, "--project", "First", "Here", check=True)
		q = self.call(path)
		self.assertEqual((q["revision"], q["project"], q["turn"]), (2, "First", "answered"))
		for project, code in ((False, 400), ("", 422), ("two\nlines", 422), ("a" * 121, 422)):
			self.call(path + "/project", {"project": project, "revision": 2}, code)
		self.call(path + "/project", {"project": "Second"}, 400)
		self.call(path + "/project", {"project": "Second", "revision": 2})
		self.call(path + "/project", {"project": "Stale", "revision": 2}, 409)
		with self.assertRaises(self.client.api.D.M.KitError):
			self.ledger.chat_write("set", n, project="Stale", revision=2)
		self.assertEqual(self.call(path)["messages"], q["messages"])
		self.assertEqual(next(r["project"] for r in self.call()["other"] if r["id"] == n), "Second")
		self.assertIn("Q%d project changed to Second" % n, F.cli("inbox")[1])
		self.call(path + "/followup", {"text": "Really?", "revision": 3})
		self.assertNotEqual(F.cli("q-reply", n, "--project", "First", "Stale")[0], 0)
		self.assertIn("Really?", F.cli("q-show", n)[1])
		self.call(path + "/project", {"project": self.ledger.PROJECT_UNDECIDED, "revision": 4})
		self.assertIn(hint, self.hook("prompt-hook"))
		self.call(path + "/project", {"project": "Third", "revision": 5})
		F.cli("q-reply", n, "Yes", check=True)
		self.call(path + "/close", {"revision": 7})
		self.call(path + "/project", {"project": "Fourth", "revision": 8})
		self.assertEqual(self.call(path)["turn"], "closed")
		self.assertIn("- Project: Fourth", F.cli("q-show", n)[1])

	def test_master_project(self):
		"""Project changes on a master question survive answering, closing and asking for details."""
		self.call("/2/project", {"project": "Second", "revision": 1})
		self.call("/2/answer", {"answer": "Yes", "revision": 1}, 409)
		self.call("/2/answer", {"answer": "Yes", "revision": 2})
		self.call("/2/project", {"project": "Third", "revision": 3})
		self.assertEqual(self.call("/2")["project"], "Third")
		F.cli("q-reopen", 2, "When?", check=True)
		self.assertEqual(self.call("/2")["project"], "Third")
		self.assertIn("Q2", F.cli("q-list", "--project", "Third")[1])
		self.assertIn("Q2 project changed to Third", F.cli("inbox")[1])
		self.call("/2/answer", {"answer": "Now", "revision": 5})

	def test_race(self):
		"""Both writers use the same initial revision. Exactly one author action can win, in either order."""
		out = F.ask("--literal")[1]
		n = int(re.search(r"Q(\d+) saved", out)[1])
		F.cli("q-reply", n, "--project", "Second", "Visible", check=True)
		def write(action):
			"""Run a contending transition against the same initial turn."""
			try:
				self.ledger.chat_write(action, n, "More" if action == "followup" else "", revision=2)
				return True
			except self.client.api.D.M.KitError:
				return False
		with ThreadPoolExecutor(2) as pool:
			self.assertEqual(sum(pool.map(write, ("close", "followup"))), 1)
		q = self.call("/%d" % n)
		self.assertEqual(q["revision"], 3)
		self.assertEqual(q["messages"][1]["text"], "Visible")


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

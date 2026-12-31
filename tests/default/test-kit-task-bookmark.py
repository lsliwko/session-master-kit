"""Socket-free checks of task bookmarks through the dashboard REST API and the ledger, before and after the archive."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client


class TaskBookmark(unittest.TestCase):
	"""One bookmark per task, shown on open, completed and archived tasks."""
	@classmethod
	def setUpClass(cls):
		"""Copy the kit into a fixture folder and open a client on it."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT, ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		(Path(F.KIT) / "session-master-config.json").write_text(json.dumps(dict(F.CONFIG, project_name="Fixture")), encoding="utf-8")
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	def request(self, path, body=None, status=200, method=None):
		"""Send a request to the dashboard API, assert the status and return the data or error payload."""
		code, _, raw = self.client.request(method or ("GET" if body is None else "PATCH"), "/api/v2" + path,
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
			b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw)
		return json.loads(raw)["data" if code < 400 else "error"]

	def add(self, title, event=None, project=None, **fields):
		"""Add a task, optionally moved to the stage of EVENT with FIELDS."""
		n = self.ledger.ledger_append([{"kind": "t", "id": 0, "event": "add", "added": "2026-01-01", "source": "test", "title": title, "text": title, **({"project": project} if project else {})}], new_kind="t")
		if event:
			self.ledger.ledger_append([{"kind": "t", "id": n, "event": event, "date": "2026-01-01", "text": "ok", **fields}])
		return n

	def answered_question(self, project=None):
		"""Add a question with a handled answer."""
		q = self.ledger.q_add("Proceed?", title="Question", project=project)
		self.ledger.ledger_append([{"kind": "q", "id": q, "event": "answer", "text": "Yes", "imported": True}])
		return q

	def own_ledger(self):
		"""Start this test with an empty ledger of its own: numbers from 1 and no older tasks."""
		path = Path(F.TMP) / self.id() / "ledger.jsonl"
		path.parent.mkdir()
		F.write_jsonl(str(path), [])
		self.enterContext(patch.dict(os.environ, MASTER_LEDGER_FILE=str(path), MASTER_QUESTIONS_FILE=str(path.parent / "questions.md"),
		                             MASTER_TASKS_FILE=str(path.parent / "tasks.md")))

	def rows(self, key):
		"""The listed tasks of KEY ("open" or "recent_done") by id, each listed once."""
		listed = self.request("/tasks")[key]
		rows = {t["id"]: t for t in listed}
		self.assertEqual(len(rows), len(listed))
		return rows

	def archive(self):
		"""Archive every closed item."""
		from smk.upkeep import archiver
		archiver.M = self.client.api.D.M
		return archiver._archive_ledger(None)["archived_items"]

	def mark(self, n, on=True, status=200):
		"""Set or remove one bookmark."""
		return self.request(f"/tasks/{n}/bookmark", {"bookmarked": on}, status)

	def test_bookmarks(self):
		"""Open, pre-release, old completed and archived tasks keep their bookmark."""
		plain, early = self.add("Open task"), self.add("Early task", "prerelease")
		old = self.add("Old task", "done", text="Finished in full", models=["model-a"], complexity="high", quality=4, confidence="high")
		later, gone = self.add("Later task", "done"), self.add("Never marked", "done")
		for i in range(51):
			self.add(f"Filler {i}", "done")
		for i in range(old):	# closed questions with the numbers of these tasks
			self.answered_question()
		self.assertNotIn(old, self.rows("recent_done"))
		self.assertEqual(self.rows("open")[plain]["bookmarked"], False)
		self.assertTrue(self.rows("open")[plain]["can_bookmark"])
		for bad in ({}, {"bookmarked": 1}, {"bookmarked": True, "x": 1}):
			self.request(f"/tasks/{plain}/bookmark", bad, 400)
		self.mark(999, status=404)
		with self.assertRaisesRegex(Exception, "T999 not found"):
			self.ledger.set_task_bookmark(999, True)
		with self.assertRaisesRegex(Exception, "Q999 not found"):
			self.ledger.set_question_bookmark(999, True)

		self.assertEqual(self.mark(early), {"task_id": early, "bookmarked": True})
		for view in ("?view=current", "?view=history"):
			self.assertEqual([self.request(f"/tasks/{n}{view}")["bookmarked"] for n in (early, plain)], [True, False], view)
		self.assertEqual(self.ledger.archived_task_events({early}), [])
		self.ledger.set_task_bookmark(old, True)
		self.mark(later)
		self.assertTrue(self.rows("open")[early]["bookmarked"])
		self.assertTrue(self.request(f"/tasks/{early}")["bookmarked"])
		before = self.rows("recent_done")
		self.assertEqual(list(before)[-2:], [later, old])
		listed = before[old]
		self.assertEqual((listed["bookmarked"], listed["can_bookmark"], listed["beyond_recent"], listed["models"], listed["quality"]),
		                 (True, True, True, ["model-a"], 4))
		self.assertNotIn("archived", listed)
		self.assertRegex(listed["times"]["completed"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
		questions = self.request("/questions")["other"]
		self.assertEqual([q["id"] for q in questions if q["id"] in (early, old)], [old, early])
		self.assertFalse(any(q["bookmarked"] for q in questions))

		self.assertGreater(self.archive(), 50)
		self.assertEqual({(ev["kind"], ev["id"]) for ev in self.ledger.archived_task_events({old, plain})}, {("t", old)})
		after = self.rows("recent_done")
		self.assertEqual(list(after), [later, old])
		for n in after:	# token usage, with the session that closed the task, is collected for unarchived tasks only
			self.assertEqual(after[n], dict(before[n], archived=True, completed_session=""))
		for view in ("", "?view=current", "?view=history"):
			task = self.request(f"/tasks/{old}{view}")
			self.assertEqual((task["bookmarked"], task["open"], task["actions"]), (True, False, []), view)
			self.assertEqual(task["times"]["completed"], listed["times"]["completed"], view)
			if view != "?view=current":	# the History of the dialog tells the work on the task, not the clicks on its star
				self.assertEqual([row["kind"] for row in task["trace"]["timeline"]], ["task add", "task done"], view)
			self.request(f"/tasks/{gone}{view}", status=404)
		self.request(f"/tasks/{old}/reopen", {}, 409, "POST")

		self.assertEqual(self.mark(old, False), {"task_id": old, "bookmarked": False})
		self.assertNotIn(old, self.rows("recent_done"))
		for view in ("", "?view=current", "?view=history"):	# the open dialog stays that of an archived task and can set the star again
			task = self.request(f"/tasks/{old}{view}")
			self.assertEqual((task["bookmarked"], task.get("archived"), task["actions"]), (False, True, []), view)
		self.mark(old)
		self.assertTrue(self.rows("recent_done")[old]["bookmarked"])
		self.assertTrue(self.rows("open")[early]["bookmarked"])

	def test_edit_version(self):
		"""The star changes nothing else in the dialog of an open task, so an edit that is open meanwhile can be saved."""
		n = self.add("Open with a question")
		q = self.ledger.ledger_append([{"kind": "q", "id": 0, "event": "add", "title": "Which one?", "text": "Which one?", "task": [n]}], new_kind="q")
		self.ledger.ledger_append([{"kind": "q", "id": q, "event": "answer", "text": "Yes", "imported": True}])
		self.archive()
		before = self.request(f"/tasks/{n}?view=current")
		self.assertTrue(before["edit_version"])
		self.mark(n)
		self.assertEqual(self.request(f"/tasks/{n}?view=current"), dict(before, bookmarked=True))

	def test_facts_once(self):
		"""The facts of the ledger are projected once after a write, however many archived tasks have a bookmark."""
		marked = [self.add("Archived", "done"), self.add("Archived too", "done")]
		for n in marked:
			self.mark(n)
		self.archive()
		self.mark(marked[0])	# written by another process
		from smk.dashboard import api_panels, tasks
		from smk.ledger import records
		for expected in (1, 0):
			with patch.object(records, "facts", wraps=records.facts) as facts:
				rows = tasks._collect_recent_done_tasks()
				self.assertLessEqual(set(marked), {t["id"] for t in rows})
				self.assertLessEqual(set(marked), set(api_panels._done_times(rows)))
				self.assertEqual(facts.call_count, expected)
		before = list(self.ledger.ledger_events(False))
		self.ledger.ledger_events(False).clear()	# each caller has its own list: a write adds its events to it before they are saved
		self.assertEqual(self.ledger.ledger_events(False), before)

	def test_first_bookmark_after_archive(self):
		"""A star clicked on a completed task still works when the task was archived meanwhile, and its project stays."""
		master = self.client.api.D.M
		folder = Path(F.TMP) / "third"
		(folder / "docs").mkdir(parents=True)
		config = dict(F.CONFIG, project_name="Fixture", projects={"third": {"name": "Third", "folder": str(folder)}})
		config_file = Path(F.KIT) / "session-master-config.json"
		saved = config_file.read_text(encoding="utf-8")
		self.addCleanup(config_file.write_text, saved, encoding="utf-8")
		config_file.write_text(json.dumps(config), encoding="utf-8")	# the writer is a process of its own
		with patch.object(master, "CONFIG", config), patch.object(master, "PROJECTS", master.P.project_registry(F.KIT, config)):
			n = self.add("Archived under the open page", "done", project="Third")
			self.assertTrue(self.rows("recent_done")[n]["can_bookmark"])
			self.archive()
			self.assertNotIn(n, self.rows("recent_done"))
			self.assertEqual(self.mark(n), {"task_id": n, "bookmarked": True})
			row = self.rows("recent_done")[n]
			self.assertEqual((row["bookmarked"], row["archived"], row["beyond_recent"], row["project_id"]), (True, True, True, "third"))
			from smk.ledger import places, revisions
			self.assertEqual(revisions.load(places.ledger_path()).values[f"T{n}/bookmark"]["project_id"], "third")
			self.mark(n + 1, status=404)

	def test_latest_fifty(self):
		"""Bookmarks among the latest 50 completed tasks are listed once; only older ones are marked as such."""
		self.own_ledger()
		done = list(range(52, 0, -1))
		for fields in ({"event": "add", "title": "Recent", "added": "2026-01-01", "source": "test"}, {"event": "done", "date": "2026-01-01"}):
			self.ledger.ledger_append([{"kind": "t", "id": n, "text": "ok", **fields} for n in done[::-1]])
		for i in (0, 49, 50):	# the newest one, the last of the latest 50, the first older one
			self.mark(done[i])
		listed = self.rows("recent_done")
		self.assertEqual(list(listed), done[:51])
		self.assertEqual([n for n in listed if listed[n]["bookmarked"]], [done[0], done[49], done[50]])
		self.assertEqual([n for n in listed if "beyond_recent" in listed[n]], [done[50]])
		for view in ("", "?view=current", "?view=history"):	# a mark of the list only
			self.assertNotIn("beyond_recent", self.request(f"/tasks/{done[50]}{view}"), view)

	def test_failed_saves(self):
		"""Each outcome of the writer names the task, or the question, and a saved bookmark is never reported as lost."""
		from smk.dashboard import actions_questions
		n, q = self.add("Saved with an error"), self.ledger.q_add("Proceed?", title="Question")
		run = subprocess.run
		outcomes = {
			"busy": lambda cmd, ticket, ref: subprocess.CompletedProcess(cmd, 1, "", f"{ticket}:busy\n"),
			"saved": lambda cmd, ticket, ref: subprocess.CompletedProcess(cmd, 1, "", f"{ticket}:{ref}\nView failed\n"),
			"stopped": lambda cmd, ticket, ref: subprocess.CompletedProcess(cmd, -9, "", f"{ticket}:{ref}\n"),
			"late": lambda cmd, ticket, ref: subprocess.TimeoutExpired(cmd, 20, stderr=f"{ticket}:{ref}\n".encode()),
			"unknown": lambda cmd, ticket, ref: subprocess.CompletedProcess(cmd, -9, "", ""),
			"no end": lambda cmd, ticket, ref: subprocess.TimeoutExpired(cmd, 20),
		}

		def send(outcome, path, ref, body, status, method="PATCH"):
			"""Answer one write with OUTCOME instead of starting the writer."""
			def writer(cmd, **kw):
				"""Leave other programs alone."""
				if "input" not in kw:
					return run(cmd, **kw)
				result = outcomes[outcome](cmd, json.loads(kw["input"])[0], ref)
				if isinstance(result, Exception):
					raise result
				return result
			with patch.object(actions_questions.subprocess, "run", writer), \
			     patch.object(actions_questions, "_run_writer", lambda argv, payload, env, ticket: writer(argv, input=payload)):
				return self.request(path, body, status, method)

		for path, ref, name in ((f"/tasks/{n}/bookmark", n, f"T{n}"), (f"/questions/{q}/bookmark", q, f"Q{q}")):
			key = "task_id" if name[0] == "T" else "question_id"
			for on in (True, False):
				body = {"bookmarked": on}
				self.assertEqual(send("busy", path, ref, body, 503),
				                 {"code": "busy", "message": f"{name} not saved. The writer is busy. Try again shortly."})
				for outcome in ("unknown", "no end"):
					self.assertEqual(send(outcome, path, ref, body, 503),
					                 {"code": "unavailable", "message": f"Save outcome unknown. Check {name} before sending again."})
				for outcome in ("saved", "stopped", "late"):
					self.assertEqual(send(outcome, path, ref, body, 200),
					                 {key: ref, "bookmarked": on, "message": f"{name} saved. View refresh or notification may be incomplete. Do not resend."})
		new = {"text": "Which one?", "project": "Fixture"}
		self.assertEqual(send("busy", "/questions", 1, new, 503, "POST")["message"], "Question not saved. The writer is busy. Try again shortly.")
		self.assertEqual(send("unknown", "/questions", 1, new, 503, "POST")["message"],
		                 "Save outcome unknown. Check the latest questions before sending again.")

	def test_locked_dashboard(self):
		"""A bookmark waits a limited time for another write of the dashboard and starts no writer after it."""
		n, api, lock = self.add("Waiting"), self.client.api, MagicMock()
		lock.acquire.return_value = False
		handle = api.handle
		with patch.object(api, "handle", lambda handler, method, ctx: handle(handler, method, dict(ctx, write_lock=lock))):
			self.assertEqual(self.mark(n, status=503), {"code": "busy", "message": "Not saved. The dashboard is busy. Try again shortly."})
		lock.acquire.assert_called_once_with(timeout=2)
		self.assertFalse(self.rows("open")[n]["bookmarked"])

	def test_other_project(self):
		"""The first bookmark of an archived task or question is recorded for the project of that item."""
		master = self.client.api.D.M
		from smk.ledger import places, revisions
		stored = lambda: revisions.load(places.ledger_path()).values
		folder = Path(F.TMP) / "second"
		(folder / "docs").mkdir(parents=True)
		config = dict(F.CONFIG, project_name="Fixture", projects={"second": {"name": "Second", "folder": str(folder)}})
		with patch.object(master, "CONFIG", config), patch.object(master, "PROJECTS", master.P.project_registry(F.KIT, config)):
			items = [("T", self.add("Task elsewhere", "done", project="Second"), self.ledger.set_task_bookmark, "second"),
			         ("T", self.add("Task here", "done"), self.ledger.set_task_bookmark, "home")]
			for project, key in (("Second", "second"), ("Fixture", "home")):
				items.append(("Q", self.answered_question(project), self.ledger.set_question_bookmark, key))
			self.archive()
			for kind, n, save, key in items:
				self.assertIn(f"archive/{kind}{n}", stored())
				save(n, True)
				self.assertEqual(stored()[f"{kind}{n}/bookmark"]["project_id"], key, f"{kind}{n}")
		q = self.answered_question("Elsewhere")	# with one project the label stays a label
		self.archive()
		self.ledger.set_question_bookmark(q, True)
		self.assertEqual(stored()[f"Q{q}/bookmark"]["project_id"], "home")

	def test_same_number(self):
		"""A question never stands for the task with its number, nor a task for the question: neither its existence nor its project."""
		self.own_ledger()
		master = self.client.api.D.M
		from smk.ledger import places, revisions
		folder = Path(F.TMP) / "fourth"
		(folder / "docs").mkdir(parents=True)
		config = dict(F.CONFIG, project_name="Fixture", projects={"fourth": {"name": "Fourth", "folder": str(folder)}})
		with patch.object(master, "CONFIG", config), patch.object(master, "PROJECTS", master.P.project_registry(F.KIT, config)):
			self.assertEqual([self.add("Archived 1", "done", project="Fourth"), self.add("Live 2")], [1, 2])
			self.assertEqual([self.ledger.q_add("Live 1?", title="Question"), self.answered_question("Fourth"), self.ledger.q_add("Live 3?", title="Question")], [1, 2, 3])
			self.archive()
			values = revisions.load(places.ledger_path()).values
			self.assertEqual([ref for ref in ("T1", "T2", "Q1", "Q2", "Q3") if "archive/" + ref in values], ["T1", "Q2"])
			self.ledger.set_task_bookmark(1, True)
			self.ledger.set_question_bookmark(2, True)
			values = revisions.load(places.ledger_path()).values
			self.assertEqual([values[ref + "/bookmark"]["project_id"] for ref in ("T1", "Q2")], ["fourth", "fourth"])
			with self.assertRaisesRegex(Exception, "T3 not found"):
				self.ledger.set_task_bookmark(3, True)
			for title in ("Live 3", "Live 4"):
				self.add(title)
			with self.assertRaisesRegex(Exception, "Q4 not found"):
				self.ledger.set_question_bookmark(4, True)

	def test_view_preference(self):
		"""The Tasks filter is saved with the dashboard view."""
		for value, expected in ((True, 200), ("true", 400)):
			self.request("/view-settings", {"layout": {"opts": {"tasks": {"onlyBookmarks": value}}}}, expected)
		self.assertIs(self.request("/view-settings")["layout"]["opts"]["tasks"]["onlyBookmarks"], True)


if __name__ == "__main__":
	unittest.main()

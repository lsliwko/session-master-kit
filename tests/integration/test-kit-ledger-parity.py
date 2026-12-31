#!/usr/bin/env python3
"""Exercise ledger permissions, routing, dashboard actions and reports without starting a server."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]


class LedgerParity(unittest.TestCase):
	"""Exercise consistent ledger behavior across CLI, dashboard and reporting paths."""
	@classmethod
	def setUpClass(cls):
		"""Install a temporary kit with a second project and load the runtime modules."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		base = Path(tmp.name).resolve()
		cls.home, cls.extra, cls.state = base / "local", base / "extra", base / "state"
		cls.extra.mkdir()
		cls.state.mkdir()
		cls.kit = cls.home / "session-master-kit"
		shutil.copytree(ROOT / cls.kit.name, cls.kit, ignore=shutil.ignore_patterns(
			"__pycache__", "plugins", "briefs", ".state", "session-master*.json"))
		(cls.kit / "plugins").mkdir()
		shutil.copyfile(ROOT / "examples/plugins/task_progress.py", cls.kit / "plugins/task_progress.py")
		config = {"projects": {"extra": {"folder": str(cls.extra)}}}
		(cls.kit / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")
		env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
		env.update(HOME=str(base), USERPROFILE=str(base), TMPDIR=str(base), TEMP=str(base), TMP=str(base),
		           SESSION_MASTER_PROJECT_DIR=str(cls.home), SESSION_MASTER_DIR=str(cls.state),
		           SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
		           MASTER_NO_SELF_TEST="1", SMK_QUOTA_CACHE_ONLY="1")
		scope = patch.dict(os.environ, env, clear=True)
		scope.start()
		cls.addClassCleanup(scope.stop)
		sys.path.insert(0, str(cls.kit))
		cls.addClassCleanup(sys.path.remove, str(cls.kit))
		import dashboard
		cls.dashboard = dashboard
		cls.master = dashboard.M
		cls.ledger = cls.master._submod("ledger")
		cls.reporting = cls.master._submod("reporting")

	def setUp(self):
		"""Configure isolated ledger and view paths and capture command output."""
		folder = self.home / self._testMethodName
		folder.mkdir()
		self.path = folder / "ledger.jsonl"
		self.tasks, self.questions = folder / "tasks.md", folder / "questions.md"
		env = patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path), MASTER_TASKS_FILE=str(self.tasks),
		                 MASTER_QUESTIONS_FILE=str(self.questions))
		env.start()
		self.addCleanup(env.stop)
		out = redirect_stdout(StringIO())
		out.__enter__()
		self.addCleanup(out.__exit__, None, None, None)

	def rows(self, count):
		"""Return ledger revisions after asserting their expected count and sequence."""
		rows = [json.loads(line) for line in self.path.read_bytes().splitlines()]
		self.assertEqual([r["n"] for r in rows], list(range(1, count + 1)))
		return rows

	def test_stale_writer_and_author_answer(self):
		"""Verify stale master writes are fenced while a current dashboard answer succeeds."""
		self.ledger.t_add("Scope", "Plan")
		self.ledger.q_add("Ship?", title="Review")
		before = self.path.read_bytes()
		with patch.dict(os.environ, SESSION_MASTER_FENCE_TOKEN="71"):
			for action, args in ((self.ledger.t_done, (1, "Done")), (self.ledger.q_answer, (1, "Yes")),
			                     (self.ledger.project_cmd, ("t-project", ["1", "extra"]))):
				with self.assertRaisesRegex(self.master.KitError, "BLOCKED"):
					action(*args)
			self.assertEqual(self.path.read_bytes(), before)
			self.ledger.q_answer(1, "Yes", dashboard=True, revision=1)
			with self.assertRaisesRegex(self.master.KitError, "BLOCKED"):
				self.ledger.q_handled([1])
		self.assertEqual(self.rows(3)[-1]["by"], "dashboard")
		self.assertEqual(self.ledger.unhandled_answers()[0]["text"], "Yes")

	def test_stale_assessment_writer(self):
		"""Verify stale master assessments fail through both task completion and the quality CLI."""
		self.ledger.t_add("Scope", "Plan")
		before = self.path.read_bytes()
		with patch.dict(os.environ, SESSION_MASTER_FENCE_TOKEN="71"):
			with self.assertRaisesRegex(self.master.KitError, "BLOCKED"):
				self.ledger.t_done(1, "Done", quality=4)
			proc = subprocess.run([sys.executable, "-I", "-B", str(self.kit / "model_quality.py"),
			                       "record", "1", "--quality", "4"], cwd=self.home, capture_output=True, text=True, timeout=100)
		self.assertEqual(self.path.read_bytes(), before, proc.stdout)
		self.assertNotEqual(proc.returncode, 0)
		self.assertNotIn("Traceback", proc.stderr)

	def test_task_reassignment_after_status(self):
		"""Verify a reassigned task appears and completes under its new project."""
		self.ledger.t_add("Update totals", "Report", project="home")
		self.ledger.t_status(1, "active")
		self.ledger.project_cmd("t-project", ["1", "extra"])
		self.assertEqual(self.rows(3)[-1]["put"]["T1"]["project_id"], "extra")
		live = self.dashboard._collect_live()
		self.ledger.t_done(1, "Ready")
		self.assertEqual((live["tasks_detail"][0]["project_id"], self.rows(4)[-1]["project"]), ("extra", "extra"))
		self.assertEqual([t["id"] for t in self.dashboard.project_snapshot(live, "extra")["tasks_detail"]], [1])
		self.assertFalse(self.dashboard.project_snapshot(live, "home")["tasks_detail"])

	def test_question_reassignment_after_answer(self):
		"""Verify answered questions retain project reassignment when reopened."""
		self.ledger.q_add("Include totals?", title="Report", project="home")
		self.ledger.q_answer(1, "Yes")
		self.ledger.chat_write("set", 1, project="extra")	# the dashboard project change
		self.assertEqual(self.rows(3)[-1]["put"]["Q1"]["project_id"], "extra")
		thread = self.ledger.question_snapshot()[3][1]
		self.ledger.item_reopen("q", 1, text="Include tax?")
		self.assertEqual((thread["project_id"], self.rows(4)[-1]["project"]), ("extra", "extra"))

	def test_independent_project_panels(self):
		"""Verify machine panels read another project's ledger without altering local records."""
		from smk.dashboard import machine
		self.ledger.t_add("Local task", "Local")
		self.ledger.q_add("Local question?", title="Local")
		before = self.path.read_bytes()
		other = self.path.parent / "other"
		docs = other / "docs"
		docs.mkdir(parents=True)
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(docs / "ledger.jsonl"),
		                MASTER_TASKS_FILE=str(docs / "open-tasks.md"), MASTER_QUESTIONS_FILE=str(docs / "open-questions.md")):
			self.ledger.t_add("Remote task", "Second")
			self.ledger.q_add("Remote question?", title="Second")
			self.ledger.q_answer(1, "Second answer")
		view = machine.panels((str(other), str(other / "state"), {}), ["tasks", "questions"])
		self.assertEqual(view["tasks"]["open"][0]["task"], "Remote task")
		self.assertEqual(view["questions"]["other"][0]["answer"], "Second answer")
		self.assertEqual(self.path.read_bytes(), before)
		self.assertIn("Local task", self.ledger.t_load()[1][0])
		self.assertIn("Local question?", self.ledger.q_load()[1][0])

	def test_dashboard_tasks_and_projects(self):
		"""Verify dashboard task creation, versioned edits, closure and project reporting agree with the ledger."""
		self.ledger.t_add("Keep local", "Local", project="home")
		ok, info = self.dashboard._add_task("Report", "Totals", "high", "15m", project="extra", provider="claude", model="sample")
		self.assertTrue(ok, info)
		self.assertEqual(self.rows(2)[-1]["put"]["T2/progress"]["est_seconds"], 900)
		live = self.dashboard._collect_live()
		self.assertEqual([t["id"] for t in self.dashboard.project_snapshot(live, "home")["tasks_detail"]], [1])
		task, = self.dashboard.project_snapshot(live, "extra")["tasks_detail"]
		self.assertEqual((task["id"], task["override_model"], task["importance"]), (2, "sample", "high"))
		changes = dict(version=task["edit_version"], importance="low", est="30m")
		ok, info = self.dashboard._edit_task(2, "New report", "Revised", changes)
		self.assertTrue(ok, info)
		self.assertFalse(self.dashboard._edit_task(2, "Old report", "Stale", changes)[0])
		self.assertEqual(self.rows(3)[-1]["put"]["T2/progress"]["est_seconds"], 1800)
		ok, info = self.dashboard._close_task(2, "failed", "Missing input")
		self.assertTrue(ok, info)
		self.rows(4)
		finished, = self.dashboard.project_snapshot(self.dashboard._collect_live(), "extra")["recent_done_tasks"]
		self.assertEqual((finished["id"], finished["title"]), (2, "New report"))
		self.assertIn("Missing input", finished["excerpt"])
		self.assertEqual(self.reporting.report_data(0, float("inf"))[1]["outcomes"], {"failed": 1})
		self.assertFalse(list(self.extra.iterdir()))

	def test_dashboard_answers_and_history(self):
		"""Verify dashboard answers reject stale revisions and preserve reopened question history and reporting."""
		self.ledger.q_add("Include totals?", title="Report", project="extra")
		self.ledger.q_edit(1, text="Include tax?")
		live = self.dashboard._collect_live()
		self.assertFalse(self.dashboard.project_snapshot(live, "home")["questions_detail"])
		q, = self.dashboard.project_snapshot(live, "extra")["questions_detail"]
		self.assertEqual(q["revision"], 2)
		before = self.path.read_bytes()
		self.assertFalse(self.dashboard._answer_question(1, "Stale", 1)[0])
		self.assertEqual(self.path.read_bytes(), before)
		ok, msg = self.dashboard._answer_question(1, "Include it", 2)
		self.assertTrue(ok, msg)
		lock = {"name": "primary", "pid": os.getpid()}
		with patch.object(self.master, "read_lock", return_value=lock), patch.object(self.master, "owner_state", return_value="alive"), \
		     patch.object(self.master, "session_pid", return_value=lock["pid"]), patch.object(self.master, "master_blocks", return_value=None):
			self.ledger.q_handled([1])
		self.ledger.item_reopen("q", 1, text="Display rate?")
		ok, msg = self.dashboard._answer_question(1, "Omit rate", 4)
		self.assertTrue(ok, msg)
		rows = self.rows(6)
		self.assertIn("Q1/2/handled", rows[3]["put"])
		self.assertEqual(rows[5]["put"]["Q1/4"]["prompt"], "Q1/3@5")
		self.assertEqual([a["text"] for a in self.ledger.unhandled_answers()], ["Omit rate"])
		with redirect_stdout(StringIO()) as out:
			self.ledger.item_history("q", 1)
		for text in ("Include totals?", "Include tax?", "Include it", "Display rate?", "Omit rate"):
			self.assertIn(text, out.getvalue())
		rates = self.reporting.report_data(0, float("inf"))[1]
		self.assertEqual((rates["q_asked"], rates["answered"], rates["q_open"]), (1, 1, 0))

	def test_repeated_completion(self):
		"""Verify repeated completions maintain separate assessments and report the latest outcome."""
		self.ledger.t_add("Calculate", "Report")
		self.ledger.t_done(1, "Missing input", outcome="failed", quality=1)
		self.ledger.item_reopen("t", 1, reason="retry")
		self.ledger.t_done(1, "Calculated", outcome="done", quality=5)
		first, second = self.rows(4)[1::2]
		for row, quality in ((first, 1), (second, 5)):
			assessment = row["put"]["T1/assessment/%d" % row["n"]]
			self.assertEqual(assessment["quality"], quality)
			self.assertEqual(assessment["completion"], row["put"]["T1"]["completion"])
		rates = self.reporting.report_data(0, float("inf"))[1]
		self.assertEqual((rates["outcomes"], rates["reopened"]), ({"done": 1}, 1))
		with redirect_stdout(StringIO()) as out:
			self.ledger.item_history("t", 1)
		for text in ("Missing input", "retry", "Calculated"):
			self.assertIn(text, out.getvalue())

	def test_snapshotted_answers_and_master_closure(self):
		"""Verify sealed answer history and master closures retain correct reporting and handling state."""
		from smk.ledger import revisions
		self.ledger.q_add("Original?", title="Options")
		self.ledger.q_answer(1, "First answer", atype="default-ok")
		self.ledger.item_reopen("q", 1, text="Second prompt?")
		self.ledger.q_answer(1, "Second answer", atype="other")
		with patch.object(revisions, "SEGMENT_BYTES", 1):
			self.ledger.q_add("Pending?", title="Check")
		self.ledger.q_answer(2, "No longer needed", track=False, closure="master")
		self.assertEqual(len(self.path.read_bytes().splitlines()), 2)
		self.assertEqual([row["n"] for row in revisions.history(self.path)], list(range(1, 7)))
		self.assertEqual([m["text"] for m in self.ledger.question_snapshot()[3][1]["messages"]],
		                 ["Original?", "First answer", "Second prompt?", "Second answer"])
		rates = self.reporting.report_data(0, float("inf"))[1]
		self.assertEqual((rates["answered"], rates["master_closed"], rates["answer_types"]), (1, 1, {"other": 1}))
		self.assertEqual([a["text"] for a in self.ledger.unhandled_answers()], ["Second answer"])

	def test_runtime_ignores_old_views_and_progress(self):
		"""Verify runtime dashboard reads use the ledger despite obsolete views and progress data."""
		self.ledger.t_add("Count", "Current")
		self.ledger.q_add("Ready?", title="Current")
		self.tasks.write_text("# Tasks\n\n## Open\n\n### T9 | Obsolete\n\n## Done\n", encoding="utf-8")
		self.questions.write_text("# Questions\n\n## Open\n\n### Q9 | Obsolete\n\n## Answered\n", encoding="utf-8")
		db = self.state / "plugins/task_progress/task_progress.db"
		db.parent.mkdir(parents=True, exist_ok=True)
		conn = sqlite3.connect(db)
		try:
			conn.execute("CREATE TABLE task_progress(task_id INTEGER, state TEXT)")
			conn.execute("INSERT INTO task_progress VALUES (9, 'blocked')")
			conn.commit()
		finally:
			conn.close()
		self.addCleanup(db.unlink)
		with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
			live = self.dashboard._collect_live()
		self.assertFalse([call for call in connect.call_args_list if db.name in str(call)])
		for key in ("tasks_detail", "questions_detail"):
			self.assertEqual([r["id"] for r in live[key]], [1])
		self.rows(2)

	def test_machine_markdown_only_reads(self):
		"""Verify machine task panels do not surface unconverted Markdown records."""
		from smk.dashboard import machine
		root = self.path.parent
		(root / "docs").mkdir()
		(root / "docs/open-tasks.md").write_text("# Tasks\n\n## Open\n\n### T9 | Obsolete\n\n## Done\n", encoding="utf-8")
		try:
			view = machine.panels((str(root), str(root / "state"), {}), ["tasks"])
		except self.master.KitError:
			return
		self.assertFalse(view["tasks"]["open"])

	def test_markdown_only_task_read(self):
		"""Verify task reads do not surface unconverted Markdown records."""
		self.tasks.write_text("# Tasks\n\n## Open\n\n### T9 | Obsolete\n\n## Done\n", encoding="utf-8")
		try:
			tasks = self.ledger.t_load()[1]
		except self.master.KitError:
			return
		self.assertFalse(tasks)

	def test_markdown_only_question_read(self):
		"""Verify question reads do not surface unconverted Markdown records."""
		self.questions.write_text("# Questions\n\n## Open\n\n### Q9 | Obsolete\n\n## Answered\n", encoding="utf-8")
		try:
			questions = self.ledger.q_load()[1]
		except self.master.KitError:
			return
		self.assertFalse(questions)

	def test_markdown_only_task_write(self):
		"""Verify a Markdown-only task write creates a ledger or preserves the original view on rejection."""
		self.tasks.write_text("# Tasks\n\n## Open\n\n## Done\n", encoding="utf-8")
		before = self.tasks.read_bytes()
		try:
			self.ledger.t_add("Calculate", "Report")
		except self.master.KitError:
			self.assertEqual(self.tasks.read_bytes(), before)
		else:
			self.assertTrue(self.path.is_file(), self.tasks.read_text(encoding="utf-8"))
			self.rows(1)

	def test_markdown_only_question_write(self):
		"""Verify a Markdown-only question write creates a ledger or preserves the original view on rejection."""
		self.questions.write_text("# Questions\n\n## Open\n\n## Answered\n", encoding="utf-8")
		before = self.questions.read_bytes()
		try:
			self.ledger.q_add("Include totals?", title="Report")
		except self.master.KitError:
			self.assertEqual(self.questions.read_bytes(), before)
		else:
			self.assertTrue(self.path.is_file(), self.questions.read_text(encoding="utf-8"))
			self.rows(1)


if __name__ == "__main__":
	unittest.main()

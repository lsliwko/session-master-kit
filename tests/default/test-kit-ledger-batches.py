"""Atomic project task commands and conversion of progress clocks in disposable state."""
from contextlib import closing, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit  # noqa: E402
sys.path.pop(0)

sys.path.insert(0, str(ROOT / "session-master-kit"))


class Batches(unittest.TestCase):
	"""Exercise project-wide ledger transitions and progress migration."""
	@classmethod
	def setUpClass(cls):
		"""Configure a temporary ledger and register the progress plugin."""
		scratch = tempfile.TemporaryDirectory()
		cls.addClassCleanup(scratch.cleanup)
		cls.path = Path(scratch.name) / "ledger.jsonl"
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=scratch.name, SESSION_MASTER_DIR=scratch.name,
		                 MASTER_LEDGER_FILE=str(cls.path), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
		                 MASTER_TASKS_FILE=str(cls.path.with_suffix(".tasks")), MASTER_QUESTIONS_FILE=str(cls.path.with_suffix(".questions")))
		env.start()
		cls.addClassCleanup(env.stop)
		import master
		cls.master = master
		cls.ledger = master._submod("ledger")
		cls.plugin = kit.load_path("progress", ROOT / "examples/plugins/task_progress.py")
		cls.plugin.register(Mock(project_dir=scratch.name, state_dir=scratch.name))

	def setUp(self):
		"""Reset the ledger, mock master ownership and seed two projects."""
		self.path.write_bytes(b"")
		kit.drop_ledger_database(self.path)
		plugins = [{"state": "loaded", "task_progress": self.plugin}]
		for scope in (redirect_stdout(StringIO()), patch.multiple(self.master, session_pid=Mock(return_value=3),
		              master_blocks=Mock(return_value=None), read_lock=Mock(return_value={}), current_fence_token=Mock(return_value=8),
		              plugin_event=Mock(), plugin_report=Mock(), load_plugins=Mock(return_value=plugins), ack_matching=Mock())):
			scope.__enter__()
			self.addCleanup(scope.__exit__, None, None, None)
		for project in ("Alpha", "Beta", "Beta"):
			self.ledger.t_add("Work", project, project=project)

	def command(self, name, *args):
		"""Execute a project transition and return its single fenced revision's changes."""
		from smk.cli import item_commands
		before = self.path.read_bytes()
		handler = item_commands.cmd_t_release if name == "t-release" else item_commands.cmd_t_pause
		handler(name, ["--project", "Beta", *args])
		data = self.path.read_bytes()
		self.assertTrue(data.startswith(before))
		rows = data[len(before):].splitlines()
		self.assertEqual(len(rows), 1)
		row = json.loads(rows[0])
		self.assertEqual((row["op"], row["fence"]), (name[2:], 8))
		return row["put"]

	def test_release(self):
		"""Verify atomic release records completions and push metadata for the selected project."""
		for n in (1, 2, 3):
			self.ledger.t_prerelease(n)
		self.ledger.push_record("abc1234")
		before = self.path.read_bytes()
		with patch.object(self.master, "master_blocks", side_effect=[None, "other"]), self.assertRaisesRegex(self.master.KitError, "BLOCKED"):
			self.command("t-release")
		self.assertEqual(self.path.read_bytes(), before)
		put = self.command("t-release", "shipped")
		self.assertNotIn("T1", put)
		for ref in ("T2", "T3"):
			key = put[ref]["completion"]
			self.assertEqual((put[key]["stage"], put[key]["text"], put[ref + "/progress"]["state"]), ("done", "shipped", "done"))
			release, = [value for k, value in put.items() if k.startswith(ref + "/release/")]
			self.assertEqual((release["completion"], release["note"], release["push"], release["version"]),
			                 (key, "shipped", "abc1234", release["kit"]))

	def test_mixed_release_and_resume_only(self):
		"""Verify mixed release and resume batches commit atomically, including resume-only batches."""
		self.ledger.t_prerelease(2)
		self.ledger.t_status(3, "doing")
		self.ledger.t_postrelease(3)
		before = self.path.read_bytes()
		with patch.object(self.plugin, "_stage", side_effect=[True, None]), self.assertRaisesRegex(self.master.KitError, "T3"):
			self.command("t-release")
		self.assertEqual(self.path.read_bytes(), before)
		put = self.command("t-release")
		self.assertEqual((put["T2"]["stage"], put["T3"]["stage"]), ("closed", "open"))
		self.assertEqual(put["T3/progress"]["origin"], "resume")
		self.ledger.item_reopen("t", 2)
		for n in (2, 3):
			self.ledger.t_postrelease(n)
		put = self.command("t-release")
		self.assertEqual([put[ref]["stage"] for ref in ("T2", "T3")], ["open", "open"])

	def test_project_pause_resume(self):
		"""Verify project pause normalizes its reason and resume reopens the affected tasks."""
		put = self.command("t-pause", "wait  here")
		self.assertEqual([v["reason"] for v in put.values() if v.get("stage") == "pause" and "reason" in v], ["wait here"] * 2)
		put = self.command("t-resume")
		self.assertEqual([put[ref]["stage"] for ref in ("T2", "T3")], ["open", "open"])

	def test_review_clock(self):
		"""Verify migrated review clocks exclude waiting time and resume with the corrected ETA."""
		from smk.install.ledger_upgrade import Conversion
		from smk.ledger import revisions
		with closing(sqlite3.connect(":memory:")) as db:
			db.executescript("""
				CREATE TABLE task_progress_history(id, task_id, ts, state, note, est_seconds, remaining_seconds, actor);
				INSERT INTO task_progress_history VALUES (1,1,100,'in_progress','',NULL,NULL,'a'),
				 (2,1,150,'review','',NULL,NULL,'a'), (3,1,2150,'in_progress','',2650,600,'a'), (4,1,2200,'review','',2650,550,'a'),
				 (5,2,100,'review','',NULL,NULL,'a'), (6,2,200,'done','',NULL,0,'a'), (7,2,300,'idle','Reopened',NULL,NULL,'a');
				CREATE TABLE task_progress(task_id, state, accumulated_seconds, started_at, eta_epoch, est_seconds,
				 initial_est_seconds, updated_at, updated_by);
				INSERT INTO task_progress VALUES (1,'review',2100,2200,2750,2650,2650,2200,'a'), (2,'blocked',55,NULL,NULL,NULL,NULL,355,'a');
			""")
			for version, initial in ((0, True), (1, True), (0, False)):
				db.execute(f"PRAGMA user_version = {version}")
				if version:
					db.executescript("""
						UPDATE task_progress SET accumulated_seconds=100, started_at=NULL, eta_epoch=NULL,
						 est_seconds=650, initial_est_seconds=650 WHERE task_id=1;
					""")
				if not initial:
					db.executescript("""
						ALTER TABLE task_progress RENAME TO prior;
						CREATE TABLE task_progress AS SELECT task_id, state, updated_at, updated_by, 2100 AS accumulated_seconds,
						 2650 AS est_seconds, 2200 AS started_at FROM prior WHERE task_id=1;
					""")
				converted = Conversion(BytesIO())
				converted.state = revisions.load(self.path)
				converted.progress(db)
				row = converted.state.values["T1/progress"]
				self.assertEqual((row["accumulated_seconds"], row["est_seconds"], row["initial_est_seconds"]), (100, 650, 650))
				self.assertEqual((row["started_at"], row["eta_epoch"]), (None, None))
				if initial:
					self.assertEqual(converted.state.values["T2/progress"]["accumulated_seconds"], 55)
				self.assertEqual(db.execute("SELECT accumulated_seconds FROM task_progress WHERE task_id=1").fetchone()[0], 100 if version else 2100)
				history = [json.loads(line) for line in converted.stream.getvalue().splitlines()]
				self.assertEqual([r["put"]["T1/progress"]["est_seconds"] for r in history[:4]], [None, None, 2650, 2650])
				put = {}
				restarted = self.plugin._stage(converted.state, put, 1, state="in_progress", now=9000)
				self.assertEqual(restarted["eta_epoch"], 9550)
				converted.state.values.update(put)
				review = self.plugin._stage(converted.state, {}, 1, state="review", now=9100)
				self.assertEqual((review["elapsed_seconds"], review["eta_epoch"]), (200, None))


if __name__ == "__main__":
	unittest.main()

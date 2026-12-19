"""GET /api/v2/tasks/{id} and the reopen lookup find completed tasks beyond the recent-50 list. Synthetic ledger, no live providers."""
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

TOTAL = 55	# completions: more than the 50 rows of the recent list


class OlderCompletedTaskDetail(unittest.TestCase):
	"""Real ledger replay and dashboard handlers over a private coordination home."""

	@classmethod
	def setUpClass(cls):
		"""Complete TOTAL tasks (T2 in project "extra") and leave one open task, all in a private ledger."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		root = Path(tmp.name).resolve()
		home, code, state, files = root / "local", root / "code folder", root / "state", root / "files"
		for folder in (home, code, state, files):
			folder.mkdir()
		kit = home / "session-master-kit"
		shutil.copytree(Path(__file__).resolve().parents[2] / kit.name, kit,
		                ignore=shutil.ignore_patterns("plugins", "briefs", "__pycache__", "session-master*.json"))
		(kit / "session-master-config.json").write_text(json.dumps({"projects": {"extra": {"folder": str(code)}}}), encoding="utf-8")
		env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_"))}
		env.update(HOME=str(root), USERPROFILE=str(root), SESSION_MASTER_DIR=str(state), SESSION_MASTER_PID=str(os.getpid()),
		           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
		           MASTER_LEDGER_FILE=str(files / "ledger.jsonl"), MASTER_TASKS_FILE=str(files / "tasks.md"),
		           MASTER_QUESTIONS_FILE=str(files / "questions.md"))
		patch = mock.patch.dict(os.environ, env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		cls.files = files
		cls.d = tkit.load_path("fixture_older_done_dashboard", kit / "dashboard.py")
		cls.m = cls.d.M
		cls.api = cls.d._load("dashboard_api_v2")
		cls.api.bind(vars(cls.d))
		cls.ApiError = importlib.import_module("smk.dashboard.api_core").ApiError
		owner = cls.m.session_pid() or os.getpid()
		with mock.patch.object(cls.m, "session_pid", return_value=owner), contextlib.redirect_stdout(io.StringIO()):
			cls.m.write_lock({"pid": owner, "name": "fixture", "lstart": cls.m.proc_start_time(owner)})
			for n in range(1, TOTAL + 2):
				cls.m.t_add("Synthetic work %d" % n, "Older completed %d" % n, project="extra" if n == 2 else "home")
			cls.m.t_done(list(range(1, TOTAL + 1)), "Finished synthetically")
		with mock.patch.object(cls.m, "proc_alive", return_value=False):
			cls.live = cls.d._collect_live()
		cls.recent = [t["id"] for t in cls.live["recent_done_tasks"]]
		cls.open_id = TOTAL + 1

	def ledger_bytes(self):
		"""Return the bytes of every ledger file, to prove that reads write nothing."""
		return {p.name: p.read_bytes() for p in sorted(self.files.iterdir()) if p.is_file()}

	def get(self, tid):
		"""Call the task detail handler over the prepared snapshot."""
		with mock.patch.object(self.api, "_live_snapshot", return_value=self.live):
			return self.api.get_task({}, {}, tid)

	def error(self, tid):
		"""Return the ApiError raised by the task detail handler for TID."""
		with self.assertRaises(self.ApiError) as raised:
			self.get(tid)
		return raised.exception

	def test_summary_list_stays_bounded(self):
		"""The snapshot keeps its 50 recent rows; the oldest completions are only reachable one by one."""
		self.assertEqual(len(self.recent), 50)
		self.assertEqual(set(range(1, TOTAL + 1)) - set(self.recent), set(range(1, TOTAL - 49)))

	def test_older_completed_task_is_found(self):
		"""An older completed task answers with its ledger facts, its own project and no invented progress."""
		old = min(set(range(1, TOTAL + 1)) - set(self.recent))
		before, rows = self.ledger_bytes(), list(self.live["recent_done_tasks"])
		for tid in (str(old), "T%d" % old):
			detail = self.get(tid)
			self.assertEqual((detail["id"], detail["open"], detail["state"], detail["actions"]), (old, False, "done", ["reopen"]))
			self.assertEqual(detail["title"], "Older completed %d" % old)
			self.assertEqual(detail["task"], "Synthetic work %d" % old)
			self.assertEqual(detail["history"], [])	# no progress database: no history is made up
			self.assertEqual((detail["progress_source"], detail["updated_by"], detail["tokens_known"]), ("ledger", "ledger", False))
			self.assertEqual(detail["project_id"], "home")
			self.assertIn("Finished synthetically", detail["note"])
		self.assertEqual(self.get("2")["project_id"], "extra")
		self.assertEqual(self.ledger_bytes(), before, "a GET must not write")
		self.assertEqual(self.live["recent_done_tasks"], rows, "the shared snapshot is not extended")
		self.assertEqual(len(self.live["recent_done_tasks"]), 50)

	def test_open_and_recent_do_not_expand_completed_tasks(self):
		"""Open and recent tasks come from the snapshot; only an unlisted id builds one completed row."""
		with mock.patch.object(importlib.import_module("smk.dashboard.tasks"), "_collect_recent_done_tasks",
		                       wraps=importlib.import_module("smk.dashboard.tasks")._collect_recent_done_tasks) as spy:
			self.assertTrue(self.get(str(self.open_id))["open"])
			self.assertFalse(self.get(str(self.recent[0]))["open"])
			self.assertEqual(spy.call_count, 0)
			self.get("1")
			self.assertEqual(spy.call_count, 1)
			self.assertEqual(spy.call_args.kwargs["only"], 1)

	def test_missing_and_invalid_ids(self):
		"""An id that is not in the ledger is 404; malformed ids are 400 and never reach the ledger."""
		missing = self.error(str(TOTAL + 40))
		self.assertEqual((missing.status, missing.code), (404, "not_found"))
		for raw in ("abc", "0", "T0", "-1", "1.5", "", "1234567890"):
			self.assertEqual(self.error(raw).status, 400, raw)

	def test_read_failure_is_not_absence(self):
		"""An unreadable ledger answers 503, so a stored task is never reported as not found."""
		ledger = importlib.import_module("smk.dashboard.tasks").shared.ledger
		with mock.patch.object(ledger, "t_load", side_effect=OSError("synthetic read failure")) as load:
			failure = self.error("1")
		load.assert_called_once_with()
		self.assertEqual((failure.status, failure.code), (503, "unavailable"))

	def test_reopen_lookup_finds_older_completed_task(self):
		"""The reopen action resolves an older completed task and calls the guarded reopen once."""
		actions_tasks = importlib.import_module("smk.dashboard.actions_tasks")
		with mock.patch.object(self.api, "_live_snapshot", return_value=self.live), \
		     mock.patch.object(actions_tasks, "_reset_task", return_value=(True, "reopened")) as reset:
			self.api.post_task_action({}, {}, "1", "reopen")
		reset.assert_called_once_with(1)
		with mock.patch.object(self.api, "_live_snapshot", return_value=self.live), \
		     mock.patch.object(actions_tasks, "_reset_task") as reset:
			with self.assertRaises(self.ApiError) as raised:
				self.api.post_task_action({}, {}, str(TOTAL + 40), "reopen")
		self.assertEqual(raised.exception.status, 404)
		reset.assert_not_called()


if __name__ == "__main__":
	unittest.main()

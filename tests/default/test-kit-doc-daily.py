"""Exercise the daily scan with a private fake loop, controlled clock and blocked scanner."""
import datetime
import json
import os
import runpy
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
daily = runpy.run_path(str(ROOT / "session-master-kit" / "smk" / "upkeep" / "doc_consolidate.py"))
DAY = datetime.date(2026, 12, 20)
PAIR = {"id": "a" * 64, "text": "Review docs/guide.md:11 and docs/setup.md:14"}


class Daily(unittest.TestCase):
	"""Only the active task loop can scan and submit a review digest."""

	def setUp(self):
		"""Fake the project, plugin API, owner and active process record."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.path = Path(temp.name)
		self.api = Mock(kit_dir=temp.name, project_dir=temp.name, state_dir=temp.name)
		self.api.config.return_value = {}
		self.api.post.return_value = 4
		self.api.run.return_value = self.response([PAIR, PAIR])
		self.master = Mock(CONFIG={})
		self.master.install_pending.return_value = False
		self.master.read_lock.return_value = {"fence_token": 1, "provider": "gpt"}
		self.master.P.saved_settings.return_value = {}
		self.master.P.context_limits.return_value = {"task_loop_enabled": True}
		self.master._read_state_json.side_effect = lambda p, typ: json.loads(Path(p).read_text()) if Path(p).exists() else {}
		def update(path, fn):
			"""Apply the delivery callback to the latest saved state."""
			result = fn(self.master._read_state_json(path, dict))
			Path(path).write_text(json.dumps(result))
			return result

		self.master.locked_json_update.side_effect = update
		self.progress = Mock(PAUSE_FILE="task-loop-pause.json")
		self.progress._pause_state.return_value = False
		self.progress._read_json.return_value = dict(pid=os.getpid(), lstart="test", token="lease", fence_token=1)
		modules = patch.dict(sys.modules, {"__main__": self.master, "session_master_plugin_task_progress": self.progress})
		modules.start()
		self.addCleanup(modules.stop)
		self.threads = []
		thread = threading.Thread

		def capture(*a, **kw):
			"""Retain actual workers so the tests wait for completion without sleeps."""
			t = thread(*a, **kw)
			self.threads.append(t)
			return t

		t = patch.object(threading, "Thread", capture)
		t.start()
		self.addCleanup(t.stop)
		self.restart()

	def restart(self):
		"""Reload the scheduler with the same on-disk state."""
		self.tick = daily["_scheduler"](self.api)

	def step(self, days=0):
		"""Fire one loop event at noon on a particular local day."""
		now = datetime.datetime.combine(DAY + datetime.timedelta(days=days), datetime.time(12)).timestamp()
		self.tick({"now": now})

	def finish(self, days=0):
		"""A second tick delivers the result."""
		self.threads[-1].join()
		self.step(days)

	def response(self, items):
		"""Response from the scanner's JSON CLI."""
		return {"ok": True, "stdout": json.dumps({"status": "ok", "suggestions": items})}

	def test_daily(self):
		"""One scan per day across restarts, suppress identical pairs, report changed content."""
		self.step()
		self.finish()
		self.step()
		self.restart()
		self.step()
		self.assertEqual(self.api.run.call_count, 1)
		self.api.post.assert_called_once()
		self.assertEqual(self.api.post.call_args[0][0].count(PAIR["text"]), 1)
		self.assertIn('t-done N "RESULT" --kept docs/guide.md --consolidated docs/source.md', self.api.post.call_args[0][0])
		self.assertIn("master.py doc-exclude docs/a.md docs/b.md", self.api.post.call_args[0][0])
		self.step(1)
		self.finish(1)
		self.api.post.assert_called_once()
		self.api.run.return_value = self.response([PAIR, {"id": "b" * 64, "text": "new overlap"}])
		self.step(2)
		self.finish(2)
		self.assertEqual(self.api.run.call_count, 3)
		self.assertIn("new overlap", self.api.post.call_args[0][0])
		self.assertNotIn(PAIR["text"], self.api.post.call_args[0][0])

	def test_manual_delivery_before_daily_post(self):
		"""A manual check that posts during a daily scan must not cause a repeat."""
		self.step()
		(self.path / "doc-consolidate.json").write_text(json.dumps({"seen": [PAIR["id"]]}))
		self.finish()
		self.api.post.assert_not_called()
		self.assertEqual(json.loads((self.path / "doc-consolidate.json").read_text())["date"], DAY.isoformat())

	def test_blocked(self):
		"""Unverified, paused, disabled, obsolete or stopped loops cannot start a worker."""
		for flag in (True, None):
			self.progress._pause_state.return_value = flag
			self.step()
		self.progress._pause_state.return_value = False
		self.master.P.saved_settings.return_value = {"suggest_doc_consolidations": False}
		self.step()
		self.master.P.saved_settings.return_value = {}
		self.master.P.context_limits.return_value = {"task_loop_enabled": False}
		self.step()
		self.master.P.context_limits.return_value = {"task_loop_enabled": True}
		self.master.read_lock.return_value["fence_token"] = 2
		self.step()
		self.assertFalse(self.threads)

	def test_new_groups(self):
		"""Send five unseen groups once, then the sixth on the next day across a restart."""
		items = [dict(id=str(i), text="repeat" * 240, summary="group %d" % i) for i in range(6)]
		items[-1]["summary"] = "Ú" * 430 + " docs/last.md:28"
		report = dict(status="ok", embedded=15, sections=23, suggestions=items)
		path = self.path / "long.txt"
		path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
		self.api.run.return_value = dict(ok=True, stdout="shortened", stdout_path=str(path))
		self.step()
		self.finish()
		self.restart()
		self.step()
		self.api.run.assert_called_once()
		self.api.post.assert_called_once()
		first = self.api.post.call_args[0][0]
		for item in items[:5]:
			self.assertIn(item["summary"], first)
		self.assertNotIn("docs/last.md:28", first)
		self.step(1)
		self.finish(1)
		self.assertEqual(self.api.post.call_count, 2)
		text = self.api.post.call_args[0][0]
		for item in items[:5]:
			self.assertNotIn(item["summary"], text)
		self.assertIn("docs/last.md:28", text)
		self.assertIn("15/23", text)
		self.assertIn("every distinct fact, example and exception", text)
		self.assertEqual(json.loads((self.path / "doc-consolidate.json").read_text())["status"], "partial")

	def test_nonblocking(self):
		"""The tick returns before a blocked scan, and a pause prevents publication."""
		release = threading.Event()

		def wait(*a, **kw):
			"""Undo a deadlock on test failure."""
			release.wait(25)
			return self.response([PAIR])

		self.api.run.side_effect = wait
		try:
			self.step()
			self.step()
			self.assertEqual(len(self.threads), 1)
			self.assertTrue(self.threads[0].is_alive())
		finally:
			release.set()
			self.threads[0].join()
		self.progress._pause_state.return_value = True
		self.step()
		self.progress._pause_state.return_value = False
		self.master.P.saved_settings.return_value = {"suggest_doc_consolidations": False}
		self.step()
		self.api.post.assert_not_called()

	def test_unavailable(self):
		"""Missing model, error or empty results stay quiet, and failed posts consume no IDs."""
		for days, reply in enumerate(({"ok": False}, {"ok": True, "stdout": "{"},
		        {"ok": True, "stdout": '{"status":"unavailable"}'}, self.response([]))):
			self.api.run.return_value = reply
			self.step(days)
			self.finish(days)
			self.step(days)
		self.assertEqual(self.api.run.call_count, 4)
		self.api.post.assert_not_called()
		self.api.run.return_value = self.response([PAIR])
		self.api.post.return_value = None
		self.step(4)
		self.finish(4)
		self.api.post.return_value = 5
		self.step(5)
		self.finish(5)
		self.assertEqual(self.api.post.call_count, 2)


if __name__ == "__main__":
	unittest.main()

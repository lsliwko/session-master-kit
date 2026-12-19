"""Check inbox delivery and post numbers across interrupted archive writes."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else Path(__file__).resolve().parents[2]
ROW = {"ts": "2001-01-02T12:00", "from": "agent", "text": "same"}


class InboxArchive(unittest.TestCase):
	"""Exercise the archive and its consumers with an isolated state folder and a fake owner."""

	@classmethod
	def setUpClass(cls):
		"""Load the project copy without provider, process or plugin discovery."""
		tmp = Path(tkit.temp_dir("inbox-archive-"))
		cls.state = tmp / "state.jsonl.pending"
		folder = tkit.copy_kit(tmp / "project" / "session-master-kit", tkit.kit_dir(ROOT))
		env = tkit.clean_env(HOME=str(tmp), USERPROFILE=str(tmp), SESSION_MASTER_DIR=str(cls.state),
		                     MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		isolation = patch.dict(os.environ, env, clear=True)
		isolation.start()
		cls.addClassCleanup(isolation.stop)
		cls.m = tkit.load("master", folder=folder, register=True)
		cls.archive = cls.m._submod("archiver")
		cls.sf = cls.m.PC.state_files()

	def setUp(self):
		"""Seed two acknowledged posts followed by one identical unread post."""
		shutil.rmtree(self.state, ignore_errors=True)
		self.state.mkdir()
		self.live = Path(self.m.INBOX)
		self.cursor = self.state / "master-inbox.cursor"
		self.month = self.state / "archive" / "master-inbox-2001-01.jsonl"
		self.sf.append_jsonl(str(self.month), [ROW])
		self.sf.append_jsonl(str(self.live), [ROW] * 3)
		self.cursor.write_text("2")
		for name, value in (("session_pid", 41), ("master_blocks", None), ("live_lock", None)):
			p = patch.object(self.m, name, return_value=value)
			p.start()
			self.addCleanup(p.stop)

	def compact(self):
		"""Archive all acknowledged posts."""
		return self.archive.archive_state(0, ["inbox"])["inbox"]

	def test_non_string_and_missing_text(self):
		"""Both inbox views display posts with null or missing text."""
		self.sf.append_jsonl(str(self.live), [dict(ROW, text=None)] * 3 + [{"from": "worker", "ts": "t"}])
		for full in (False, True):
			with contextlib.redirect_stdout(io.StringIO()) as out:
				self.m.inbox(full=full)
			self.assertIn("None", out.getvalue())
			self.assertIn("worker:", out.getvalue())

	def test_filtered_handled_count(self):
		"""Filtering out another recipient's post leaves the handled count unchanged."""
		self.sf.append_jsonl(str(self.live), [dict(ROW, to="bob"), dict(ROW, handled=True)])
		with contextlib.redirect_stdout(io.StringIO()) as out:
			self.m.inbox("alice")
		self.assertIn("inbox empty (3 handled) for alice", out.getvalue())

	def test_cursor_beside_inbox(self):
		"""A .jsonl component in the state folder survives both reading and updating the cursor."""
		self.assertEqual(self.m.read_inbox()[1], 2)
		with contextlib.redirect_stdout(io.StringIO()):
			self.m.ack(3)
		self.assertEqual(self.cursor.read_text().strip(), "3")

	def test_retry_after_month(self):
		"""A retry preserves both identical posts and the identical row already archived."""
		with patch.object(self.m.PC, "replace_atomic", side_effect=self.fail_live):
			with self.assertRaises(OSError):
				self.compact()
		self.assertEqual(len(self.sf.read_rows(str(self.month))), 3)
		for _ in range(2):
			self.compact()
			self.assertEqual(len(self.sf.read_rows(str(self.month))), 3)

	def fail_live(self, src, dst):
		"""Fail the live replacement after the archive append."""
		if dst == str(self.live):
			raise OSError("interrupted")
		os.replace(src, dst)

	def test_read_after_live_replace(self):
		"""Identical arrivals can restore the original inbox byte for byte after it has been emptied."""
		self.cursor.write_text("3")
		original = self.live.read_bytes()

		def replace(src, dst):
			"""Interrupt immediately after installing the compacted file."""
			os.replace(src, dst)
			if dst == str(self.live):
				raise OSError("interrupted")

		with patch.object(self.m.PC, "replace_atomic", side_effect=replace):
			with self.assertRaises(OSError):
				self.compact()
		self.sf.append_jsonl(str(self.live), [ROW] * 3)
		self.assertEqual(self.live.read_bytes(), original)
		for _ in range(2):
			posts, cur = self.m.read_inbox()
			self.assertEqual((len(posts), cur), (3, 0))
			self.assertEqual([p["inbox_id"] for p in posts], [4, 5, 6])
			self.assertEqual(self.compact()["archived"], 0)

	def test_session_start(self):
		"""The session hook also recovers an interrupted archive before dispatching plugins."""
		from smk.hooks import session_start as hook
		with patch.object(self.m.PC, "replace_atomic", side_effect=self.fail_live):
			with self.assertRaises(OSError):
				self.compact()
		with patch.object(hook.common, "_read_hook_json", return_value={"source": "compact"}), \
		     patch.object(hook.common, "compaction_reinject_text"), patch.object(hook.common, "_context_hook"), \
		     patch.object(hook.loader, "plugin_hook_event"), patch.object(hook, "resume_master"):
			hook.session_hook()
		self.assertFalse(Path(str(self.live) + ".pending").exists())
		self.assertEqual(len(self.live.read_bytes().splitlines()), 1)

	def test_ack_from_before_archive(self):
		"""An outstanding acknowledgement must exclude later arrivals, even after another compaction."""
		self.compact()
		n = self.m.post("agent", "later", quiet=True)
		with contextlib.redirect_stdout(io.StringIO()) as output:
			self.m.inbox(full=True)
			self.m.ack(3)
		posts, cur = self.m.read_inbox()
		self.assertEqual([p["text"] for p in posts[cur:]], ["later"])
		self.assertEqual(n, 4)
		self.assertIn("#3 ", output.getvalue())
		self.assertEqual(self.compact()["archived"], 1)
		with contextlib.redirect_stdout(io.StringIO()):
			self.m.ack(4)
		self.compact()
		self.assertEqual(self.m.post("agent", "after empty", quiet=True), 5)

	def test_retry_interrupted_recovery(self):
		"""A short append and two failed recoveries leave the original plan usable by the next post."""
		start = self.month.stat().st_size
		with patch.object(self.m.PC, "replace_atomic", side_effect=self.fail_live):
			with self.assertRaises(OSError):
				self.compact()
			expected = self.month.read_bytes()
			self.month.write_bytes(expected[:start + 8])
			self.sf.append_jsonl(str(self.live), [ROW])
			for _ in range(2):
				with self.assertRaises(OSError):
					self.m.read_inbox()
				self.assertEqual(self.month.read_bytes(), expected)
		self.assertEqual(self.m.post("agent", "later", quiet=True), 5)
		posts, cur = self.m.read_inbox()
		self.assertEqual((cur, [p["inbox_id"] for p in posts]), (0, [3, 4, 5]))

	def test_pending_dry_run_and_conflict(self):
		"""A dry run and an unexpected archive suffix both leave the pending operation intact."""
		with patch.object(self.m.PC, "replace_atomic", side_effect=self.fail_live):
			with self.assertRaises(OSError):
				self.compact()
		pending = Path(str(self.live) + ".pending")
		before = pending.read_bytes()
		with self.assertRaises(self.m.KitError):
			self.archive.archive_state(0, ["inbox"], dry_run=True)
		self.assertEqual(pending.read_bytes(), before)
		self.sf.append_jsonl(str(self.month), [ROW])
		tail = self.month.read_bytes()
		with self.assertRaises(self.m.KitError):
			self.m.read_inbox()
		self.assertEqual(self.month.read_bytes(), tail)
		self.assertEqual(pending.read_bytes(), before)

	def test_kept_reminder_and_consumers(self):
		"""A retained reminder keeps its ID. All readers agree on the next unread ID and acknowledgement."""
		from smk.dashboard import api_reads
		from smk.hooks import main_context
		tp = tkit.load_path("task_progress", ROOT / "examples/plugins/task_progress.py")
		nudges = self.m._submod("recurring_nudges")
		self.sf.rewrite_jsonl(str(self.live), [dict(ROW, answer_reminder_at=100), ROW, ROW])
		with patch.object(self.archive.time, "time", return_value=101):
			self.assertEqual(self.compact()["archived"], 1)
		posts, cur = self.m.read_inbox()
		self.assertEqual((cur, [p["inbox_id"] for p in posts]), (1, [1, 3]))
		self.assertIn("ack 3", main_context.unread_inbox_notice())
		self.assertIn("ack 3", tp._inbox_line(self.m, {}))
		with patch.dict(vars(api_reads.shared), M=self.m):
			items = api_reads.get_inbox(None, {})["items"]
			self.assertEqual([(p["id"], p["unread"]) for p in items], [(3, True), (1, False)])
		self.assertEqual(nudges.open_task({"mode": "questions"}, {"post": 3}), 3)
		with contextlib.redirect_stdout(io.StringIO()):
			self.m.ack(3)
		self.assertIsNone(nudges.open_task({"mode": "questions"}, {"post": 3}))

	def test_individual_ack_and_consumers(self):
		"""Selective acknowledgements survive a gap, keep stable IDs and hide from every unread view."""
		from smk.dashboard import api_reads
		from smk.hooks import main_context
		tp = tkit.load_path("task_progress", ROOT / "examples/plugins/task_progress.py")
		self.sf.rewrite_jsonl(str(self.live), [ROW, ROW, ROW, dict(ROW, **{"from": "task-loop", "text": "T5 and T6"}),
		                                      dict(ROW, **{"from": "dashboard", "text": "Author question Q7 (revision 1)"})])
		self.m.ack_matching("dashboard", "Q7")
		self.m.ack_matching("task-loop", "T5")
		posts, cur = self.m.read_inbox()
		self.assertEqual(cur, 2)
		self.assertFalse(posts[3]["handled"])
		self.assertTrue(posts[4]["handled"])
		self.m.ack_matching("task-loop", "T6")
		self.assertIn("1 unread post(s) (#3..#3", main_context.unread_inbox_notice())
		self.assertIn("1 unread post(s) #3-#3", tp._inbox_line(self.m, {}))
		with patch.dict(vars(api_reads.shared), M=self.m):
			result = api_reads.get_inbox(None, {})
			self.assertEqual(result["counts"], {"all": 5, "read": 4, "unread": 1})
			self.assertEqual([(p["id"], p["unread"]) for p in result["items"]], [(5, False), (4, False), (3, True), (2, False), (1, False)])
		with contextlib.redirect_stdout(io.StringIO()):
			self.m.ack(3)
		self.assertEqual(self.m.read_inbox()[1], 5)
		self.assertIsNone(main_context.unread_inbox_notice())
		self.assertIsNone(tp._inbox_line(self.m, {}))
		self.assertEqual(self.compact()["archived"], 5)


if __name__ == "__main__":
	unittest.main(verbosity=2)

"""Check that loading the kit never touches the caller's state and that an inbox cursor past the last row is an alarm."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

TESTS = Path(__file__).resolve().parents[1]
# a script whose name is no test name: loads the kit, then writes where the kit says the inbox is
SCRIPT = """import os, sys
if "--real" in sys.argv:
	sys.SMK_TEST_USES_REAL_STATE = True
sys.path.insert(0, %r)
import kit as tkit
sys.path.pop(0)
m = tkit.load("master", register=True)
print(os.environ["HOME"])
print(os.environ.get("SESSION_MASTER_DIR", "-"))
if "--write" in sys.argv:
	os.makedirs(os.path.dirname(m.INBOX), exist_ok=True)
	with open(m.INBOX, "w") as f:
		f.write("overwritten\\n")
""" % str(TESTS)
ROW = {"ts": "2001-01-02 12:00:00", "from": "agent", "text": "old"}


class Isolation(unittest.TestCase):
	def setUp(self):
		self.tmp = Path(tkit.temp_dir("cursor-iso-"))
		self.real = self.tmp / "real"
		self.real.mkdir()
		(self.real / "master-inbox.jsonl").write_text("kept\n")
		(self.tmp / "t").mkdir()
		self.script = self.tmp / "review.py"
		self.script.write_text(SCRIPT)

	def run_script(self, *args, marker=None):
		env = tkit.clean_env(HOME=str(self.tmp / "callers-home"), SESSION_MASTER_DIR=str(self.real), TMPDIR=str(self.tmp / "t"))
		env.pop("SMK_TEST_ISOLATED", None)
		if marker:
			env["SMK_TEST_ISOLATED"] = str(marker)
		r = subprocess.run([sys.executable, "-I", str(self.script), *args], env=env, cwd=str(self.tmp), capture_output=True, text=True,
		                   timeout=300)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout.splitlines()

	def test_any_name_is_isolated_and_leaves_nothing(self):
		home, state = self.run_script("--write")
		self.assertEqual((self.real / "master-inbox.jsonl").read_text(), "kept\n")
		self.assertEqual(state, "-")
		self.assertNotEqual(home, str(self.tmp / "callers-home"))
		self.assertEqual(os.listdir(self.tmp / "t"), [])

	def test_switch_keeps_the_real_state(self):
		self.assertEqual(self.run_script("--real"), [str(self.tmp / "callers-home"), str(self.real)])

	def test_child_keeps_what_its_parent_gave(self):
		self.assertEqual(self.run_script(marker=self.tmp), [str(self.tmp / "callers-home"), str(self.real)])

	def test_stale_marker_isolates(self):
		self.assertEqual(self.run_script(marker=self.tmp / "gone")[1], "-")

	def test_an_isolated_process_marks_its_children(self):
		self.assertTrue(os.path.isdir(os.environ.get("SMK_TEST_ISOLATED", "")))


class CursorPastEnd(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		tmp = Path(tkit.temp_dir("cursor-end-"))
		cls.state = tmp / "state"
		folder = tkit.copy_kit(tmp / "project" / "session-master-kit")
		env = tkit.clean_env(HOME=str(tmp), USERPROFILE=str(tmp), SESSION_MASTER_DIR=str(cls.state),
		                     MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		isolation = patch.dict(os.environ, env, clear=True)
		isolation.start()
		cls.addClassCleanup(isolation.stop)
		cls.m = tkit.load("master", folder=folder, register=True)
		cls.sf = cls.m.PC.state_files()

	def setUp(self):
		shutil.rmtree(self.state, ignore_errors=True)
		self.state.mkdir()
		self.live = Path(self.m.INBOX)
		self.cursor = self.state / "master-inbox.cursor"
		for name, value in (("session_pid", 41), ("master_blocks", None), ("live_lock", None)):
			p = patch.object(self.m, name, return_value=value)
			p.start()
			self.addCleanup(p.stop)

	def overwrite(self, cursor=5, rows=2):
		"""An inbox that was written over: ROWS handled rows, the cursor of the longer file that was there, 100 archived posts."""
		self.sf.rewrite_jsonl(str(self.live), [dict(ROW, handled=True)] * rows)
		self.cursor.write_text(str(cursor))
		Path(str(self.live) + ".offset").write_text("100")

	def quiet(self, call, *args):
		with contextlib.redirect_stdout(io.StringIO()) as out:
			result = call(*args)
		return result, out.getvalue()

	def assert_repaired(self, rows, cursor=5):
		posts, cur = self.m.read_inbox()
		self.assertEqual(cur, 0)
		self.assertEqual(len(posts), rows)
		self.assertFalse(any(p.get("handled") for p in posts))
		self.assertEqual(sum("INBOX ALARM" in p["text"] for p in posts), 1)
		self.assertGreater(posts[0]["inbox_id"], 100 + cursor)
		return posts

	def test_inbox_shows_all_rows_and_one_alarm(self):
		self.overwrite()
		_, out = self.quiet(self.m.inbox)
		self.assertNotIn("inbox empty", out)
		self.assertEqual(out.count("INBOX ALARM"), 1)
		posts = self.assert_repaired(3)
		self.quiet(self.m.ack, posts[-1]["inbox_id"])
		self.assertEqual(self.cursor.read_text(), "3")
		self.assertIn("inbox empty", self.quiet(self.m.inbox)[1])

	def test_ack_leaves_a_valid_cursor(self):
		self.overwrite()
		self.quiet(self.m.ack, 101)
		self.assertLessEqual(int(self.cursor.read_text()), 3)

	def test_cut_to_nothing(self):
		self.cursor.write_text("5")
		Path(str(self.live) + ".offset").write_text("100")
		self.assert_repaired(1)

	def test_post_is_not_swallowed(self):
		self.overwrite(cursor=3)
		n, _ = self.quiet(self.m.post, "agent", "new")
		posts = self.assert_repaired(4, 3)
		self.assertEqual((posts[-1]["text"], posts[-1]["inbox_id"]), ("new", n))

	def test_numbers_never_go_back(self):
		for _ in range(6):
			n, _out = self.quiet(self.m.post, "agent", "a")
		self.cursor.write_text("3")
		self.sf.rewrite_jsonl(str(self.live), [ROW])
		new, _ = self.quiet(self.m.post, "agent", "b")
		self.assertGreater(new, n)

	def test_dry_run_shows_all_and_writes_nothing(self):
		self.overwrite()
		before = self.live.read_bytes(), self.cursor.read_text()
		with contextlib.redirect_stderr(io.StringIO()) as err:
			posts, cur = self.m.read_inbox(dry_run=True)
		self.assertEqual((cur, len(posts), any(p.get("handled") for p in posts)), (0, 2, False))
		self.assertIn("INBOX ALARM", err.getvalue())
		self.assertEqual((self.live.read_bytes(), self.cursor.read_text()), before)

	def test_drop_repairs_first(self):
		self.overwrite()
		from smk.session import inbox
		self.quiet(inbox.drop, [999])
		self.assertEqual(self.cursor.read_text(), "0")

	def test_auto_ack_repairs_first(self):
		self.overwrite()
		self.quiet(self.m.ack_matching, "task-loop", "T1")
		self.assertEqual(self.cursor.read_text(), "0")

	def test_hook_notice(self):
		from smk.hooks import main_context
		with patch.object(main_context, "_is_master_session", return_value=True):
			self.overwrite()
			self.assertIn("3 unread", main_context.unread_inbox_notice())
			self.overwrite()
			self.live.unlink()
			self.assertIn("1 unread", main_context.unread_inbox_notice())

	def test_append_of_another_process(self):
		"""A post into another project's inbox (heavy-run notice, job queue) repairs it first."""
		self.overwrite(cursor=3)
		self.sf.append_inbox(str(self.live), dict(ROW, text="other", ts="2001-01-02T12:00:00Z", project_id="home", pid=None))
		self.assert_repaired(4, 3)

	def test_pending_archive_is_left_alone(self):
		self.overwrite()
		Path(str(self.live) + ".pending").write_text("{}")
		self.assertFalse(self.sf.heal_inbox(str(self.live)))
		self.assertEqual(self.cursor.read_text(), "5")

	def test_outside_appends_use_append_inbox(self):
		for rel in ("smk/jobqueue/machine_runs.py", "smk/jobqueue/service.py"):
			text = (Path(tkit.KIT) / rel).read_text(encoding="utf-8")
			self.assertIn('append_inbox(os.path.join(', text, rel)
			self.assertNotRegex(text, r'append_jsonl\([^\n]*master-inbox')


if __name__ == "__main__":
	unittest.main(verbosity=2)

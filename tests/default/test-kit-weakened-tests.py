#!/usr/bin/env python3
"""The warning about existing tests that an agent job weakens without being asked."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
sys.path.insert(0, str(KIT))
from smk.agents import test_changes  # noqa: E402

DATE = "\t2026-12-23 10:00:00"
EPOCH = "\t1970-01-01 01:00:00"
NAME = "tests/test_a.py"


def patch(*lines, old=NAME, new=None, hunk="@@ -1 +1 @@", old_time="", new_time=""):
	"""-> one file of a unified diff."""
	new = old if new is None else new
	side = lambda name, letter: name if name == "/dev/null" else letter + "/" + name
	return "--- %s%s\n+++ %s%s\n%s\n%s\n" % (side(old, "a"), old_time, side(new, "b"), new_time, hunk, "\n".join(lines))


class Job(unittest.TestCase):
	"""A job work folder."""

	def setUp(self):
		"""Make a work folder and a run entry."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.work = Path(tmp.name)
		self.entry = dict(agent="job", work_dir=str(self.work))

	def write(self, name, *files):
		"""Write a file into the work folder."""
		(self.work / name).write_text("".join(files), encoding="utf-8")

	def line(self, *files):
		"""-> the warning for one patch made of FILES."""
		self.write("job.patch", *files)
		return test_changes.weakened_tests(self.entry)


class Matching(Job):
	"""What counts as a test file, a counted line and a loss."""

	def test_test_files(self):
		"""Files are recognised as tests by folder and name."""
		for name, is_test in (("tests/check.py", True), ("test/check.c", True), ("x/test-one.sh", True), ("x/test_one.py", True),
		                      ("src/OneTest.java", True), ("src/main.py", False), ("contest_x.py", False), ("latest/a.py", False)):
			with self.subTest(name):
				self.assertEqual(bool(self.line(patch("-assert a", old=name))), is_test)

	def test_counted_lines(self):
		"""Assert lines and test definitions are counted."""
		for text, counted in (("assert a", True), ("self.assertEqual(a, 1)", True), ("assertTrue(a);", True), ('fail("no");', True),
		                      ("def test_one(self):", True), ("async def test_one():", True), ("@Test", True), ("void testOne() {", True),
		                      ("public void testOne()", True), ("# we assert this", False), ("// assert a", False), (" * assert a", False),
		                      ("/* assert a */", False), ("print(a)", False), ("failure = 1", False)):
			with self.subTest(text):
				self.assertEqual(bool(self.line(patch("-\t" + text, "+\tpass"))), counted)

	def test_counts_and_names(self):
		"""The warning gives the counts and the file names."""
		line = self.line(patch("-def test_one(self):", "-\tself.assertEqual(a, 1)", "+\tpass"))
		self.assertEqual(line, "WARNING: job weakens existing tests (no brief found to compare): "
		                 "a/tests/test_a.py in job.patch (assert lines -1 +0, test cases -1 +0)")
		self.assertIn("assert lines -0 +0, test cases -1 +0", self.line(patch("-def test_one(self):")))

	def test_quiet(self):
		"""Changes that weaken nothing give no warning."""
		for case, files in {
				"changed": (patch("-def test_old():", "+def test_new():", "-\tassert a == 1", "+\tassert a == 2"),),
				"new file": (patch("+assert a", old="/dev/null", new=NAME),),
				"moved": (patch("-def test_one():", "-\tassert a"), patch("+def test_one():", "+\tassert a", old="tests/test_b.py")),
				"moved into a new file": (patch("-def test_one():", "-\tassert a"),
				                          patch("+def test_one():", "+\tassert a", old="/dev/null", new="tests/test_b.py")),
				"renamed, plain diff": (patch("-def test_one():", "-\tassert a", hunk="@@ -1,2 +0,0 @@", old_time=DATE, new_time=EPOCH),
				                        patch("+def test_one():", "+\tassert a", old="tests/test_b.py", old_time=EPOCH, new_time=DATE)),
				"renamed shell test": (patch("-[ -f out ]", old="tests/a.sh", hunk="@@ -1 +0,0 @@", new_time=EPOCH),
				                       patch("+[ -f out ]", old="tests/b.sh", old_time=EPOCH)),
				"renamed with a rename header": (patch("-import os", "+import re", new="tests/test_b.py"),),
				"emptied, not deleted": (patch("-x = 1", hunk="@@ -1 +0,0 @@", new_time=DATE),),
				"comment": (patch("-# we assert this", "+# checked here"),),
				"nothing": (),
		}.items():
			with self.subTest(case):
				self.assertEqual(self.line(*files), "")

	def test_a_move_covers_only_what_it_moves(self):
		"""Moved lines cover only as many removals as were added."""
		line = self.line(patch("-assert a", "-assert b"), patch("+assert a", old="tests/test_b.py"))
		self.assertIn("test_a.py in job.patch (assert lines -1 +0", line)
		# one added line covers one removal, and a line a file keeps covers no removal elsewhere
		line = self.line(patch("-assert a"), patch("-assert a", old="tests/test_b.py"), patch("+assert a", old="tests/test_c.py"))
		self.assertEqual(line.count(" in job.patch"), 1)
		line = self.line(patch("-assert a", old="tests/test_b.py"), patch("-assert a", "+  assert a"))
		self.assertIn("test_b.py in job.patch", line)

	def test_deletions(self):
		"""Deleted test files are recognised in each diff form."""
		for case, text in {
				"epoch date": patch("-[ -f out ]", hunk="@@ -1 +0,0 @@", old_time=DATE, new_time=EPOCH),
				"west of Greenwich": patch("-[ -f out ]", hunk="@@ -1 +0,0 @@", new_time="\t1969-12-31 19:00:00"),
				"null side": patch("-[ -f out ]", new="/dev/null", hunk="@@ -1 +0,0 @@"),
				"with asserts": patch("-assert a", hunk="@@ -1 +0,0 @@", new_time=EPOCH),
		}.items():
			with self.subTest(case):
				self.assertIn("test_a.py in job.patch (deleted, ", self.line(text))

	def test_removed_line_that_looks_like_a_header(self):
		"""A removed line that looks like a diff header is counted."""
		self.assertIn("-1 +0", self.line(patch("--- old comment", "-assert a")))
		self.assertIn("-1 +0", self.line(patch("-assert a", "--- the last line")))
		self.assertEqual(self.line(patch("-assert a", old="tests/x.py"), patch("-assert b", old="src/main.py")).count(" in "), 1)

	def test_every_patch_counts(self):
		"""Every patch of the job is checked."""
		self.write("a.patch", patch("+# note"))
		self.write("b.patch", patch("-x", new="/dev/null", hunk="@@ -1 +0,0 @@"))
		self.assertIn("test_a.py in b.patch (deleted, ", test_changes.weakened_tests(self.entry))

	def test_more_than_five(self):
		"""Only five files are named, the rest counted."""
		files = [patch("-assert a%d" % i, old="tests/test_%d.py" % i) for i in range(6)]
		self.assertNotIn(" more", self.line(*files[:5]))
		line = self.line(*files)
		self.assertTrue(line.endswith(" and 1 more"))
		self.assertEqual(line.count(" in job.patch"), 5)


class Briefs(Job):
	"""Which briefs silence a file."""

	def test_brief_files(self):
		"""A brief that names the file silences its warning."""
		loss = patch("-assert a")
		for name, text, quiet in (("brief.md", "update test_a.py.", True), ("brief-2.md", "`tests/test_a.py`", True),
		                          ("brief.md", "run mytest_a.py", False), ("brief.md", "x.test_a.py", False), ("brief.md", "test_aXpy", False),
		                          ("brief.md", "test_a.py.orig", False), ("brief.md", "test_a.py-old", False),
		                          ("brief.patch", "test_a.py", False), ("notes.md", "test_a.py", False)):
			with self.subTest(name=name, text=text):
				for old in self.work.iterdir():
					old.unlink()
				self.write(name, text)
				self.assertEqual(self.line(loss) == "", quiet)

	def test_registered_brief_and_every_run(self):
		"""The registered brief and the briefs of every run are read."""
		elsewhere = self.work / "sub"
		elsewhere.mkdir()
		(elsewhere / "asked.md").write_text("change test_a.py", encoding="utf-8")
		self.entry["brief_path"] = str(elsewhere / "asked.md")
		self.assertEqual(self.line(patch("-assert a")), "")
		self.entry["brief_path"] = str(elsewhere / "missing.md")
		self.assertIn("no brief found", self.line(patch("-assert a")))
		test_changes.keep_brief(self.work, "First run.")
		test_changes.keep_brief(self.work, "Follow-up: change test_a.py")
		self.assertEqual(self.line(patch("-assert a")), "")
		self.assertIn("First run.", (self.work / "brief-runs.md").read_text(encoding="utf-8"))


class Publishing(Job):
	"""Whatever lies in the work folder, the check ends and never fails."""

	def report(self, ago=0, **row):
		"""-> what report() prints for a run of ten minutes that ended AGO seconds ago."""
		ended = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))
		out = io.StringIO()
		with contextlib.redirect_stderr(out):
			test_changes.report(self.entry, dict(dict(seconds=600, ended=ended), **row))
		return out.getvalue()

	def test_window_of_the_run(self):
		"""Only patches written during the run are checked."""
		self.write("job.patch", patch("-assert a"))
		self.assertIn("WARNING", self.report())
		os.utime(self.work / "job.patch", (time.time() - 3600,) * 2)
		self.assertEqual(self.report(), "")
		os.utime(self.work / "job.patch", (time.time() - 300,) * 2)
		self.assertIn("WARNING", self.report())	# written during the run
		os.utime(self.work / "job.patch", (time.time() - 603,) * 2)
		self.assertIn("WARNING", self.report())	# the few seconds of slack before the start
		os.utime(self.work / "job.patch", (time.time() - 3600,) * 2)
		self.assertIn("WARNING", self.report(seconds=None))
		self.assertIn("WARNING", self.report(ago=3500))	# a saved run published later: the window ends with the run

	def test_silent_and_safe(self):
		"""Nothing to check is silent and bad bytes do no harm."""
		self.assertEqual(self.report(), "")
		(self.work / "x.patch").write_bytes(b"--- a/tests/test_a.py\n+++ b/tests/test_a.py\n@@ -1 +1 @@\n-assert '\xff'\n")
		self.assertIn("WARNING", self.report())
		(self.work / "dir.patch").mkdir()
		self.assertIn("WARNING", self.report())
		self.entry["work_dir"] = str(self.work / "missing")
		self.assertEqual(self.report(), "")
		self.entry["work_dir"] = str(self.work)
		with mock.patch.object(test_changes, "weakened_tests", side_effect=RuntimeError):
			self.assertEqual(self.report(), "")
		self.assertEqual(self.report(ended=None), "")
		test_changes.keep_brief(self.work / "missing", "x")

	def test_an_unreadable_file_skips_only_itself(self):
		"""A file that cannot be read is skipped alone."""
		self.write("a.patch", patch("-assert b"))
		self.write("brief-x.md", "change test_a.py")
		self.write("job.patch", patch("-assert a"))
		opened = test_changes.PC.text_open

		def refuse(path, *args, **kwargs):
			"""Refuse every file but the patch."""
			if os.path.basename(path) != "job.patch":
				raise PermissionError(path)
			return opened(path, *args, **kwargs)

		with mock.patch.object(test_changes.PC, "text_open", refuse):
			self.assertIn("test_a.py in job.patch", self.report())

	def test_size_limit(self):
		"""Files over the size limit are not read."""
		self.write("job.patch", patch("-assert a"))
		with mock.patch.object(test_changes, "LIMIT", 10):
			self.assertEqual(self.report(), "")
		with mock.patch.object(test_changes, "LIMIT", (self.work / "job.patch").stat().st_size):
			self.write("brief.md", "change test_a.py" + " " * 500)
			self.assertIn("no brief found", self.report())

	@unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
	def test_named_pipes_are_not_opened(self):
		"""Named pipes are skipped."""
		for name in ("brief-x.md", "brief-runs.md", "x.patch", "asked.md"):
			os.mkfifo(self.work / name)
		self.entry["brief_path"] = str(self.work / "asked.md")
		test_changes.keep_brief(self.work, "x")
		self.assertEqual(self.report(), "")
		self.write("job.patch", patch("-assert a"))
		self.assertIn("WARNING", self.report())


if __name__ == "__main__":
	unittest.main()

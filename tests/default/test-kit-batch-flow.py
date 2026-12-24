#!/usr/bin/env python3
"""`master.py batch run / test / passed / install` and the trial merge of `batch add`: joint copy, conflicts, one test once,
the size limit, the install lock and running again on the present project. Temp folders only.
Usage: python3 -I test-kit-batch-flow.py [KIT_ROOT]"""
import json
import os
import shutil
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, PROJ, PY, STATE, T, run, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


class Flow(BatchCase):
	"""Joining, testing and installing a batch."""
	def test_join_pass_and_install_lock(self):
		"""A joined and passed batch installs once, under the lock."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "other.py", None, "B = 1\n")
		out = self.joined()
		self.assertEqual(out.count("test passed"), 1, out)	# both changes name the same test: it runs once
		self.assertIn("no review", self.ok("batch", "review", "1"))
		self.ok("batch", "passed", "1")
		tkit.write(os.path.join(self.joint(), "other.py"), "B = 2\n")
		self.assertIn("counts as untested", self.fail_with("batch", "install", "1"))
		self.assertFalse(os.path.exists(os.path.join(PROJ, "other.py")))
		self.ok("batch", "test", "1", "--all")
		self.ok("batch", "passed", "1")
		self.ok("batch", "install", "1")
		self.assertIn("return 'y'", tkit.read(os.path.join(PROJ, "calc.py")))
		self.assertEqual(tkit.read(os.path.join(PROJ, "other.py")), "B = 2\n")

	def test_trial_conflict_and_set_aside(self):
		"""A change that does not fit is reported and can be set aside."""
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.assertIn("b does not fit", self.change("b", "calc.py", "return 'x'", "return 'z'"))
		self.change("bad", "calc.py", "a + b", "a - b")
		out = self.joined()
		self.assertIn("does not fit: b", out)
		self.assertIn("set aside: bad", out)
		record = self.batches()
		self.assertEqual([c["job"] for c in record["2"]["changes"]], ["bad"])
		self.assertEqual(record["1"]["state"], "repair")
		self.assertIn("repair", self.fail_with("batch", "passed", "1"))
		self.assertIn("faults.md", self.ok("batch", "repair", "1"))
		self.ok("batch", "fixed", "1", "1")
		self.ok("batch", "passed", "1")

	def test_size_limit_splits_by_files(self):
		"""A batch over the size limit is split between files."""
		self.config(max_lines=2)
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "other.py", None, "B = 1\n")
		self.change("c", "calc.py", "return a + b", "return b + a")
		self.assertIn("size limit: b go into batch 2", self.joined())

	def test_patch_that_leaves_the_project(self):
		"""A patch that reaches outside the project is refused."""
		tkit.write(os.path.join(T, "evil.patch"), "--- a/x.py\n+++ b/x.py\n@@ -0,0 +1 @@\n+x\n")
		self.ok("batch", "add", "evil", "--patch", os.path.join(T, "evil.patch"))
		tkit.write(os.path.join(T, "evil.patch"), "--- a/../../../calc.py\n+++ b/../../../calc.py\n@@ -1 +1 @@\n-x\n+y\n")
		self.ok("batch", "start", "--now")	# the patch changed after it was listed
		run("batch", "run", "1")
		self.assertIn("return a + b", self.text("calc.py"))

	def test_a_path_through_a_symlink_is_refused_or_named(self):
		"""Refused by `add` before the list is written; a link made later is a fault of that change; never a traceback."""
		tkit.write(os.path.join(PROJ, "real", "x.py"), "A = 0\n")
		self.addCleanup(shutil.rmtree, os.path.join(PROJ, "real"), ignore_errors=True)
		link = os.path.join(PROJ, "link")
		self.addCleanup(lambda: os.path.islink(link) and os.remove(link))
		patch = os.path.join(T, "s.patch")
		tkit.write(patch, "--- a/link/x.py\n+++ b/link/x.py\n@@ -1 +1 @@\n-A = 0\n+A = 1\n")
		try:
			os.symlink("real", link)
		except OSError:
			self.skipTest("no symlinks here")
		out = self.fail_with("batch", "add", "s", "--patch", patch)
		self.assertIn("symlink in target path", out)
		self.assertNotIn("Traceback", out)
		self.assertFalse(os.path.exists(os.path.join(STATE, "batches.json")))
		os.remove(link)
		shutil.copytree(os.path.join(PROJ, "real"), link)
		self.ok("batch", "add", "s", "--patch", patch)
		shutil.rmtree(link)
		os.symlink("real", link)
		out = self.change("b", "other.py", None, "B = 1\n")
		self.assertIn("trial merge: s: symlink in target path", out)
		self.assertNotIn("trial merge: s does not fit", out)	# one line per change
		self.assertNotIn("Traceback", out)
		out = self.joined()
		self.assertIn("does not fit: s: ", out)
		self.assertNotIn("Traceback", out)
		self.assertEqual((self.state(), [f["job"] for f in self.open_faults()]), ("repair", ["s"]))

	def test_marker_text_inside_a_line_is_no_conflict(self):
		"""Marker characters inside a line are not taken for a conflict."""
		self.change("a", "calc.py", "return 'x'", "return '<<<<<<< ours'  # >>>>>>> theirs")
		self.joined()
		self.assertEqual(self.state(), "joined")

	def test_results_belong_to_the_content(self):
		"""Test results count only for the content that was tested."""
		self.two()
		self.joined()
		self.ok("batch", "fault", "1", "a", "calc.py", "wrong")
		self.ok("batch", "repair", "1")
		self.edit("calc.py", "return a + b", "return 999")
		self.ok("batch", "fixed", "1", "1")
		self.assertIn("tests not passed", self.fail_with("batch", "passed", "1"))
		self.assertIn("test FAILED", self.ok("batch", "test", "1"))
		self.assertEqual(self.state(), "repair")
		self.assertEqual([f["source"] for f in self.open_faults()], ["test"])
		self.edit("calc.py", "return 999", "return a + b")
		self.assertIn("test passed", self.ok("batch", "test", "1"))
		self.assertEqual(self.state(), "joined")
		self.assertNotIn("test passed", self.ok("batch", "test", "1"))
		self.assertIn("test passed", self.ok("batch", "test", "1", "--all"))

	def test_task_list_after_install(self):
		"""Installing updates the task list."""
		self.ok("t-add", "--title", "one", "text")
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		data["batches"]["1"]["changes"][0]["tasks"] = [1]
		tkit.write(path, json.dumps(data))
		self.joined()
		self.ok("batch", "passed", "1")
		self.ok("batch", "install", "1")
		self.assertIn("joint review: passed (batch 1, ", self.ok("t-list"))

	def test_full_run(self):
		"""The full test run is needed and its failure is recorded."""
		self.two()
		self.joined()
		record = os.path.join(STATE, "batches.json")
		late_fault = ("import json\np = %r\nd = json.load(open(p))\n"
		              "d['batches']['1']['faults'] = [{'id': 9, 'job': 'a', 'place': 'calc.py', 'text': 'late', 'source': 'review', 'open': True}]\n"
		              "json.dump(d, open(p, 'w'))\n") % record
		saved = tkit.read(record)
		for name, script in (("fault", late_fault), ("change", "open(%r, 'a').write('# late')\n" % os.path.join(self.joint(), "calc.py"))):
			with self.subTest("during the full run: a " + name):
				tkit.write(os.path.join(T, "full.py"), script)
				out = self.fail_with("batch", "passed", "1", "--full", '"%s" -I -B "%s"' % (PY, os.path.join(T, "full.py").replace("\\", "/")))
				self.assertIn("came in meanwhile", out)
				self.assertNotEqual(self.state(), "passed")
				tkit.write(record, saved)
		self.ok("batch", "test", "1", "--all")
		self.assertIn("full run failed", self.fail_with("batch", "passed", "1", "--full", '"%s" -c "raise SystemExit(1)"' % PY))
		self.assertEqual(self.state(), "repair")

	def test_project_moved_on_and_half_install(self):
		"""A project that changed meanwhile and a half done install are handled."""
		self.two()
		self.joined()
		self.assertIn("already joined", self.fail_with("batch", "run", "1"))
		self.ok("batch", "passed", "1")
		tkit.write(os.path.join(PROJ, "calc.py"), "# someone else\n" + self.text("calc.py"))
		self.assertIn("--again", self.fail_with("batch", "install", "1"))
		self.assertFalse(os.path.exists(os.path.join(PROJ, "other.py")))
		self.ok("batch", "run", "1", "--again")
		self.ok("batch", "passed", "1")
		tkit.write(os.path.join(PROJ, "other.py"), "B = 1\n")	# as after a stop behind the first file
		self.ok("batch", "install", "1")
		self.assertEqual(self.state(), "installed")
		self.assertIn("return 'y'", self.text("calc.py"))
		self.assertIn("# someone else", self.text("calc.py"))

	def test_again_over_a_conflict_leaves_an_open_fault(self):
		"""Running again over a conflict keeps an open fault."""
		self.two()
		self.joined()
		tkit.write(os.path.join(PROJ, "calc.py"), self.text("calc.py") + "# someone else\n")
		run("batch", "run", "1", "--again")
		self.assertIn("<<<<<<< ours", tkit.read(os.path.join(self.joint(), "calc.py")))
		self.fail_with("batch", "passed", "1")
		self.fail_with("batch", "install", "1")
		self.assertNotIn("<<<<<<<", self.text("calc.py"))

	def test_again_applies_a_change_that_fits_now(self):
		"""Running again applies a change that fits by then."""
		tkit.write(os.path.join(PROJ, "other.py"), "B = 5\n")
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		path = os.path.join(T, "b.patch")
		tkit.write(path, "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-B = 0\n+B = 1\n")
		self.ok("batch", "add", "b", "--patch", path, "--test", self.test)
		self.assertIn("does not fit: b", self.joined())
		tkit.write(os.path.join(PROJ, "other.py"), "B = 0\n")
		self.ok("batch", "run", "1", "--again")
		self.assertEqual(tkit.read(os.path.join(self.joint(), "other.py")), "B = 1\n")
		self.ok("batch", "passed", "1")

	def test_size_limit_edges(self):
		"""The size limit applies only above the set number of lines."""
		self.two()	# 2 and 1 changed lines
		self.config(max_lines=3)
		self.assertNotIn("size limit", self.joined())

	def test_no_size_limit(self):
		"""A size limit of zero means no limit."""
		self.two()
		self.config(max_lines=0)
		self.assertNotIn("size limit", self.joined())


if __name__ == "__main__":
	unittest.main()

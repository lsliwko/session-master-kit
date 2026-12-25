#!/usr/bin/env python3
"""`master.py batch check`: the check of the new lines of a change and what its copy leaves out.
Temp folders only. Usage: python3 -I test-kit-batch-check.py [KIT_ROOT]"""
import difflib
import json
import os
import shutil
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, PROJ, PY, STATE, T, run, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


class Check(BatchCase):
	"""The check of the new lines of a change."""
	def test_check_lists_unnoticed_breaks(self):
		"""A break that no test notices is listed."""
		tkit.write(os.path.join(PROJ, "calc.py"), "def add(a, b):\n\treturn a + b\n")
		self.change("a", "calc.py", "return a + b", "if a == 0:\n\t\treturn b\n\treturn a + b")
		out = self.ok("batch", "check", "a")
		self.assertIn("calc.py:2", out)	# the test never calls add with 0
		ident = out.split(" calc.py:2")[0].split()[-1]
		self.ok("batch", "check", "a", "--harmless", ident, "same result")
		self.assertIn("harmless %s: same result" % ident, self.ok("batch", "check", "a"))

	def test_copies_leave_out_what_is_ignored(self):
		"""The check copy leaves out the ignored folders."""
		tkit.write(os.path.join(PROJ, "big", "blob"), "x")
		tkit.write(os.path.join(PROJ, "session-master-kit", "session-master-config.json"),
		           json.dumps({"batch": {"auto_check": False}, "copies": {"dir": os.path.join(T, "cache", "copies"), "ignore": ["big"]}}))
		tkit.write(os.path.join(PROJ, "test_calc.py"), "import os, sys\nassert not os.path.exists('big')\nsys.path.insert(0, os.getcwd())\nimport calc\nassert calc.add(2, 3) == 5\n")
		if os.name != "nt":
			os.symlink("nowhere", os.path.join(PROJ, "broken"))
		try:
			self.change("a", "calc.py", "return 'x'", "return 'y'")
			self.ok("batch", "check", "a")
		finally:
			shutil.rmtree(os.path.join(PROJ, "big"))
			if os.path.islink(os.path.join(PROJ, "broken")):
				os.remove(os.path.join(PROJ, "broken"))

	def check_project(self, body, tests, command='pass'):
		"""A change that makes BODY of calc.py; TESTS: {name: lines after the path setup}."""
		tkit.write(os.path.join(PROJ, "calc.py"), "A = 0\n")
		os.remove(os.path.join(PROJ, "test_calc.py"))
		for name, lines in tests.items():
			tkit.write(os.path.join(PROJ, name), "import os, sys\nsys.path.insert(0, os.getcwd())\n" + lines)
			self.addCleanup(os.remove, os.path.join(PROJ, name))
		path = os.path.join(T, "a.patch")
		tkit.write(path, "".join(difflib.unified_diff(["A = 0\n"], body.splitlines(True), "a/calc.py", "b/calc.py")))
		self.ok("batch", "add", "a", "--patch", path, "--test", '"%s" -I -B -c "%s"' % (PY, command))

	def test_check_runs_the_covering_tests_only(self):
		"""Only the tests that cover the change are run."""
		log = os.path.join(T, "ran")
		if os.path.exists(log):
			os.remove(log)
		note = "open(%r, 'a').write('%%s ')\n" % log
		self.check_project("A = 0\nB = 1\nC = 1\n", {"test_one.py": note % "one" + "import calc\nassert calc.B == 1\n",
		                                              "test_two.py": note % "two" + "import calc\nassert calc.C == 1\n",
		                                              "test_unrelated.py": note % "unrelated"},
		                   "open(%r, 'a').write('whole ')" % log.replace("\\", "/"))
		self.assertIn(" 0 not noticed", self.ok("batch", "check", "a"))	# each break is caught by one of the two
		ran = tkit.read(log).split()
		self.assertNotIn("unrelated", ran)
		self.assertGreater(ran.count("one"), 2)
		self.assertEqual(ran.count("whole"), 1)	# the change's own command: once before the breaks, not for each

	def test_check_survivor_after_a_caught_break_and_harmless(self):
		"""A surviving break is listed after a caught one until it is recorded as harmless."""
		self.check_project("A = 0\nB = 1\nC = 1\n", {"test_one.py": "import calc\nassert calc.B == 1\n"})
		out = self.ok("batch", "check", "a")
		self.assertIn("calc.py:3", out)
		self.assertNotIn("calc.py:2", out)
		for ident in [line.split()[0] for line in out.splitlines() if "calc.py:3" in line]:
			self.ok("batch", "check", "a", "--harmless", ident, "unused")
		out = self.ok("batch", "check", "a")
		self.assertIn(" 0 not noticed", out)

	def test_check_restores_a_broken_file_before_the_next(self):
		"""Each broken file is restored before the next break."""
		self.check_project("A = 0\nB = 1\n", {"test_one.py": "import calc\nassert calc.B == 1\n"})
		path = os.path.join(T, "a.patch")
		tkit.write(path, tkit.read(path) + "".join(difflib.unified_diff([], ["C = 1\n"], "/dev/null", "b/unused.py")))
		self.ok("batch", "add", "a", "--patch", path, "--test", '"%s" -I -B -c "pass"' % PY)
		out = self.ok("batch", "check", "a")
		self.assertIn("unused.py:1", out)	# still broken calc.py would make every later break look noticed
		self.assertNotIn("calc.py:2", out)

	def test_check_stops_on_failing_tests_time_and_template(self):
		"""Failing tests, the time limit and a bad command template stop the check."""
		self.check_project("A = 0\nB = 1\n", {"test_one.py": "import calc\nassert calc.B == 2\n"})
		self.assertIn("fail without any break", self.fail_with("batch", "check", "a"))
		tkit.write(os.path.join(PROJ, "test_one.py"), "import os, sys\nsys.path.insert(0, os.getcwd())\nimport calc\n")
		self.config(check_minutes=0)
		self.assertIn("TIME LIMIT", self.ok("batch", "check", "a"))
		self.config(check_test='"%s" -I -B -c "raise SystemExit(1)" {test}' % PY)
		self.assertIn("fail without any break", self.fail_with("batch", "check", "a"))

	def test_add_starts_the_check(self):
		"""Adding a change starts its check when auto_check is on."""
		self.config(auto_check=True)
		self.assertIn("check of the new lines runs", self.change("a", "calc.py", "return 'x'", "return 'y'"))
		log = os.path.join(STATE, "batch-check", "a.log")
		self.ok("proc-wait", "--file", log, "--match", "not noticed", "--timeout", "300")	# it writes into the state of this test
		self.ok("batch", "check", "a")
		self.assertIn("check: 1 break(s) not noticed", self.ok("batch"))


if __name__ == "__main__":
	unittest.main()

#!/usr/bin/env python3
"""Tests for tests/run-parallel.py: suite parsing, sandbox isolation, clean-up after pass / fail / timeout, result files, --jobs handling.
Usage: python3 -I test-kit-parallel-test-runner.py [KIT_ROOT]"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RP = tkit.load_path("run_parallel", os.path.join(HERE, "run-parallel.py"))


class Parallel(unittest.TestCase):
	"""The runner on a tiny fake kit with three test files."""

	def setUp(self):
		"""Build a fake kit with a passing, a failing and a hanging test file and a temp root to watch."""
		self.base = tempfile.mkdtemp(prefix="kitpar-")
		self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
		self.kit = os.path.join(self.base, "kit")
		os.makedirs(os.path.join(self.kit, "tests"))
		os.makedirs(os.path.join(self.kit, "benchmark", "results"))
		t = lambda n, body: open(os.path.join(self.kit, "tests", n), "w").write(body)
		t("a-pass.py", "import os,sys\nprint('ok', os.environ['HOME'] != %r, sys.argv[1:])\n" % os.path.expanduser("~"))
		t("b-fail.py", "import sys\nprint('boom')\nsys.exit(3)\n")
		self.tmp = os.path.join(self.base, "tmp")
		os.makedirs(self.tmp)

	def runner(self, out=None, timeout=20):
		"""Return a Runner over the fake kit with its root inside self.tmp."""
		return RP.Runner(self.kit, 2, timeout, out, self.tmp)

	def test_signal_guard(self):
		"""Only a live child can reach the signal sender, even when its PID is retained after wait."""
		guard = tkit.load_path("guard_signals", os.path.join(HERE, "guard_signals.py"))
		with patch.object(os, "kill") as send, patch.object(subprocess.Popen, "__init__", subprocess.Popen.__init__):
			guard.install()
			for pid in (42, os.getpid(), 0, -1):
				with self.assertRaises(AssertionError):
					os.kill(pid, signal.SIGTERM)
			send.assert_not_called()
			with subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE) as child:
				os.kill(child.pid, signal.SIGTERM)
				child.communicate(b"\n")
				with self.assertRaises(AssertionError):
					os.kill(child.pid, signal.SIGTERM)
				send.assert_called_once_with(child.pid, signal.SIGTERM)

	def test_detached_fixture_signal(self):
		"""A detached PID needs a current command naming this exact fixture."""
		pc = tkit.load("platform_compat")
		pid = os.getpid() + 1
		with patch.object(tkit, "load", return_value=pc), patch.object(pc, "command_line_of") as command, \
		     patch.object(os, "kill") as send:
			for cmd in (None, self.tmp + "-other"):
				command.return_value = cmd
				self.assertFalse(tkit.signal_fixture(pid, signal.SIGTERM, self.tmp))
			send.assert_not_called()
			command.return_value = "python " + os.path.join(self.tmp, "watch.py")
			self.assertTrue(tkit.signal_fixture(pid, signal.SIGTERM, self.tmp))
			send.assert_called_once_with(pid, signal.SIGTERM)

	def test_runner_installs_signal_guard(self):
		"""An out-of-range PID is safe even if a runner omits the guard."""
		with open(os.path.join(self.kit, "tests", "signal-check.py"), "w") as f:
			f.write("import os, signal\nos.kill(1 << 64, signal.SIGTERM)\n")
		r = self.runner()
		self.addCleanup(r.cleanup)
		rc, _, output = r.run_one("signal-check.py", ["-I"], [])
		self.assertNotEqual(rc, 0)
		self.assertIn("not a live test child", output)

	def test_parse_suite(self):
		"""python3 calls with $P / $HERE paths, flags and arguments are found; comments, repeats and the runner itself are not."""
		text = '# python3 "$P/tests/x.py"\npython3 -I "$P/tests/a.py" "$P" -v 2>&1 | tail -3; ok\npython3 "$HERE/b.py" "$P" --mock\n' \
		       'python3 -I "$P/tests/a.py"\npython3 -I "$P/tests/integration/run.py" --list\nT=$(python3 -I "$HERE/run-parallel.py" --run-folder $$)\n'
		self.assertEqual(RP.parse_suite(text), [("a.py", ["-I"], ["$P", "-v"]), ("b.py", [], ["$P", "--mock"])])

	def test_default_jobs(self):
		"""Limit the pool to the device budget."""
		self.assertTrue(1 <= RP.default_jobs() <= (8 if os.name == "nt" else 12))
		self.assertEqual(RP.default_jobs(), tkit.worker_count())

	def test_shared_registry(self):
		"""Starting another sandbox must not replace the registry used by a running one."""
		registry = RP._providers()
		self.assertIs(RP._providers(), registry)

	def test_load_gate(self):
		"""Do not charge a busy device's wait to the next file."""
		with patch.dict(os.environ, SMK_TEST_MAX_LOAD="4"), \
		     patch.object(os, "getloadavg", create=True, side_effect=[(4, 0, 0), (3, 0, 0)]), \
		     patch.object(time, "sleep") as pause:
			tkit.wait_for_capacity(lambda: False)
			pause.assert_called_once()
			tkit.wait_for_capacity(lambda: True)

	def test_unit_shards(self):
		"""Partition nested suites without losing or repeating methods and aggregate a failure once."""
		suite = unittest.defaultTestLoader.loadTestsFromTestCase(type(self))
		cases = []
		for part in ("0/2", "1/2"):
			with patch.dict(os.environ, SMK_UNIT_SHARD=part):
				cases.extend(tkit.load_shard(None, unittest.TestSuite([suite]), None))
		self.assertCountEqual(cases, list(suite))
		self.assertTrue(set(RP.SHARDS) <= set(self.suite_names()))
		runner = self.runner()
		self.addCleanup(runner.cleanup)
		runner.folder = "default"
		name = next(iter(RP.SHARDS))
		with patch.object(runner, "run_one", side_effect=lambda n, f, a, part: (int(part[0]), 1, part)):
			self.assertFalse(runner.run([(name, [], [])]))
		self.assertEqual(len(runner.results), 1)
		self.assertEqual(runner.results[0][:2], (name, 1))
		self.assertEqual(runner.results[0][3], "0/21/2")

	def test_copy_skips_results_and_state(self):
		"""benchmark/results, .git, __pycache__ and .state are not copied into a sandbox."""
		os.makedirs(os.path.join(self.kit, ".state"))
		open(os.path.join(self.kit, "tests", "d-ls.py"), "w").write(
			"import os\nprint('TOP', 'benchmark' in os.listdir('.'), '.state' in os.listdir('.'), os.listdir('benchmark'))\n")
		r = self.runner()
		rc, _s, output = r.run_one("d-ls.py", [], [])
		r.cleanup()
		self.assertEqual(rc, 0)
		self.assertIn("TOP True False []", output)

	def test_run_folder_option(self):
		"""--run-folder PID creates the folder, records PID and prints the path."""
		r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--run-folder", "1"],
		                   env=dict(os.environ, TMPDIR=self.tmp, TEMP=self.tmp, TMP=self.tmp), stdout=subprocess.PIPE, universal_newlines=True)
		path = r.stdout.strip()
		self.assertEqual(os.path.realpath(os.path.dirname(path)), os.path.realpath(self.tmp))
		with open(os.path.join(path, "run.pid")) as f:
			self.assertEqual(f.read(), "1")

	def suite_names(self):
		"""Files discovered from the default folder."""
		return [j[0] for j in RP.discover(os.path.dirname(HERE))]

	def test_slow_files_start_first(self):
		"""With one worker the files of SLOW_FIRST start before the others, in the order of the list; every name in the list is a suite file."""
		self.assertTrue(set(RP.SLOW_FIRST) <= set(self.suite_names()))
		self.assertEqual(len(RP.SLOW_FIRST), len(set(RP.SLOW_FIRST)))
		old, RP.SLOW_FIRST = RP.SLOW_FIRST, ("b-fail.py", "a-pass.py")
		self.addCleanup(setattr, RP, "SLOW_FIRST", old)
		r = RP.Runner(self.kit, 1, 20, None, self.tmp)
		r.run([("x-first.py", [], []), ("a-pass.py", [], ["$P"]), ("b-fail.py", [], [])])
		r.cleanup()
		self.assertEqual([x[0] for x in r.results][:2], ["b-fail.py", "a-pass.py"])

	def test_windows_run_lists(self):
		"""Every NOT_PORTABLE and procps-files.txt name is a suite file."""
		names = set(self.suite_names())
		self.assertTrue(set(RP.NOT_PORTABLE) <= names)
		self.assertTrue(all(RP.NOT_PORTABLE.values()))
		with open(os.path.join(HERE, "procps-files.txt"), encoding="utf-8") as f:
			listed = [l.strip() for l in f if l.strip() and not l.startswith("#")]
		self.assertTrue(listed and set(listed) <= names)
		self.assertEqual(len(listed), len(set(listed)))

	def test_annotations(self):
		"""A failed file gets one ::error line, a ::error per test_ frame of that file and ::notice lines for other frames and exceptions."""
		out = 'Traceback (most recent call last):\n  File "C:\\w\\tests\\t-one.py", line 12, in test_x\n    helper()\n' \
		      '  File "/w/tests/other.py", line 3, in helper\nAssertionError: no\n'
		self.assertEqual(RP.annotations("t-one.py", out), ["::error file=tests/default/t-one.py::t-one.py failed", "::error file=tests/default/t-one.py,line=12::test_x",
		                                                   "::notice::other.py line 3 in helper", "::notice::AssertionError"])
		self.assertEqual(len(RP.annotations("t-one.py", out * 40)), 30)

	def test_jobs_option_of_the_shell_script(self):
		"""test-kit.sh refuses a --jobs value that is not a number."""
		r = subprocess.run(["bash", os.path.join(HERE, "test-kit.sh"), "--jobs", "x"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
	sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
	unittest.main(verbosity=1)

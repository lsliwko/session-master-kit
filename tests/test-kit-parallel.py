#!/usr/bin/env python3
"""Tests for tests/run-parallel.py: suite parsing, sandbox isolation, clean-up after pass / fail / timeout, result files, --jobs handling.
Usage: python3 -I test-kit-parallel.py [KIT_ROOT]"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("run_parallel", os.path.join(HERE, "run-parallel.py"))
RP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RP)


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
		t("c-hang.py", "import time\ntime.sleep(60)\n")
		self.tmp = os.path.join(self.base, "tmp")
		os.makedirs(self.tmp)

	def runner(self, out=None, timeout=20):
		"""Return a Runner over the fake kit with its root inside self.tmp."""
		return RP.Runner(self.kit, 2, timeout, out, self.tmp)

	def test_parse_suite(self):
		"""python3 calls with $P / $HERE paths, flags and arguments are found; comments, repeats and the runner itself are not."""
		text = '# python3 "$P/tests/x.py"\npython3 -I "$P/tests/a.py" "$P" -v 2>&1 | tail -3; ok\npython3 "$HERE/b.py" "$P" --mock\n' \
		       'python3 -I "$P/tests/a.py"\npython3 -I "$P/tests/integration/run.py" --list\nT=$(python3 -I "$HERE/run-parallel.py" --run-folder $$)\n'
		self.assertEqual(RP.parse_suite(text), [("a.py", ["-I"], ["$P", "-v"]), ("b.py", [], ["$P", "--mock"])])

	def test_default_jobs(self):
		"""The default worker count is between 1 and 6."""
		self.assertTrue(1 <= RP.default_jobs() <= 6)

	def test_pass_fail_timeout_and_cleanup(self):
		"""Exit codes and output are kept, a hang is killed with rc 124, the sandbox root is empty after each file, results land in --out."""
		out = os.path.join(self.base, "out")
		os.makedirs(out)
		r = self.runner(out, timeout=3)
		ok = r.run([("a-pass.py", [], ["$P"]), ("b-fail.py", [], []), ("c-hang.py", [], [])])
		self.assertFalse(ok)
		res = {n: (rc, o) for n, rc, _s, o in r.results}
		self.assertEqual(res["a-pass.py"][0], 0)
		self.assertIn("ok True", res["a-pass.py"][1])
		self.assertIn(os.path.join("kit"), res["a-pass.py"][1])
		self.assertEqual(res["b-fail.py"][0], 3)
		self.assertIn("boom", res["b-fail.py"][1])
		self.assertEqual(res["c-hang.py"][0], 124)
		self.assertIn("TIMEOUT", res["c-hang.py"][1])
		self.assertEqual(open(os.path.join(out, "b-fail.py.rc")).read(), "3")
		self.assertIn("boom", open(os.path.join(out, "b-fail.py.out")).read())
		self.assertEqual(os.listdir(r.root), ["run.pid"], "sandboxes are deleted")
		r.cleanup()
		self.assertFalse(os.path.exists(r.root))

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

	def test_sigterm_deletes_sandboxes(self):
		"""SIGTERM during a run stops the hanging file and removes the whole temp root."""
		import signal
		env = dict(os.environ, TMPDIR=self.tmp)
		suite = os.path.join(self.base, "suite.sh")
		open(suite, "w").write('python3 "$P/tests/c-hang.py"\n')
		p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--kit", self.kit, "--suite", suite], env=env,
		                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		for _ in range(100):
			if [d for d in os.listdir(self.tmp) if d.startswith("smkt-")]:
				break
			time.sleep(0.1)
		time.sleep(1)
		p.send_signal(signal.SIGTERM)
		p.communicate(timeout=30)
		self.assertEqual(os.listdir(self.tmp), [])

	def killed_run(self):
		"""Start run-parallel.py on the hanging file, kill it without a chance to clean up and return the name of its run folder."""
		suite = os.path.join(self.base, "suite.sh")
		with open(suite, "w") as f:
			f.write('python3 "$P/tests/c-hang.py"\n')
		p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--kit", self.kit, "--suite", suite],
		                     env=dict(os.environ, TMPDIR=self.tmp, TEMP=self.tmp, TMP=self.tmp), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		end = time.time() + 60
		while time.time() < end and not [d for d in os.listdir(self.tmp) if os.path.isfile(os.path.join(self.tmp, d, "run.pid"))]:
			time.sleep(0.1)
		p.kill()
		p.wait()
		return os.listdir(self.tmp)

	def test_next_run_removes_a_killed_one(self):
		"""The folder of a killed run goes at the next start; a running one, another checkout's and a new one without a process id stay."""
		dead = self.killed_run()
		self.assertEqual(len(dead), 1)
		prefix = dead[0][:-8]
		running = RP.run_folder(self.tmp)
		self.assertFalse(os.path.exists(os.path.join(self.tmp, dead[0])))
		self.assertTrue(os.path.basename(running).startswith(prefix))
		with open(os.path.join(running, "run.pid")) as f:
			self.assertEqual(f.read(), str(os.getpid()))
		other = os.path.join(self.tmp, "smkt-00000000-abcdefgh")
		fresh, old, damaged = (os.path.join(self.tmp, prefix + n) for n in ("fresh000", "old00000", "damaged0"))
		for d in (other, fresh, old, damaged):
			os.makedirs(os.path.join(d, "x"))
		with open(os.path.join(damaged, "run.pid"), "w") as f:
			f.write("no number")
		for d in (other, old, damaged):
			os.utime(d, (time.time() - 2 * RP.ORPHAN_S,) * 2)
		again = RP.run_folder(self.tmp)
		self.assertEqual(sorted(os.listdir(self.tmp)), sorted(os.path.basename(d) for d in (running, again, other, fresh)))

	def test_run_folder_option(self):
		"""--run-folder PID creates the folder, records PID and prints the path."""
		r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--run-folder", "1"],
		                   env=dict(os.environ, TMPDIR=self.tmp, TEMP=self.tmp, TMP=self.tmp), stdout=subprocess.PIPE, universal_newlines=True)
		path = r.stdout.strip()
		self.assertEqual(os.path.realpath(os.path.dirname(path)), os.path.realpath(self.tmp))
		with open(os.path.join(path, "run.pid")) as f:
			self.assertEqual(f.read(), "1")

	def suite_names(self):
		"""The test file names that tests/test-kit.sh calls."""
		with open(os.path.join(HERE, "test-kit.sh"), encoding="utf-8") as f:
			return [j[0] for j in RP.parse_suite(f.read())]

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
		"""Only test-kit-windows.py keeps its own workflow step; every NOT_PORTABLE and procps-files.txt name is a suite file."""
		names = set(self.suite_names())
		self.assertTrue(set(RP.NOT_PORTABLE) <= names)
		self.assertEqual([n for n, why in RP.NOT_PORTABLE.items() if "own workflow step" in why], ["test-kit-windows.py"])
		with open(os.path.join(HERE, "procps-files.txt"), encoding="utf-8") as f:
			listed = [l.strip() for l in f if l.strip() and not l.startswith("#")]
		self.assertTrue(listed and set(listed) <= names)
		self.assertEqual(len(listed), len(set(listed)))

	def test_annotations(self):
		"""A failed file gets one ::error line, a ::error per test_ frame of that file and ::notice lines for other frames and exceptions."""
		out = 'Traceback (most recent call last):\n  File "C:\\w\\tests\\t-one.py", line 12, in test_x\n    helper()\n' \
		      '  File "/w/tests/other.py", line 3, in helper\nAssertionError: no\n'
		self.assertEqual(RP.annotations("t-one.py", out), ["::error file=tests/t-one.py::t-one.py failed", "::error file=tests/t-one.py,line=12::test_x",
		                                                   "::notice::other.py line 3 in helper", "::notice::AssertionError"])
		self.assertEqual(len(RP.annotations("t-one.py", out * 40)), 30)

	def test_jobs_option_of_the_shell_script(self):
		"""test-kit.sh refuses a --jobs value that is not a number."""
		r = subprocess.run(["bash", os.path.join(HERE, "test-kit.sh"), "--jobs", "x"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
	sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
	unittest.main(verbosity=1)

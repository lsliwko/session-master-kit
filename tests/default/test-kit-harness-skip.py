"""Each optional developer harness (coverage, Docker, browser, Windows machine) ends with SKIP and exit 0 without its tool."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

# the system commands that the shell harnesses need before they look for their tool
BASE = ("bash", "sh", "dirname", "tail", "tr", "mktemp", "rm", "cat", "sleep")
# load the browser checks with no program on the PATH and print the state of each
BROWSER = r"""
import os, shutil, sys
sys.path.insert(0, os.path.join(sys.argv[1], "tests", "integration"))
shutil.which = lambda *a, **k: None
import check_dashboard_browser as B, check_dashboard_on_demand as D
for name, fn in B.CHECKS + [D.CHECKS[0]]:
    state, detail = fn()
    print(state, name, detail)
"""


def skips(code, out):
	"""True when a harness with the exit CODE and the output OUT ended cleanly without its tool."""
	return code == 0 and re.search(r"(?m)^SKIP\b", out) is not None


def run(argv, folder):
	"""(exit code, output) of ARGV with only the base commands on the PATH; FOLDER holds them."""
	path = os.path.join(folder, "bin")
	if not os.path.isdir(path):
		os.mkdir(path)
		for name in BASE:
			if found := shutil.which(name):
				os.symlink(found, os.path.join(path, name))
		os.symlink(sys.executable, os.path.join(path, "python3"))
	env = {k: v for k, v in os.environ.items() if k not in ("SMK_COVERAGE", "BASH_ENV")}
	env.update(PATH=path, TMPDIR=folder, SMK_ALLOW_FULL_PACKS="1", SMK_ALLOW_MAC_FULL="1", SMK_ALLOW_SERIAL_COVERAGE="1")
	done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=150, stdin=subprocess.DEVNULL)
	return done.returncode, done.stdout + done.stderr


@unittest.skipIf(os.name == "nt", "the harnesses are started from a Unix host")
class Harnesses(unittest.TestCase):
	def setUp(self):
		self.temp = tempfile.TemporaryDirectory()
		self.addCleanup(self.temp.cleanup)

	def check(self, argv):
		code, out = run(argv, self.temp.name)
		self.assertTrue(skips(code, out), "print SKIP and exit 0 without the tool; exit %d, output: %s" % (code, out[-400:]))

	def test_coverage_without_coverage(self):
		self.check(["bash", os.path.join(tkit.TESTS, "coverage.sh"), "--", "true"])

	def test_linux_run_without_docker(self):
		self.check(["bash", os.path.join(tkit.TESTS, "test-kit-linux.sh")])

	def test_windows_run_without_its_machine(self):
		self.check([sys.executable, "-I", "-B", os.path.join(tkit.TESTS, "ci-local-windows.py"), "--share", self.temp.name,
		            "--win-share", "x", "--start", "smk-no-such-machine {bat}", "--clone", self.tiny_clone()])

	def test_a_windows_launcher_that_fails_is_no_skip(self):
		"""Only a missing launcher means that there is no Windows machine; one that is there and ends with 127 has failed."""
		launcher = os.path.join(self.temp.name, "launcher.sh")
		with open(launcher, "w") as f:
			f.write("#!/bin/sh\nno-such-tool-inside\n")
		os.chmod(launcher, 0o755)
		clone = self.tiny_clone()
		for start in (launcher + " {bat}", "MODE=x " + launcher):
			code, out = run([sys.executable, "-I", "-B", os.path.join(tkit.TESTS, "ci-local-windows.py"), "--share", self.temp.name,
			                 "--win-share", "x", "--start", start, "--clone", clone], self.temp.name)
			self.assertEqual(code, 1, out[-600:])
			self.assertIn("FAIL the start command ended with exit 127", out)
			self.assertNotIn("SKIP", out)

	def test_a_launcher_that_only_the_shell_finds_is_no_missing_one(self):
		spec = importlib.util.spec_from_file_location("ci_local", os.path.join(tkit.TESTS, "ci-local-windows.py"))
		tool = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(tool)
		for start, missing in (("smk-no-such {bat}", True), ("MODE=x smk-no-such", True), ('"$LAUNCHER" {bat}', False), ("PATH=/x:$PATH smk-no-such", False),
		                       ("~/smk-no-such {bat}", False), ("sh -c x", False)):
			self.assertEqual(tool.is_missing(start), missing, start)

	def test_browser_checks_without_node(self):
		code, out = run([sys.executable, "-I", "-B", "-c", BROWSER, tkit.ROOT], self.temp.name)
		self.assertEqual(code, 0, out[-600:])
		lines = out.splitlines()
		self.assertGreater(len(lines), 20)
		self.assertEqual([line for line in lines if not line.startswith("SKIP ")], [], "SKIP without node or Chrome")

	def tiny_clone(self):
		"""A checkout that holds only the workflow file which the Windows harness reads."""
		clone = os.path.join(self.temp.name, "clone")
		os.makedirs(os.path.join(clone, ".github", "workflows"))
		shutil.copy(os.path.join(tkit.ROOT, ".github", "workflows", "tests.yml"), os.path.join(clone, ".github", "workflows"))
		return clone


if __name__ == "__main__":
	unittest.main()

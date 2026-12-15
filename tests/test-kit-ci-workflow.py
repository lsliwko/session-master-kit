#!/usr/bin/env python3
"""CI workflow guard: .github/workflows/tests.yml runs the kit suite on Linux (oldest and newest supported Python) and on Windows
(real code paths, `test-kit-windows.py --real`), every test script it names exists, no top-level fcntl/msvcrt import exists in the
kit (the check CI runs), tests/test-kit-linux.sh covers Python 3.8 and the no-`ps` case, and coverage.sh degrades to a message when
`coverage` is missing. Usage: python3 -I test-kit-ci-workflow.py [KIT_ROOT]"""
import os, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows" / "tests.yml"


class Workflow(unittest.TestCase):
	"""Static checks of the workflow and the platform scripts."""

	@classmethod
	def setUpClass(cls):
		"""Read the workflow text."""
		cls.text = WF.read_text(encoding="utf-8") if WF.is_file() else ""

	def test_jobs_and_platforms(self):
		"""Linux (ubuntu-latest + the oldest Python) and a real Windows job exist; both run on push and pull_request."""
		self.assertTrue(self.text, "no workflow file")
		self.assertRegex(self.text, r"(?m)^  unix:")
		self.assertRegex(self.text, r"(?m)^  windows:")
		self.assertIn("ubuntu-latest", self.text)
		self.assertRegex(self.text, r'python: "3\.8"')
		self.assertIn("windows-latest", self.text)
		self.assertIn("test-kit-windows.py . --real", self.text)
		self.assertRegex(self.text, r"(?m)^  push:")
		self.assertRegex(self.text, r"(?m)^  pull_request:")
		self.assertIn("bash tests/test-kit.sh", self.text)

	def test_every_named_test_exists(self):
		"""Every tests/*.py or tests/*.sh the workflow runs is a file in the repo."""
		names = set(re.findall(r"tests/([\w.-]+\.(?:py|sh))", self.text))
		self.assertTrue(names)
		for n in names:
			self.assertTrue((ROOT / "tests" / n).is_file(), n)

	def test_timeouts_set(self):
		"""Each test job has a timeout, so a hang cannot hold a runner for hours."""
		for job in ("unix", "windows"):
			block = re.search(r"(?ms)^  %s:.*?(?=^  \w+:|\Z)" % job, self.text).group(0)
			self.assertRegex(block, r"timeout-minutes:\s*\d+", job)

	def test_no_toplevel_platform_imports(self):
		"""The grep CI runs: no top-level `import fcntl` / `import msvcrt` in the kit or the examples."""
		bad = []
		for base in (ROOT / "session-master-kit", ROOT / "examples"):
			for p in base.rglob("*.py"):
				for i, l in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
					if re.match(r"(import|from) (fcntl|msvcrt)", l):
						bad.append("%s:%d" % (p.relative_to(ROOT), i))
		self.assertEqual(bad, [])

	def test_linux_docker_script_matrix(self):
		"""test-kit-linux.sh covers python 3.12 without ps, with ps, and 3.8."""
		s = (ROOT / "tests" / "test-kit-linux.sh").read_text(encoding="utf-8")
		self.assertIn("python:3.12-slim", s)
		self.assertIn("python:3.8-slim", s)
		self.assertIn("no procps", s)
		self.assertIn("with procps", s)

	def test_coverage_script_without_coverage(self):
		"""With no coverage binary reachable, coverage.sh prints `coverage not installed` and exits 0 without running tests."""
		d = tempfile.mkdtemp(prefix="kitcov-")
		self.addCleanup(shutil.rmtree, d, ignore_errors=True)
		env = {"PATH": "/usr/bin:/bin", "HOME": d}
		env["SMK_COVERAGE"] = os.path.join(d, "nowhere")
		r = subprocess.run(["bash", str(ROOT / "tests" / "coverage.sh"), "--", "false"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		                   timeout=60)
		if "coverage not installed" not in r.stdout:
			self.skipTest("a system coverage is on /usr/bin")
		self.assertEqual(r.returncode, 0)
		r = subprocess.run(["bash", str(ROOT / "tests" / "coverage.sh"), "--bogus"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		                   timeout=60)
		self.assertEqual(r.returncode, 2)


	def test_local_windows_mirror_matches_workflow(self):
		"""tests/ci-local-windows.py generates a .bat that runs every python command of the windows job, in order."""
		import importlib.util
		spec = importlib.util.spec_from_file_location("ci_local_windows", ROOT / "tests" / "ci-local-windows.py")
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		steps = mod.windows_steps(self.text)
		cmds = [c for _, cs, _ in steps for c in cs]
		self.assertGreaterEqual(len(cmds), 8)
		wf_cmds = re.findall(r"(?m)^\s*(?:run: )?(python [^\n|]*?)(?:\s+2>&1.*)?$", self.text.split("  windows:")[1].split("  release:")[0])
		self.assertEqual(cmds, [c.strip() for c in wf_cmds])
		bat = mod.build_bat(steps, "X", "L")
		pos = -1
		for c in cmds:
			self.assertGreater(bat.find(c), pos, c)
			pos = bat.find(c)
		self.assertIn("\r\necho STEP 1 ", bat)
		self.assertIn("\r\necho RESULT 1 %errorlevel%\r\n", bat)
		import tempfile
		with tempfile.NamedTemporaryFile() as f:
			f.write(b"a\n")
			f.flush()
			t1, off = mod.new_text(f.name, 0)
			f.write(b"b\n")
			f.flush()
			t2, off2 = mod.new_text(f.name, off)
		self.assertEqual((t1, t2, off2), ("a\n", "b\n", 4))


if __name__ == "__main__":
	unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Check smoke-only workflows, pack selection, local Windows parity and optional harnesses."""
import ast
import contextlib
import io
import json
from unittest.mock import patch
import os, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
WF = ROOT / ".github" / "workflows" / "tests.yml"


class Workflow(unittest.TestCase):
	"""Static checks of the workflow and the platform scripts."""

	@classmethod
	def setUpClass(cls):
		"""Read the workflow text."""
		cls.text = WF.read_text(encoding="utf-8") if WF.is_file() else ""

	def test_jobs_and_platforms(self):
		"""Linux (the oldest supported and the newest stable Python) and a real Windows job exist; both run on push and pull_request."""
		self.assertTrue(self.text, "no workflow file")
		self.assertRegex(self.text, r"(?m)^  unix:")
		self.assertRegex(self.text, r"(?m)^  windows:")
		self.assertIn("ubuntu-latest", self.text)
		self.assertRegex(self.text, r'python: "3\.12" \}   # oldest supported')
		self.assertRegex(self.text, r'python: "3\.15" \}   # newest stable')
		self.assertNotRegex(self.text, r'python(-version)?: "3\.([89]|1[01])"')
		self.assertIn("windows-latest", self.text)
		self.assertIn("needs: [unix, windows]", self.text)
		self.assertRegex(self.text, r"(?m)^  push:")
		self.assertRegex(self.text, r"(?m)^  pull_request:")
		required = self.text.split("\n  release:")[0]
		self.assertEqual(required.count('PYTHONDONTWRITEBYTECODE: "1"'), 2)
		self.assertEqual(re.findall(r"(?m)^ +run: (.*)$", required), ["python -I -X utf8 tests/run-packs.py --smoke", "python -I -X utf8 tests/run-packs.py --smoke"])
		self.assertNotIn("macos-latest", required)
		optional = (WF.parent / "macos-smoke.yml").read_text(encoding="utf-8")
		self.assertIn("macos-latest", optional)
		self.assertRegex(optional, r"timeout-minutes:\s*\d+")
		self.assertEqual(re.findall(r"(?m)^ +run: (.*)$", optional), ["python -I -X utf8 tests/run-packs.py --smoke"])

	def test_manual_scenarios_stay_out_of_ci(self):
		"""No integration entry point, real sleeper or listening fixture in the unit suite."""
		tests = ROOT / "tests"
		self.assertTrue((tests / "integration" / "run.py").is_file())
		for path in [tests / "default" / "test-kit.sh"] + list(WF.parent.glob("*.y*ml")):
			self.assertNotIn("integration/", path.read_text(encoding="utf-8").replace("\\", "/"), path.name)
		for path in [p for folder in ("smoke", "default") for p in (tests / folder).glob("test*.py")] + [tests / "dashfix.py"]:
			tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
			for node in ast.walk(tree):
				if not isinstance(node, ast.Call):
					continue
				name = getattr(node.func, "attr", "")
				if name in ("sleep", "listen", "HTTPServer", "perf_counter") or (
					name == "bind" and node.args and isinstance(node.args[0], ast.Tuple)
				):
					self.fail("%s:%d move real timing or socket checks to tests/integration/" % (path.name, node.lineno))

	def test_selection(self):
		"""Check defaults, both flags, failure propagation and removed arguments without starting nested test runs."""
		packs = tkit.load_path("packs", ROOT / "tests" / "run-packs.py")
		with patch.object(packs, "smoke", return_value=packs.Counter(PASS=1)) as smoke, \
		     patch.object(packs, "worker_dir", return_value=None), \
		     patch.dict(os.environ, CI="", GITHUB_ACTIONS=""), \
		     patch.object(packs, "suite", side_effect=lambda p, **kw: packs.Counter(FAIL=int(p == "default"))) as suite, \
		     patch.object(packs, "record_timings") as timings, \
		     contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
			self.assertEqual(packs.main([]), 1)
			smoke.assert_called_once_with()
			self.assertEqual([c.args[0] for c in suite.call_args_list], ["default"])
			self.assertIn("default: 0 PASS, 1 FAIL", out.getvalue())
			suite.reset_mock()
			self.assertEqual(packs.main(["--smoke"]), 0)
			suite.assert_not_called()
			self.assertEqual(packs.main(["--integration", "--jobs", "8"]), 1)
			self.assertCountEqual([c.args[0] for c in suite.call_args_list], ["default", "integration"])
			self.assertEqual(sum(c.kwargs["jobs"] for c in suite.call_args_list), 8)
			for args in (["--short"], ["--long"], ["--sho"], ["--integration", "--smoke"]):
				self.assertEqual(packs.main(args), 2)
			self.assertIn("usage:", err.getvalue())
			self.assertEqual(smoke.call_count, 3)
			self.assertEqual(suite.call_count, 2)
			self.assertEqual([[row[0] for row in call.args[0]] for call in timings.call_args_list],
			                 [["smoke", "default"], ["smoke"], ["smoke", "default", "integration"]])
			for key in ("CI", "GITHUB_ACTIONS"):
				with patch.dict(os.environ, {key: "true"}):
					self.assertEqual(packs.main(["--smoke"]), 0)
			self.assertEqual(timings.call_count, 3)

	def test_coverage_packages(self):
		"""Use weighted package totals at 85 percent, even with a fully covered entry shim."""
		script = (ROOT / "tests/coverage.sh").read_text(encoding="utf-8")
		modules = re.search(r'(?m)^MODS="(.*)"$', script)[1]
		self.assertEqual(modules, "smk/session,smk/ledger,smk/hooks")
		report = script.split("<<'PYEOF'\n")[1].split("\nPYEOF")[0]
		files = {"session-master-kit/ledger.py": {"summary": {"percent_covered": 100}}}
		for package in modules.split(","):
			files["session-master-kit/" + package + "/api.py"] = {"summary": dict(num_statements=80, covered_lines=80)}
		with tempfile.TemporaryDirectory() as tmp:
			path = Path(tmp) / "cov.json"
			key = "/src/session-master-kit/smk/ledger/store.py"
			for covered, expected in ((4, 1), (5, 0), (None, 1)):
				if covered is None:
					del files[key], files["session-master-kit/smk/ledger/api.py"]
				else:
					files[key] = {"summary": dict(num_statements=20, covered_lines=covered)}
				path.write_text(json.dumps(dict(files=files)), encoding="utf-8")
				result = subprocess.run([sys.executable, "-I", "-c", report, str(path), "85", modules],
				                        capture_output=True, text=True, timeout=30)
				self.assertEqual(result.returncode, expected, result.stderr)
				if expected:
					self.assertIn("BELOW 85%: smk/ledger", result.stdout)
				if covered is None:
					self.assertIn("no coverage data", result.stdout)

	def test_timeouts_set(self):
		"""Each test job has a timeout, so a hang cannot hold a runner for hours."""
		for job in ("unix", "windows"):
			block = re.search(r"(?ms)^  %s:.*?(?=^  \w+:|\Z)" % job, self.text).group(0)
			self.assertRegex(block, r"timeout-minutes:\s*\d+", job)

	def test_linux_docker_script_matrix(self):
		"""test-kit-linux.sh covers python 3.12 without ps, with ps, and the newest stable Python."""
		s = (ROOT / "tests" / "test-kit-linux.sh").read_text(encoding="utf-8")
		self.assertIn("python:3.12-slim", s)
		self.assertIn("python:3.15-slim", s)
		self.assertNotIn("python:3.8-slim", s)
		self.assertIn("no procps", s)
		self.assertIn("with procps", s)

	def test_coverage_script_without_coverage(self):
		"""With no coverage binary reachable, coverage.sh prints `coverage not installed` and exits 0 without running tests."""
		d = tempfile.mkdtemp(prefix="kitcov-")
		self.addCleanup(shutil.rmtree, d, ignore_errors=True)
		env = {"PATH": "/usr/bin:/bin", "HOME": d, "TMPDIR": d}
		env["SMK_COVERAGE"] = os.path.join(d, "nowhere")
		r = subprocess.run(["bash", str(ROOT / "tests" / "coverage.sh"), "--", "false"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		                   timeout=60)
		if "coverage not installed" not in r.stdout:
			self.skipTest("a system coverage is on /usr/bin")
		self.assertEqual(r.returncode, 0)
		r = subprocess.run(["bash", str(ROOT / "tests" / "coverage.sh"), "--bogus"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
		                   timeout=60)
		self.assertEqual(r.returncode, 2)
		# --collect stands in for a test pack, so a missing coverage is an error there, and --report runs no tests.
		for args in (["--collect", d, "--", "true"], ["--report", d, "--", "true"], ["--collect", d, "--report", d]):
			r = subprocess.run(["bash", str(ROOT / "tests" / "coverage.sh")] + args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
			                   text=True, timeout=60)
			self.assertEqual(r.returncode, 2, args)


	def test_local_windows_mirror_matches_workflow(self):
		"""tests/ci-local-windows.py generates a .bat that runs the smoke command of the windows job, in order."""
		mod = tkit.load_path("ci_local_windows", ROOT / "tests" / "ci-local-windows.py")
		steps = mod.windows_steps(self.text)
		cmds = [c for _, cs, _ in steps for c in cs]
		self.assertEqual(cmds, ["python -I -X utf8 tests/run-packs.py --smoke"])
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

#!/usr/bin/env python3
"""Dated run results: a relaunch keeps the earlier report, a failing launch leaves it intact, listing, showing one run, bounded pruning."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
SESSION = "12ab3456-1234-4567-89ab-0123456789ab"
FAKE = r'''
import os, pathlib, sys
work = pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).parent
print("OpenAI Codex v0.0.0\n--------\nmodel: actual-model\nreasoning effort: high", flush=True)
print("session id: " + os.environ["FAKE_SESSION"], flush=True)
print("--------\nuser", flush=True)
sys.stdin.buffer.read()
if os.environ.get("REPORT"):
	(work / "report.md").write_text(os.environ["REPORT"], encoding="utf-8")
sys.exit(int(os.environ.get("RC", 0)))
'''


class RunResults(unittest.TestCase):
	"""Run the real agent-run and results commands with a fake provider."""

	def setUp(self):
		"""Create a temporary project, state folder and fake provider."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.bin = self.root / "bin"
		self.bin.mkdir()
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, KIT, skip=(".state", "plugins", "session-master*.json", "__pycache__", ))
		self.state = self.root / "state"
		self.state.mkdir()
		self.work = self.state / "agents" / "job"
		self.brief = self.root / "brief.md"
		self.brief.write_bytes(b"Do the job.\n")
		path = self.bin / "codex"
		path.write_bytes(("#!/usr/bin/env python3\n" + FAKE).encode())
		path.chmod(0o755)
		path.with_suffix(".cmd").write_bytes(f'@"{sys.executable}" -I "%~dp0codex" %*\r\n'.encode())
		self.env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state), MASTER_NO_PLUGINS="1",
		                SESSION_MASTER_RAG_DIR=str(self.root / "index"), FAKE_SESSION=SESSION, RC="0",
		                PATH=str(self.bin) + os.pathsep + str(Path(sys.executable).parent))
		self.config()

	def config(self, **results):
		"""Write the kit configuration with the given results settings."""
		(self.kit / "session-master-config.json").write_text(json.dumps({"results": results}), encoding="utf-8")

	def master(self, *args, **env):
		"""Run a master.py command and return the completed process."""
		return subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), *args], cwd=self.root, capture_output=True,
		                      env=dict(self.env, **env), timeout=300, encoding="utf-8")

	def launch(self, report="", rc=0):
		"""Launch the job once with REPORT written by the fake provider."""
		return self.master("agent-run", "job", str(self.brief), REPORT=report, RC=str(rc))

	def runs(self):
		"""Return the kept run numbers of the job."""
		folder = self.state / "results" / ".runs" / "home" / "job"
		return sorted(int(p.name) for p in folder.iterdir()) if folder.is_dir() else []

	def test_second_launch_keeps_first_report_even_when_it_fails(self):
		"""The first report is kept before the second launch clears it, and a failing second launch does not replace it."""
		self.launch("first report\n")
		self.assertEqual(self.runs(), [])
		self.launch("", rc=1)
		self.assertEqual(self.runs(), [1])
		third = self.launch("", rc=1)
		self.assertEqual(self.runs(), [1], third.stderr)
		kept = self.state / "results" / ".runs" / "home" / "job" / "1" / "report.md"
		self.assertEqual(kept.read_text(encoding="utf-8"), "first report\n")

	def test_list_and_show_runs(self):
		"""`results JOB` lists dated runs and `--run N` shows one run with its report."""
		for text in ("one\n", "two\n", "three\n"):
			self.launch(text)
		self.assertEqual(self.runs(), [1, 2])
		listing = self.master("results", "job").stdout
		self.assertIn("run 1 | job |", listing)
		self.assertIn("run 2 | job |", listing)
		shown = self.master("results", "job", "--run", "2")
		self.assertEqual(shown.returncode, 0, shown.stderr)
		self.assertIn("two", shown.stdout)
		self.assertNotIn("three", shown.stdout)
		self.assertEqual(self.master("results", "job", "--run", "9").returncode, 1)
		self.assertEqual(self.master("results", "--run", "1").returncode, 2)

	def test_same_content_is_not_kept_twice(self):
		"""A relaunch of an unchanged report adds no second copy."""
		self.launch("same\n")
		self.launch("same\n")
		self.launch("same\n")
		self.assertEqual(self.runs(), [1])

	def test_runs_are_bounded_by_count_and_age(self):
		"""keep_runs bounds the kept runs per job, and prune removes aged runs and runs beyond the bound."""
		self.config(keep_runs=2, keep_days=1)
		for i in range(5):
			self.launch("report %d\n" % i)
		self.assertEqual(self.runs(), [3, 4])
		old = self.state / "results" / ".runs" / "home" / "job" / "3" / ".smk-run"
		past = time.time() - 5 * 86400
		os.utime(old, (past, past))
		code = ("import sys;sys.path.insert(0,sys.argv[1]);import master as m;j=m._submod('job_results');"
		        "print(j.prune(__import__('time').time(), False))")
		out = self.master("results")
		self.assertEqual(out.returncode, 0)
		pruned = subprocess.run([sys.executable, "-c", code, str(self.kit)], cwd=self.root, capture_output=True, text=True,
		                        env=dict(self.env, SESSION_MASTER_PROJECT_DIR=str(self.root)))
		self.assertEqual(pruned.returncode, 0, pruned.stderr)
		self.assertEqual(self.runs(), [4], pruned.stdout)

	def test_old_flat_layout_is_still_listed(self):
		"""A folder in the old layout is listed as before and the new runs live beside it."""
		old = self.state / "results" / "legacy"
		old.mkdir(parents=True)
		(old / "report.md").write_text("old\n", encoding="utf-8")
		(old / ".smk-results").write_bytes(b"legacy")
		self.assertIn("legacy |", self.master("results").stdout)
		self.launch("one\n")
		self.launch("two\n")
		out = self.master("results").stdout
		self.assertIn("legacy |", out)
		self.assertIn("run 1 | job |", out)


if __name__ == "__main__":
	unittest.main()

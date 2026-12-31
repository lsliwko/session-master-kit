"""Deterministic test runner checks with simulated process groups and a private smoke fixture."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

TESTS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TESTS))
import kit as tkit  # noqa: E402
sys.path.pop(0)


class Runners(unittest.TestCase):
	"""Keep group cleanup and CI side effects independent of host timing."""

	def setUp(self):
		"""Provide disposable state and isolate the runners' imports."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		stack = contextlib.ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch.dict(sys.modules))
		stack.enter_context(patch.object(sys, "path", sys.path[:]))
		stack.enter_context(patch.dict(os.environ))
		stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
		self.packs = tkit.load_path("packs", TESTS / "run-packs.py")

	def test_state_isolation(self):
		"""No inherited project or machine state. A dead run is collected on the next pass."""
		parallel = tkit.load_path("parallel_cleanup", TESTS / "run-parallel.py")
		providers = Mock()
		providers.project_id.return_value = "fixture01234567"
		providers.PC.pid_running.return_value = False
		with patch.object(parallel, "_providers", return_value=providers):
			abandoned = Path(parallel.run_folder(str(self.root)))
			with patch.dict(os.environ, SESSION_MASTER_DIR="outside", SESSION_MASTER_STATE_ROOT="outside"):
				env = parallel.Runner.sandbox_env(None, str(abandoned))
				self.assertNotIn("SESSION_MASTER_DIR", sorted(env))
				self.assertNotIn("SESSION_MASTER_STATE_ROOT", sorted(env))
				tkit.isolate_home(env["HOME"])
				cache = Path.home() / ".cache/claude-master/proj"
				cache.mkdir(parents=True)
				self.assertIn(abandoned, cache.parents)
			parallel.run_folder(str(self.root))
			self.assertFalse(abandoned.exists())

	def test_smoke_checkout(self):
		"""Isolated mode ignores Python environment flags. Discovery must still leave no bytecode or state."""
		tests = self.root / "tests"
		smoke = tests / "smoke"
		smoke.mkdir(parents=True)
		shutil.copy(TESTS / "run-packs.py", tests)
		shutil.copy(TESTS / "kit.py", tests)
		platform = self.root / "session-master-kit/smk/base"
		platform.mkdir(parents=True)
		shutil.copy(tkit.kit_path("platform_compat"), platform)
		(smoke / "test_probe.py").write_text("from unittest import TestCase\nclass Probe(TestCase):\n"
		    "    def test_case(self):\n        self.assertTrue(__debug__)\n", encoding="utf-8")
		env = tkit.clean_env(CI="true", HOME=str(self.root), USERPROFILE=str(self.root))
		env.pop("PYTHONDONTWRITEBYTECODE", None)
		r = subprocess.run([sys.executable, "-I", "tests/run-packs.py", "--smoke"], cwd=self.root,
		                   env=env, capture_output=True, text=True, timeout=150)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("smoke: 1 PASS", r.stdout)
		self.assertFalse(list(self.root.rglob("__pycache__")))
		self.assertFalse(list(self.root.rglob(".state")))
		self.assertFalse(list(self.root.rglob("test-pack-timings*")))
		windows = (TESTS / "smoke/test_windows.py").read_text(encoding="utf-8")
		self.assertNotIn("subprocess", windows)
		self.assertTrue((TESTS / "integration/check_windows_locks.py").is_file())

	def test_pack_deadline(self):
		"""A silent runner times out even without an output line. Stop its group before waiting."""
		packs = self.packs
		proc = Mock(returncode=None)
		proc.poll.return_value = None
		with patch.object(subprocess, "Popen", return_value=proc) as start, \
		     patch.object(packs.pc, "kill_tree", side_effect=lambda *a, **kw: proc.stopped()) as stop:
			self.assertEqual(packs.suite("integration", timeout=0), {"FAIL": 1})
			self.assertTrue(packs.pc.group_kwargs().items() <= start.call_args.kwargs.items())
			stop.assert_called_once_with(proc, grace=1)
			self.assertEqual(proc.method_calls[-2:], [call.stopped(), call.wait()])

	def test_pack_output(self):
		"""Count only top-level results, including an unterminated final line."""
		def start(cmd, stdout, **kwargs):
			"""Simulate a completed pack with nested diagnostics."""
			stdout.write(b"PASS first\r\n  FAIL nested\nSKIP missing")
			stdout.flush()
			return Mock(returncode=0)
		with patch.object(subprocess, "Popen", side_effect=start):
			self.assertEqual(self.packs.suite("integration"), {"PASS": 1, "SKIP": 1})

	def test_nested_groups(self):
		"""A supervisor has time to reap its own groups before the outer group is killed."""
		pc = self.packs.pc
		proc = Mock(pid=123)
		with patch.object(pc, "PLATFORM", "linux"), patch.object(signal, "SIGKILL", 9, create=True), \
		     patch.object(os, "killpg", create=True) as send, patch.object(pc.time, "sleep") as pause:
			pc.kill_tree(proc, grace=1)
			self.assertEqual(send.call_args_list, [call(proc.pid, signal.SIGTERM), call(proc.pid, 9)])
			pause.assert_called_once_with(1)
		with patch.object(pc, "PLATFORM", "win32"), patch.object(subprocess, "run") as run:
			pc.kill_tree(proc, grace=1)
			self.assertEqual(run.call_args.args[0], ["taskkill", "/F", "/T", "/PID", "123"])

	def test_check_deadline(self):
		"""A timeout discards the worker, reaps it and preserves the sandbox's native skip path."""
		runner = tkit.load_path("integration", TESTS / "integration/run.py")
		runner.itlib.TMP = str(self.root)
		runner.itlib.VERBOSE = False
		worker = runner.Worker()
		proc = Mock()
		proc.poll.return_value = None
		with patch.object(subprocess, "Popen", return_value=proc) as start, \
		     patch.object(runner.pc, "kill_tree", side_effect=lambda p: p.stopped()) as stop:
			self.assertEqual(worker.run_one("probe", None, 0), ("FAIL", "timeout after 0 s"))
			self.assertTrue(runner.pc.group_kwargs().items() <= start.call_args.kwargs.items())
			stop.assert_called_once_with(proc)
			self.assertEqual(proc.method_calls[-2:], [call.stopped(), call.wait()])
			self.assertIsNone(worker.proc)
			sandbox = Mock(process_timeout=10, side_effect=runner.itlib.Skip("unavailable"))
			self.assertEqual(worker.run_one("native", sandbox, 3), ("SKIP", "unavailable"))
			self.assertEqual(sandbox.process_timeout, 3)
			self.assertEqual(start.call_count, 1)
			worker.result.write_text('["PASS", "stale"]', encoding="utf-8")
			proc.poll.return_value = 1
			self.assertEqual(worker.run_one("next", None, 3), ("FAIL", "worker exited without a result"))
			self.assertEqual(start.call_count, 2)
			self.assertIsNone(worker.proc)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

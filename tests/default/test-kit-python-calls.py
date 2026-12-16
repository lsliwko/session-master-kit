#!/usr/bin/env python3
"""Tests of the Python-call replacements for external commands: process command lines from the process table (no `ps` call on Linux,
/proc), index-watch liveness from /proc/PID/cmdline, working directory of a process through libproc (macOS) or /proc, keep-awake
command without a `sleep` binary.
Usage: python3 -I test-kit-python-calls.py [KIT_ROOT]"""
import atexit
import importlib.util, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitpc-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
	del os.environ[k]
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
                  MASTER_LEDGER_FILE=os.path.join(PROJ, "ledger.jsonl"), MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
                  MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"))
KIT = os.path.join(PROJ, "session-master-kit")
spec = importlib.util.spec_from_file_location("kit_master_pc", os.path.join(KIT, "master.py"))
M = importlib.util.module_from_spec(spec)
sys.modules["kit_master_pc"] = M
spec.loader.exec_module(M)
WIN = sys.platform.startswith("win")


def tearDownModule():
	"""Remove the temp project."""
	shutil.rmtree(TMP, ignore_errors=True)


class CommandLines(unittest.TestCase):
	"""master_plugins._command_rows reads the process table instead of calling `ps`."""

	@unittest.skipIf(WIN, "no process command lines on Windows (empty list by design)")
	def test_lists_own_command_line_without_subprocess(self):
		"""The list holds this process's command line and no subprocess is started."""
		with mock.patch.object(M.subprocess, "run", side_effect=AssertionError("ps called")) if M._has_proc() else mock.patch.object(M.PC, "_rows_ps", wraps=M._rows_ps):
			lines = [r["cmd"] for r in M._command_rows()]
		self.assertTrue(any("test-kit-python-calls" in l for l in lines), lines[:3])

	def test_windows_and_errors_give_empty_list(self):
		"""Windows and an unreadable table both give []."""
		with mock.patch.object(M.PC, "is_windows", return_value=True):
			self.assertEqual(M._command_rows(), [])
		with mock.patch.object(M.PC, "is_windows", return_value=False), mock.patch.object(M, "proc_rows", side_effect=OSError):
			self.assertEqual(M._command_rows(), [])


class IndexWatchAlive(unittest.TestCase):
	"""index-watch.py alive(): /proc/PID/cmdline decides on Linux."""

	@classmethod
	def setUpClass(cls):
		"""Load index-watch.py from the temp project."""
		os.environ["SESSION_MASTER_PROJECT_DIR"] = PROJ
		sp = importlib.util.spec_from_file_location("kit_index_watch_pc", os.path.join(KIT, "index-watch.py"))
		cls.W = importlib.util.module_from_spec(sp)
		sp.loader.exec_module(cls.W)

	def test_proc_cmdline_without_ps(self):
		"""A /proc cmdline naming this index-watch.py is alive, the watcher of another kit and another program are not; `ps` is never run."""
		real_open = open

		def fake_open(path, *a, **k):
			"""Serve /proc/<pid>/cmdline from a temp file."""
			if str(path).startswith("/proc/") and str(path).endswith("/cmdline"):
				p = os.path.join(TMP, "cmdline")
				return real_open(p, *a, **k)
			return real_open(path, *a, **k)
		own = os.path.join(KIT, "index-watch.py").encode()
		for text, want in ((b"python3\0-I\0" + own + b"\0run\0", True), (b"python3\0-I\0/x/index-watch.py\0run\0", False), (b"sleep\0600\0", False)):
			with real_open(os.path.join(TMP, "cmdline"), "wb") as f:
				f.write(text)
			with mock.patch.object(self.W.os, "kill"), mock.patch("builtins.open", fake_open), \
			     mock.patch.object(self.W.subprocess, "run", side_effect=AssertionError("ps called")):
				self.assertEqual(self.W.alive(os.getpid()), want)

	def test_dead_pid(self):
		"""A pid that does not exist is not alive."""
		p = subprocess.Popen([sys.executable, "-c", "pass"])
		p.wait()
		self.assertFalse(self.W.alive(p.pid))


@unittest.skipIf(WIN, "POSIX only")
class Cwd(unittest.TestCase):
	"""proc_cwd of a live process: /proc (Linux) or libproc through ctypes (macOS)."""

	def test_own_cwd(self):
		"""This process's working directory is found."""
		self.assertEqual(os.path.realpath(M.proc_cwd(os.getpid())), os.path.realpath(os.getcwd()))

	def test_child_cwd(self):
		"""A child started in another folder reports that folder."""
		d = os.path.realpath(tempfile.mkdtemp(prefix="kitpc-cwd-", dir=TMP))
		c = subprocess.Popen([sys.executable, "-c", "import time; print(1, flush=True); time.sleep(600)"], cwd=d, stdout=subprocess.PIPE)
		try:
			self.assertEqual(c.stdout.readline().strip(), b"1")
			self.assertEqual(os.path.realpath(M.proc_cwd(c.pid) or ""), d)
		finally:
			c.kill()
			c.wait()

	@unittest.skipUnless(sys.platform == "darwin", "libproc is macOS only")
	def test_libproc_without_lsof(self):
		"""On macOS the libproc path answers without running lsof; a missing pid gives None."""
		with mock.patch.object(M.subprocess, "run", side_effect=AssertionError("lsof called")):
			self.assertEqual(os.path.realpath(M._cwd_libproc(os.getpid())), os.path.realpath(os.getcwd()))
		self.assertIsNone(M._cwd_libproc(2 ** 22 + 12345))

	def test_libproc_failure_falls_back_to_lsof(self):
		"""When libproc fails the lsof output is used on macOS."""
		out = subprocess.CompletedProcess([], 0, stdout="p1\nn/some/dir\n", stderr="")
		with mock.patch.object(M.PC, "PLATFORM", "darwin"), mock.patch.object(M.PC, "has_proc", return_value=False), \
		     mock.patch.object(M.PC, "_cwd_libproc", return_value=None), mock.patch.object(M.subprocess, "run", return_value=out):
			self.assertEqual(M.proc_cwd(os.getpid()), "/some/dir")


class KeepAwake(unittest.TestCase):
	"""keepawake_argv needs no `sleep` binary."""

	def test_systemd_inhibit_uses_python_sleep(self):
		"""With only systemd-inhibit available the held command is a Python sleep carrying the marker."""
		only = lambda n: "/bin/" + n if n == "systemd-inhibit" else None
		with mock.patch.object(M.PC, "is_windows", return_value=False), mock.patch.object(M.shutil, "which", only):
			argv = M.keepawake_argv(7)
		self.assertEqual(argv[0], "systemd-inhibit")
		self.assertNotIn("sleep", argv)
		self.assertEqual(argv[-4], sys.executable)
		self.assertIn("time.sleep(7)", argv[-1])
		with mock.patch.object(M, "proc_row", return_value={"cmd": " ".join(argv)}):
			self.assertTrue(M.keepawake_alive(5))


if __name__ == "__main__":
	unittest.main(verbosity=2)

"""Exercise watcher commands with an isolated state file and no child processes."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


class Watcher(unittest.TestCase):
	"""Use a controlled process table, signal handler and clock."""

	def setUp(self):
		"""Load the watcher in a fresh state directory."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		root = Path(__file__).resolve().parents[2]
		with patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(root), SESSION_MASTER_DIR=tmp.name):
			self.w = tkit.load_path("watch_fixture", tkit.kit_path("index-watch", root=root))
		self.assertEqual(Path(self.w.STATE).parent, Path(tmp.name))

	def command(self, *args):
		"""Return stdout for an in-process command."""
		with patch.object(sys, "argv", ["index-watch.py", *args]), redirect_stdout(io.StringIO()) as out:
			self.w.main()
			return out.getvalue()

	def test_start_status_stop(self):
		"""Repeated starts share a PID. Only a deliberate stop suppresses a restart."""
		w = self.w
		with patch.object(w.subprocess, "Popen") as spawn, patch.object(w, "alive", return_value=True), \
		     patch.object(w.PC, "stop_process_wait", return_value=True) as stop:
			spawn.return_value.pid = 42
			self.assertIn("not running", self.command("status"))
			self.assertIn("started pid 42", self.command("start", "--every", "7"))
			self.assertIn("running pid 42", self.command("start"))
			spawn.assert_called_once()
			self.assertIn("every 7 s", self.command("status"))
			self.assertIn("stopped pid 42", self.command("stop"))
			stop.assert_called_once_with(42, still_owned=w.alive)
			self.assertTrue(w.read_state()["stopped"])
			self.assertIn("not running", self.command("stop", "--restart"))
			self.assertFalse(w.read_state()["stopped"])

	def test_stop_requires_identity(self):
		"""Unknown commands, process groups and unrelated commands cannot authorize a signal."""
		w = self.w
		with patch.object(w.PC, "pid_alive", return_value=True), patch.object(w.PC, "command_line_of") as cmd, \
		     patch.object(w.PC, "stop_process_wait") as stop:
			for pid, command in ((42, None), (42, "other.py"), (-1, w.SCRIPT), (True, w.SCRIPT)):
				w.write_state({"pid": pid})
				cmd.return_value = command
				self.assertIn("not running", self.command("stop"))
			stop.assert_not_called()

	def test_reused_pid_during_stop(self):
		"""A new command on the same PID during the grace period must never receive SIGKILL."""
		w = self.w
		with patch.object(w.PC, "pid_alive", return_value=True), patch.object(w.PC, "command_line_of", return_value="other.py"), \
		     patch.object(w.PC.os, "kill") as kill:
			self.assertFalse(w.PC.stop_process_wait(42, grace=0, still_owned=w.alive))
			kill.assert_called_once_with(42, w.signal.SIGTERM)

	def test_failure_and_signal(self):
		"""One round records both failures, logs them and clears the PID on a simulated signal."""
		w = self.w
		fail = w.subprocess.CompletedProcess([], 2, stderr="bad index")
		with patch.object(w.PC, "lower_priority") as lower, patch.object(w.signal, "signal") as register, \
		     patch.object(w.subprocess, "run", side_effect=[fail, OSError("missing")]) as run, \
		     patch.object(w.time, "time", return_value=100), patch.object(w.time, "sleep") as tick:
			tick.side_effect = lambda _: register.call_args[0][1]()
			self.command("run")
			lower.assert_called_once()
			self.assertEqual(run.call_count, 2)
			for call in run.call_args_list:
				self.assertEqual(call[1]["env"]["SMK_SEARCH_NO_METRICS"], "1")
			rec = w.read_state()
			self.assertIsNone(rec["pid"])
			self.assertEqual(rec["last_round"], 100)
			self.assertIn("bad index", rec["last_error"])
			self.assertIn("missing", Path(w.LOG).read_text())


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

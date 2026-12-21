"""Exercise watcher commands with an isolated state file and no child processes."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, ExitStack
from unittest.mock import Mock, patch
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

		stack = ExitStack()
		self.addCleanup(stack.close)
		self.pc = self.w.PC
		self.row = stack.enter_context(patch.object(self.pc, "process_row", return_value={
			"pid": 42, "start": "birth", "cmd": "python -I " + self.w.SCRIPT + " run"}))
		stack.enter_context(patch.object(self.pc, "proc_cwd", return_value=str(root)))
		self.live = stack.enter_context(patch.object(self.pc, "pid_alive", return_value=True))
		stack.enter_context(patch.object(self.pc.os, "kill", side_effect=AssertionError("unexpected signal")))
		stack.enter_context(patch.object(self.pc.os, "killpg", create=True, side_effect=AssertionError("unexpected group signal")))
		stack.enter_context(patch.object(self.pc.os, "getpid", return_value=42))
		stack.enter_context(patch.object(self.pc, "command_line_of", return_value=self.row.return_value["cmd"]))
		self.rec = dict(pid=42, lstart="birth", role="index-watch", project=self.pc.folder_key(self.w.ROOT), generation="first")

	def test_failed_stop(self):
		"""Keep the identity and operator intent until exit is confirmed."""
		self.w.write_state(self.rec)
		with patch.object(self.pc, "stop_process_wait", return_value=False) as stop:
			with self.assertRaises(self.w.KitError):
				self.command("stop")
			stop.assert_called_once()
		self.assertEqual(self.w.read_state()["pid"], 42)
		self.assertTrue(self.w.read_state()["stopped"])

	def test_foreign_owner(self):
		"""A matching script alone cannot authorize termination."""
		with patch.object(self.pc, "stop_process_wait") as stop:
			for change in (dict(lstart="previous"), dict(project="other"), dict(role="other"), dict(lstart="")):
				self.w.write_state(dict(self.rec, **change))
				try:
					self.command("stop")
				except self.w.KitError:
					pass
				stop.assert_not_called()

	def test_unknown_start(self):
		"""An inaccessible process table cannot authorize a duplicate start."""
		self.w.write_state(self.rec)
		self.row.return_value = self.live.return_value = None
		with patch.object(self.w.subprocess, "Popen") as spawn:
			spawn.return_value.pid = 55
			with self.assertRaises(self.w.KitError):
				self.command("start")
			spawn.assert_not_called()
		self.assertEqual(self.w.read_state(), self.rec)

	def test_late_child(self):
		"""Even reuse of the same PID cannot let a delayed startup claim another generation."""
		from types import SimpleNamespace
		self.w.write_state(self.rec)
		with patch.object(self.w.PC, "lower_priority"), patch.object(self.w.signal, "signal"), \
		     patch.object(self.w, "one_round", side_effect=AssertionError("late round")):
			self.w.cmd_run(SimpleNamespace(every=2, generation="old"))
		self.assertEqual(self.w.read_state(), self.rec)

	def test_old_maintenance_request(self):
		"""A delayed repair cannot stop a new generation or undo a deliberate stop."""
		self.w.write_state(self.rec)
		with patch.object(self.pc, "stop_process_wait") as stop, patch.object(self.w.subprocess, "Popen") as spawn:
			self.assertIn("running pid", self.command("start", "--automatic", "--replace-generation", "old"))
			self.w.write_state(dict(self.rec, pid=None, stopped=True))
			with self.assertRaises(self.w.KitError):
				self.command("start", "--automatic")
			stop.assert_not_called()
			spawn.assert_not_called()

	def test_group_escalation(self):
		"""Signal only a verified group leader and wait for positive exit evidence."""
		verify = Mock(return_value=True)
		with patch.object(self.pc.os, "getpid", return_value=91), patch.object(self.pc, "is_windows", return_value=False), \
		     patch.object(self.pc.os, "getpgid", create=True, return_value=42) as group, patch.object(self.pc.os, "killpg") as send:
			self.live.side_effect = [True, False]
			self.assertTrue(self.pc.stop_process_wait(42, grace=0, still_owned=verify, group=True))
			self.assertEqual(verify.call_count, 2)
			self.assertEqual(send.call_count, 2)
			group.return_value = 100
			self.assertFalse(self.pc.stop_process_wait(42, grace=0, still_owned=verify, group=True))
			self.assertEqual(send.call_count, 2)

	def test_hidden_or_misleading_command(self):
		"""An argument naming the right script cannot establish the running role."""
		self.w.write_state(self.rec)
		with patch.object(self.pc, "stop_process_wait") as stop:
			for cmd in ("", "wrapper /bin/python -I " + self.w.SCRIPT + " run", "python -I " + self.w.SCRIPT + " status"):
				self.row.return_value["cmd"] = cmd
				with self.assertRaises(self.w.KitError):
					self.command("stop")
			stop.assert_not_called()

	def test_refuse_before_first_signal(self):
		"""Lost ownership before termination forbids both signals."""
		with patch.object(self.pc.os, "getpid", return_value=91), patch.object(self.pc.os, "kill") as kill:
			self.assertFalse(self.pc.stop_process_wait(42, grace=0, still_owned=lambda pid: False))
			kill.assert_not_called()

	def command(self, *args):
		"""Return stdout for an in-process command."""
		with patch.object(sys, "argv", ["index-watch.py", *args]), redirect_stdout(io.StringIO()) as out:
			self.w.main()
			return out.getvalue()

	def test_start_status_stop(self):
		"""Repeated starts share a PID. Only a deliberate stop suppresses a restart."""
		w = self.w
		with patch.object(w.subprocess, "Popen") as spawn, patch.object(w, "owner", side_effect=lambda r: "alive" if r.get("pid") else "dead"), \
		     patch.object(w.PC, "stop_process_wait", return_value=True) as stop:
			spawn.return_value.pid = 42
			spawn.return_value.poll.return_value = None
			self.assertIn("not running", self.command("status"))
			self.assertIn("started pid 42", self.command("start", "--every", "7"))
			self.assertIn("running pid 42", self.command("start"))
			spawn.assert_called_once()
			self.assertIn("every 7.00 s", self.command("status"))
			self.assertIn("stopped pid 42", self.command("stop"))
			stop.assert_called_once()
			self.assertTrue(stop.call_args.kwargs["group"])
			self.assertTrue(w.read_state()["stopped"])
			self.assertIn("not running", self.command("stop", "--restart"))
			self.assertFalse(w.read_state()["stopped"])

	def test_start_waits_for_exec(self):
		"""A child whose command line still reads empty (Linux, exec not finished) is retried; one that never matches is refused."""
		import itertools
		w = self.w
		reads = []

		def row(pid):
			"""The first three reads show the bracketed name /proc gives while the command line is empty."""
			reads.append(pid)
			return {"pid": 42, "start": "birth", "cmd": "[python3]" if len(reads) <= 3 else " ".join(spawn.call_args[0][0])}
		with patch.object(w.subprocess, "Popen") as spawn, patch.object(w.time, "sleep"), \
		     patch.object(w.time, "monotonic", side_effect=itertools.count(1000.0, 0.25)):
			spawn.return_value.pid = 42
			spawn.return_value.poll.return_value = None
			self.row.side_effect = row
			self.assertIn("started pid 42", self.command("start", "--every", "7"))
			self.assertGreater(len(reads), 3)
			os.unlink(w.STATE)
			self.row.side_effect = lambda pid: {"pid": 42, "start": "birth", "cmd": "[python3]"}
			with self.assertRaisesRegex(w.KitError, "child identity unconfirmed"):
				self.command("start", "--every", "7")
			self.assertEqual(w.read_state(), {})

	def test_stop_requires_identity(self):
		"""Unknown commands, process groups and unrelated commands cannot authorize a signal."""
		w = self.w
		with patch.object(w.PC, "pid_alive", return_value=True), patch.object(w.PC, "command_line_of") as cmd, \
		     patch.object(w.PC, "stop_process_wait") as stop:
			for pid, command in ((42, None), (42, "other.py"), (-1, w.SCRIPT), (True, w.SCRIPT)):
				w.write_state({"pid": pid})
				cmd.return_value = command
				with self.assertRaises(w.KitError):
					self.command("stop")
			stop.assert_not_called()

	def test_reused_pid_during_stop(self):
		"""A new command on the same PID during the grace period must never receive SIGKILL."""
		w = self.w
		with patch.object(w.PC, "pid_alive", return_value=True), patch.object(w.PC.os, "getpid", return_value=50), \
		     patch.object(w.PC.os, "kill") as kill:
			self.assertFalse(w.PC.stop_process_wait(42, grace=0, still_owned=Mock(side_effect=[True, False])))
			kill.assert_called_once_with(42, w.signal.SIGTERM)

	def test_timeout_log(self):
		"""Round subprocess timeout values before logging a failed round."""
		w = self.w
		with patch.object(w.subprocess, "run", side_effect=w.subprocess.TimeoutExpired("fixture", 59.99995787499938)):
			self.assertIn("timed out after 60.00 s", w.one_round([]))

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

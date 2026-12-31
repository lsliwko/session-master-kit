"""Live scenarios for test-kit-lock-timeouts-fences-and-damaged-records.py. Run via integration/run.py."""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-lock-timeouts-fences-and-damaged-records")
KIT = base.KIT
M = base.M
PC = base.PC
PROJ = base.PROJ
SF = base.SF
STATE = base.STATE
get = base.get
held = base.held
mock = base.mock
quiet = base.quiet
run = base.run
socket = base.socket
subprocess = base.subprocess
time = base.time
urllib = base.urllib


class GuardLock(base.GuardLock):
	"""Check lock deadlines and hook behavior under contention."""
	def test_lock_ex_timeout(self):
		"""platform_compat.lock_ex returns False after its timeout on every system."""
		path = os.path.join(STATE, "x.lock")
		with held(path), open(path, "a+") as f:
			t0 = time.monotonic()
			self.assertFalse(PC.lock_ex(f, timeout=0.3))
			self.assertLess(time.monotonic() - t0, 60)
		with open(path, "a+") as f:
			self.assertTrue(PC.lock_ex(f, timeout=0.3))

	def test_hook_skips_its_write(self):
		"""The agent hook ends after about 2 s with exit code 0 and registers nothing."""
		data = {"hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_response": {"agentId": "abcd1234"},
		        "tool_input": {"prompt": "Status file: docs/agent-status/job1.md", "description": "d"}}
		with held(M.GUARD, 125):
			rc, _, err, took = run("agent-hook", data=data)
			self.assertEqual(rc, 0, err)
			self.assertLess(took, 100)
			self.assertEqual(M.read_procs(), [])
		rc, _, err, _ = run("agent-hook", data=data)
		self.assertEqual([e["agent"] for e in M.read_procs()], ["job1"], err)

	def test_hook_still_blocks_protected_files(self):
		"""When the election of a master cannot get the lock, a write of a protected file is denied, not let through."""
		self.dead_master()
		data = {"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": os.path.join(PROJ, M.PROTECTED_FILES[0])}}
		with held(M.GUARD, 125):
			rc, out, err, took = run("hook", data=data)
		self.assertLess(took, 100)
		self.assertIn("BLOCKED (master lock)", out + err)
		self.assertIn("UNKNOWN", out + err)
		self.assertNotEqual(rc, 1, err)

	def test_detached_watcher_keeps_waiting(self):
		"""The after-demo watcher has no caller that could repeat it: it waits longer than a command."""
		with mock.patch.object(SF, "COMMAND_WAIT", 0.2), held(M.GUARD, 1):
			quiet(M.after_demo_watch)
		self.assertIn(b"queue empty", get(M.AFTER_LOG))


class Files(base.Files):
	"""Check how a manually started dashboard records its state."""
	def test_dashboard_started_by_hand(self):
		"""dashboard.py started without SESSION_MASTER_PROJECT_DIR is found and stopped by `dashboard --stop`."""
		with socket.socket() as s:
			s.bind(("127.0.0.1", 0))
			port = s.getsockname()[1]
		env = {k: v for k, v in os.environ.items() if k != "SESSION_MASTER_PROJECT_DIR"}
		srv = subprocess.Popen([sys.executable, "-I", os.path.join(KIT, "dashboard.py"), "--port", str(port)], cwd=PROJ, env=env,
		                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		# Reap our child while the CLI checks for its exit. A zombie still answers kill(pid, 0).
		reaper = threading.Thread(target=srv.wait)
		reaper.start()
		try:
			end = time.monotonic() + 200
			while True:
				try:
					urllib.request.urlopen("http://127.0.0.1:%d/v2/dashboard" % port, timeout=100).close()
					break
				except OSError:
					self.assertLess(time.monotonic(), end, "the dashboard does not answer")
					time.sleep(0.2)
			rc, out, err, _ = run("dashboard", "--stop", "--dir", PROJ, "--port", str(port), script="kit_cli.py", env=env)
			self.assertEqual(rc, 0, out + err)
			reaper.join(100)
			self.assertFalse(reaper.is_alive(), "dashboard did not exit after --stop")
		finally:
			if srv.poll() is None:
				srv.kill()
			reaper.join()


class LockGaps(base.LockGaps):
	"""Bound the wait for a best-effort lock."""
	def test_best_effort_lock_has_a_limit(self):
		"""lock_best_effort returns after its timeout when the lock stays busy."""
		path = os.path.join(STATE, "busy.lock")
		with held(path):
			with open(path, "a+") as f:
				t0 = time.monotonic()
				PC.lock_best_effort(f, 0.3)
				self.assertLess(time.monotonic() - t0, 60)


if __name__ == "__main__":
	cases.run(GuardLock, Files, LockGaps)

#!/usr/bin/env python3
"""A hook never waits as long as a command for a lock: with every state file held by another handle, `hook` returns within HOOK_WAIT
(plus start-up time) and a command ends with one `ERROR:` line after COMMAND_WAIT. Timing based, so it lives in the integration pack.
Usage: python3 -I live_hook_lock_wait.py [KIT_ROOT]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
TMP = tempfile.mkdtemp(prefix="kithlw-")
HOOK_WAIT, COMMAND_WAIT = 0.5, 6.0
# Runs master.py as __main__ with the two waits shortened (the module that owns them is the shared state-file module).
CODE = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);sys.argv=[sys.argv[1]+'/master.py']+sys.argv[2:];"
        "import platform_compat as p;sys.modules['smk_platform_compat']=p;sf=p.state_files();sf.HOOK_WAIT=%s;sf.COMMAND_WAIT=%s;"
        "runpy.run_path(sys.argv[0],run_name='__main__')" % (HOOK_WAIT, COMMAND_WAIT))
PAYLOAD = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": "docs/a.md", "content": "x"}}


def tearDownModule():
	"""Remove the temp project."""
	shutil.rmtree(TMP, ignore_errors=True)


class LockWait(unittest.TestCase):
	"""Hook and command against held locks."""

	@classmethod
	def setUpClass(cls):
		"""A project with its own kit copy and a claimed master."""
		cls.proj, cls.state = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
		os.makedirs(os.path.join(cls.proj, ".claude"))
		cls.kit = tkit.copy_kit(os.path.join(cls.proj, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
		cls.env = tkit.clean_env(CLAUDE_PROJECT_DIR=cls.proj, CLAUDE_MASTER_DIR=cls.state, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                         MASTER_NO_PLUGINS="1", CLAUDE_SESSION_PID=str(os.getpid()))
		rc, out, err = tkit.run_script(os.path.join(cls.kit, "master.py"), "claim", "owner", env=cls.env, cwd=cls.proj)
		assert rc == 0, out + err

	def run_held(self, *args, stdin=None):
		"""Run master.py ARGS while this process holds every file of the state folder; return (exit code, seconds, stdout, stderr)."""
		m = tkit.load("master", folder=self.kit, alias="kit_master_hold")
		files = []
		try:
			for d, _dirs, names in os.walk(self.state):
				for n in names:
					f = open(os.path.join(d, n), "a+")
					files.append(f)
					try:
						m.lock_ex(f, 2)
					except Exception:
						pass
			t = time.monotonic()
			r = subprocess.run([sys.executable, "-I", "-c", CODE, self.kit] + list(args), env=self.env, cwd=self.proj, input=stdin,
			                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
			return r.returncode, time.monotonic() - t, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
		finally:
			for f in files:
				f.close()

	def test_hook_returns_within_hook_wait(self):
		"""The hook gives up after about HOOK_WAIT, far below COMMAND_WAIT, and never prints a traceback."""
		rc, secs, out, err = self.run_held("hook", stdin=json.dumps(PAYLOAD).encode())
		self.assertIn(rc, (0, 2), err)
		self.assertLess(secs, COMMAND_WAIT - 2, "the hook waited like a command (%.1f s)" % secs)
		self.assertNotIn("Traceback", err)

	def test_command_waits_command_wait(self):
		"""A command that needs the lock waits for COMMAND_WAIT and ends with exit code 1 and one `ERROR:` line."""
		rc, secs, out, err = self.run_held("post", "--from", "me", "text")
		self.assertEqual(rc, 1, out + err)
		self.assertGreater(secs, COMMAND_WAIT - 1.0)
		lines = [l for l in err.splitlines() if l.strip()]
		self.assertEqual(len(lines), 1, err)
		self.assertTrue(lines[0].startswith("ERROR: "), err)


if __name__ == "__main__":
	unittest.main(verbosity=2)

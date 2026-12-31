#!/usr/bin/env python3
"""Exercise the real lock, election and ledger checks with an isolated process inventory."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
M = tkit.load_path("ownership_master", Path(tkit.kit_path("master", root=ROOT)), register=True)


class OwnerTest(unittest.TestCase):
	"""Tests for session ownership and sibling-thread authorization."""
	def setUp(self):
		"""Create the temp state folder and the environment of the test session."""
		stack = contextlib.ExitStack()
		self.addCleanup(stack.close)
		tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
		stack.enter_context(patch.dict(os.environ, {"HOME": str(tmp), "USERPROFILE": str(tmp), "MASTER_LEDGER_FILE": str(tmp / "ledger.jsonl")}, clear=True))
		stack.enter_context(patch.multiple(M, LOCK=str(tmp / "master.json"), FENCE_FILE=str(tmp / "fence"),
		                                GUARD=str(tmp / "guard"), REPO=str(tmp)))
		self.lock = {"pid": 4567, "lstart": "first", "name": "original", "fence_token": 10, "provider": "gpt",
		             "session_id": "shared-root", "thread_id": "thread-a"}
		M.write_lock(self.lock)
		self.row = stack.enter_context(patch.object(M, "proc_row", return_value={"start": "first"}))
		self.elect = stack.enter_context(patch.object(M, "repo_sessions", return_value=[]))

	def test_restricted_inventory_preserves_lock_and_blocks_writers(self):
		"""Check: restricted inventory preserves lock and blocks writers."""
		self.row.return_value = None
		with patch.object(M.PC, "is_windows", return_value=False), patch.object(M.os, "kill", side_effect=PermissionError):
			self.assertEqual(M.owner_state(self.lock), "unknown")
			self.assertIn("UNKNOWN", M.master_blocks(4567))
			with patch.object(M, "session_pid_and_provider", return_value=(8888, "gpt")):
				with self.assertRaisesRegex(M.KitError, "UNKNOWN"):
					M.claim("other")
			with self.assertRaisesRegex(M.KitError, "BLOCKED"):
				M._submod("ledger").ledger_append([{"kind": "t", "id": 1, "event": "done"}])
			self.assertFalse(Path(os.environ["MASTER_LEDGER_FILE"]).exists())
			self.elect.assert_not_called()
			self.assertEqual(M.read_lock(), self.lock)

	def test_unreadable_process_table_is_not_another_master(self):
		"""A ps read that fails at one hop of the parent walk is retried; a table that stays unreadable is not reported as another master."""
		M.write_lock(dict(self.lock, pid=100, provider="claude", session_id=None, thread_id=None))
		rows = {300: (200, "python3 -I runner.py"), 200: (100, "bash"), 100: (1, "claude")}
		failures = [1]

		def ps(pid):
			"""Table row of PID; the row of the middle hop is missing while FAILURES lasts (a slow or failed ps)."""
			if pid == 200 and failures[0]:
				failures[0] -= 1
				return None
			return rows.get(pid)

		def read_again(pid):
			"""The same row as a retry reads it, from the process itself."""
			row = ps(pid)
			return row and {"pid": pid, "ppid": row[0], "cmd": row[1]}
		os.environ["SESSION_MASTER_PID"] = "300"
		with patch.object(M, "ps", side_effect=ps), patch.object(M.PC, "process_row", side_effect=read_again), \
		     patch.object(M.PC, "pid_alive", return_value=True), patch("time.sleep"):
			self.assertEqual(M.session_pid_and_provider(300), (100, "claude"))
			self.assertIsNone(M.master_blocks(M.session_pid(300)))
			failures[0] = 99
			me = M.session_pid(300)
			self.assertEqual(me, 300)
			self.assertIn("process list unreadable", M.master_blocks(me))
			failures[0] = 99
			with patch.object(M, "session_pid", return_value=me), self.assertRaisesRegex(M.KitError, "process list unreadable"):
				M._submod("ledger").ledger_append([{"kind": "t", "id": 1, "event": "done"}])
		with patch.object(M, "ps", side_effect=lambda pid: None if pid == 200 else rows.get(pid)), \
		     patch.object(M.PC, "pid_alive", return_value=False), patch("time.sleep") as sleep:
			self.assertEqual(M.session_pid(300), 300)
			sleep.assert_not_called()
			self.assertEqual(M.master_blocks(300), "original")

	def test_windows_missing_inventory_never_signals_process(self):
		"""Check: windows missing inventory never signals process."""
		self.row.return_value = None
		with patch.object(M.PC, "is_windows", return_value=True), patch.object(M.PC, "_rows_win", return_value=[]), \
		     patch.object(M.PC, "_win_start", return_value=None), patch.object(M.os, "kill") as kill:
			self.assertEqual(M.owner_state(self.lock), "unknown")
			kill.assert_not_called()

	def test_unreadable_lock_cannot_be_replaced_or_bypassed(self):
		"""Check: unreadable lock cannot be replaced or bypassed."""
		Path(M.LOCK).write_text("{")
		self.assertIn("UNKNOWN", M.master_blocks(4567))
		self.elect.assert_not_called()
		with patch.object(M, "master_blocks", side_effect=OSError):
			with self.assertRaisesRegex(M.KitError, "BLOCKED"):
				M._submod("ledger").master_only_write("ledger")
		self.assertEqual(Path(M.LOCK).read_text(), "{")

	def test_reused_pid_gets_new_fence(self):
		"""Check: reused pid gets new fence."""
		self.row.return_value = {"start": "second"}
		self.elect.return_value = [(1, 4567)]
		self.assertEqual(M.owner_state(self.lock), "dead")
		self.assertIn("stale fence", M.master_blocks(4567, fence_token=10))
		self.assertEqual(M.read_lock()["lstart"], "second")
		self.assertEqual(M.current_fence_token(), 11)
		self.assertIsNone(M.master_blocks(4567, fence_token=11))

	def test_confirmed_exit_allows_recovery(self):
		"""Check: confirmed exit allows recovery."""
		self.row.return_value = None
		with patch.object(M.PC, "is_windows", return_value=False), patch.object(M.os, "kill", side_effect=ProcessLookupError):
			self.assertEqual(M.owner_state(self.lock), "dead")
			self.assertIsNone(M.live_lock())
			self.elect.assert_called_once()
			self.assertIn("stale fence", M.master_blocks(4567, fence_token=10))

	def test_shared_root_does_not_authorize_sibling_thread(self):
		"""Check: shared root does not authorize sibling thread."""
		os.environ.update(CODEX_SESSION_ID="shared-root", CODEX_THREAD_ID="thread-b")
		self.assertIn("thread mismatch", M.master_blocks(4567))
		os.environ["CODEX_THREAD_ID"] = "thread-a"
		self.assertIsNone(M.master_blocks(4567))
		self.assertIn("stale fence", M.master_blocks(4567, fence_token=9))

	def test_attribution_uses_owner_thread_not_last_provider_session(self):
		"""Check: attribution uses owner thread not last provider session."""
		ledger = M._submod("ledger")
		rows = [{"kind": "session", "provider": "gpt", "session": "rollout-date-" + thread, "model": model}
		        for thread, model in (("thread-a", "owner"), ("thread-b", "unrelated"))]
		stats = Path(M.LOCK).parent / "session-stats.jsonl"
		stats.write_text("".join(json.dumps(row) + "\n" for row in rows))
		with patch.object(M, "STATE", str(stats.parent)), patch.object(M, "session_provider", return_value="gpt"):
			self.assertEqual(ledger._current_session_model_provider(), ("owner", "gpt"))
			stats.write_text(json.dumps(rows[1]))
			self.assertEqual(ledger._current_session_model_provider(), ("", "gpt"))

	def test_legacy_lock_and_transient_caller(self):
		"""Check: legacy lock and transient caller."""
		self.assertEqual(M.owner_state({"pid": 4567}), "alive")
		os.environ["SESSION_MASTER_PID"] = str(os.getpid())
		with patch.object(M, "ps", return_value=None):
			with self.assertRaises(M.KitError):
				M.claim("cli")
		self.assertEqual(M.read_lock(), self.lock)

	def test_stale_claim_and_who_preserve_generation(self):
		"""Check: stale claim and who preserve generation."""
		os.environ["SESSION_MASTER_FENCE_TOKEN"] = "9"
		with patch.object(M, "session_pid_and_provider", return_value=(4567, "gpt")):
			with self.assertRaisesRegex(M.KitError, "stale fence"):
				M.claim("stale")
		self.row.side_effect = PermissionError
		with patch.object(M, "plugin_report"), patch.object(M, "plugin_command", return_value=False), patch.object(sys, "argv", ["master.py", "who"]), contextlib.redirect_stdout(io.StringIO()) as output:
			with self.assertRaises(SystemExit) as raised:
				M.main()
		self.assertEqual(raised.exception.code, 4)
		self.assertIn("UNKNOWN", output.getvalue())
		self.assertEqual(M.read_lock(), self.lock)


RESUME = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("resume_master", sys.argv[1])
M = importlib.util.module_from_spec(spec); sys.modules["resume_master"] = M; spec.loader.exec_module(M)
M.session_pid_and_provider = lambda start=None: (int(sys.argv[3]), sys.argv[4] or None)
M.repo_sessions = lambda: []
from smk.install import master_hooks
master_hooks.refresh = lambda claim: None	# the claim would write hook settings into the folder above the kit under test
M.session_hook() if sys.argv[2] == "session" else M.prompt_hook()
"""


class ResumedSession(unittest.TestCase):
	"""A restarted session (same session id, new process) gets the master role back through the session or prompt hook."""
	def setUp(self):
		"""Create a state folder, one live process per session and the lock of an ended one."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.state = os.path.join(tmp.name, "state")
		os.makedirs(self.state)
		self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "CLAUDE", "CODEX", "MASTER_"))}
		self.env.update(SESSION_MASTER_DIR=self.state, SESSION_MASTER_STATE_ROOT=os.path.join(tmp.name, "root"), MASTER_NO_PLUGINS="1",
		                MASTER_LEDGER_FILE=os.path.join(tmp.name, "ledger.jsonl"))
		self.live = [self.process("import sys; sys.stdin.read()") for _ in range(2)]
		gone = self.process("pass")
		gone.wait()
		self.lock = {"name": "boss", "pid": gone.pid, "lstart": "first", "fence_token": 7, "provider": "claude", "session_id": "sid-1"}

	def process(self, code):
		"""Start a Python process running CODE; it is ended with the test."""
		p = subprocess.Popen([sys.executable, "-I", "-c", code], stdin=subprocess.PIPE)
		self.addCleanup(p.wait)
		self.addCleanup(p.kill)
		return p

	def start(self, lock, hook="session", payload=None, provider="claude", pid=None, env=None):
		"""Write LOCK (unless None) and start the HOOK of a session with process PID; returns the hook process."""
		if lock is not None:
			Path(self.state, "master.json").write_text(json.dumps(lock))
		p = subprocess.Popen([sys.executable, "-I", "-c", RESUME, tkit.kit_path("master", root=ROOT), hook, str(pid or self.live[0].pid), provider],
		                     env=dict(self.env, **(env or {})), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
		event = {"session": "SessionStart", "prompt": "UserPromptSubmit"}[hook]
		p.stdin.write(json.dumps(dict({"hook_event_name": event, "session_id": "sid-1", "source": "resume", "prompt": "go"}, **(payload or {}))))
		p.stdin.close()
		p.stdin = None
		return p

	def finish(self, p):
		"""Wait for the hook process P; returns (its output, the lock afterwards)."""
		out, err = p.communicate(timeout=300)
		self.assertEqual(p.returncode, 0, err)
		return out, json.loads(Path(self.state, "master.json").read_text())

	def test_same_session_gets_the_role_back(self):
		"""Both hooks claim for the new process under the old name with a new fence token and answer with one JSON line."""
		for hook in ("session", "prompt"):
			with self.subTest(hook=hook):
				out, lock = self.finish(self.start(self.lock, hook))
				self.assertEqual((lock["name"], lock["pid"], lock["session_id"], lock["provider"]), ("boss", self.live[0].pid, "sid-1", "claude"))
				self.assertGreater(lock["fence_token"], 7)
				text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
				self.assertIn("Master role: RECLAIMED", text)
				self.assertEqual(len(text.splitlines()), 1)

	def test_every_other_case_leaves_the_lock(self):
		"""Another or empty id, another provider or thread, a live, unknown or elected owner, and a sub-agent change nothing."""
		live = dict(self.lock, pid=self.live[1].pid, lstart=M.proc_start_time(self.live[1].pid))
		cases = {
			"other id": (self.lock, {"payload": {"session_id": "sid-2"}}),
			"empty id": (dict(self.lock, session_id=""), {"payload": {"session_id": ""}}),
			"no id, same name": ({k: v for k, v in self.lock.items() if k != "session_id"}, {}),
			"other provider": (dict(self.lock, provider="gpt"), {}),
			"unknown provider": ({k: v for k, v in self.lock.items() if k != "provider"}, {"provider": ""}),
			"other thread": (dict(self.lock, provider="gpt", thread_id="a"), {"provider": "gpt", "env": {"CODEX_THREAD_ID": "b"}}),
			"live owner": (live, {}),
			"unknown owner": (dict(self.lock, pid=0), {}),
			"elected session": (dict(live, name=None, elected=True, session_id=None, dead=[self.lock]), {}),
			"sub-agent id": (self.lock, {"payload": {"agent_id": "a1"}}),
			"sub-agent transcript": (self.lock, {"payload": {"transcript_path": "/x/sid-1/subagents/agent-a1.jsonl"}}),
		}
		for name, (lock, options) in cases.items():
			with self.subTest(case=name):
				out, after = self.finish(self.start(lock, **options))
				self.assertEqual(after, lock)
				self.assertNotIn("RECLAIMED", out)

	def test_two_processes_with_one_id(self):
		"""Two restarts of one session at the same time: one owner, one new fence token, one message."""
		for _ in range(3):
			first = self.start(self.lock)
			runs = [self.finish(p) for p in (first, self.start(None, pid=self.live[1].pid))]
			lock = json.loads(Path(self.state, "master.json").read_text())
			self.assertEqual(sum("RECLAIMED" in out for out, _ in runs), 1)
			self.assertIn(lock["pid"], [p.pid for p in self.live])
			self.assertIn("pid %d, fence #%d" % (lock["pid"], lock["fence_token"]), "".join(out for out, _ in runs))


if __name__ == "__main__":
	unittest.main()

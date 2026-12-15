#!/usr/bin/env python3
"""Exercise the real lock, election and ledger checks with an isolated process inventory."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ownership_master", ROOT / "session-master-kit/master.py")
M = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = M
SPEC.loader.exec_module(M)


class OwnerTest(unittest.TestCase):
	"""Tests for session ownership and sibling-thread authorization."""
	def setUp(self):
		"""Create the temp state folder and the environment of the test session."""
		stack = contextlib.ExitStack()
		self.addCleanup(stack.close)
		tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
		stack.enter_context(patch.dict(os.environ, {"MASTER_LEDGER_FILE": str(tmp / "ledger.jsonl")}, clear=True))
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
				with self.assertRaisesRegex(SystemExit, "UNKNOWN"):
					M.claim("other")
			with self.assertRaisesRegex(SystemExit, "BLOCKED"):
				M._submod("ledger").ledger_append([{"kind": "t", "id": 1, "event": "done"}])
			self.assertFalse(Path(os.environ["MASTER_LEDGER_FILE"]).exists())
			self.elect.assert_not_called()
			self.assertEqual(M.read_lock(), self.lock)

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
			with self.assertRaisesRegex(SystemExit, "BLOCKED"):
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
			with self.assertRaises(SystemExit):
				M.claim("cli")
		self.assertEqual(M.read_lock(), self.lock)

	def test_stale_claim_and_who_preserve_generation(self):
		"""Check: stale claim and who preserve generation."""
		os.environ["SESSION_MASTER_FENCE_TOKEN"] = "9"
		with patch.object(M, "session_pid_and_provider", return_value=(4567, "gpt")):
			with self.assertRaisesRegex(SystemExit, "stale fence"):
				M.claim("stale")
		self.row.side_effect = PermissionError
		with patch.object(M, "plugin_report"), patch.object(M, "plugin_command", return_value=False), patch.object(sys, "argv", ["master.py", "who"]), contextlib.redirect_stdout(io.StringIO()) as output:
			with self.assertRaises(SystemExit) as raised:
				M.main()
		self.assertEqual(raised.exception.code, 4)
		self.assertIn("UNKNOWN", output.getvalue())
		self.assertEqual(M.read_lock(), self.lock)


if __name__ == "__main__":
	unittest.main()

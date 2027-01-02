#!/usr/bin/env python3
"""Faults of the hooks and the write checks: claims and permits, the install gate, compaction snapshots, the inbox notice and the stop chain.
Every process, clock and race is simulated; a temporary project holds all files. Usage: python3 -I test-kit-review-hooks.py"""
import atexit, contextlib, io, json, os, shutil, signal, sys, tempfile, threading, unittest
from unittest import mock
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitrevh-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_AGENT"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
                  MASTER_LEDGER_FILE=os.path.join(TMP, "ledger.jsonl"))	# its database stays in the state folder, not in this checkout
M = tkit.load("master")
from smk.hooks import before_tool, codex_patch, common, events, main_context, served, stop, write_gate  # noqa: E402
from smk.session import home, file_locks, master_lock, processes, shell_commands, write_places  # noqa: E402
T = events._submod("context_tuning")
P = home.P
os.makedirs(home.STATE, exist_ok=True)


def claim(path):
	"""A claim of another session on PATH."""
	file_locks.write_file_locks({path: {"owner": "x", "pid": os.getpid(), "session_id": "other"}})


class Claims(unittest.TestCase):
	"""Claims, permits and the targets of an edit."""

	def tearDown(self):
		file_locks.write_file_locks({})

	def test_relative_edit_meets_the_claim(self):
		claim("tests/kit.py")
		data = {"tool_name": "Edit", "tool_input": {"file_path": "kit.py"}, "cwd": os.path.join(home.REPO, "tests"), "session_id": "me"}
		self.assertIn("file lock", before_tool._tool_restriction(data, "") or "")

	def test_edit_waits_while_the_claims_are_not_known(self):
		data = {"tool_name": "Edit", "tool_input": {"file_path": "kit.py"}, "cwd": os.path.join(home.REPO, "tests"), "session_id": "me"}
		for error in (before_tool.KitError("planted"), TimeoutError("planted")):
			with mock.patch.object(file_locks, "read_file_locks", side_effect=error):
				self.assertRegex(before_tool._tool_restriction(data, "") or "", "file lock.*not known.*planted")

	def test_the_ledger_can_be_repaired_while_the_claims_are_not_known(self):
		from smk.agents.registry import LEDGER
		data = {"tool_name": "Edit", "tool_input": {"file_path": LEDGER}, "cwd": home.REPO, "session_id": "me"}
		with mock.patch.object(file_locks, "read_file_locks", side_effect=before_tool.KitError("planted")):
			self.assertNotIn("file lock", before_tool._tool_restriction(data, "") or "")

	def test_agent_named_by_its_transcript_does_not_own_the_claim(self):
		with mock.patch.object(P, "hook_agent_id", return_value=""), mock.patch.object(P, "transcript_agent_id", return_value="b"):
			self.assertFalse(common._hook_agent_owns({"transcript_path": "/x/agent-b.jsonl"}, {"owner": "a"}))

	def test_patch_in_any_field_meets_the_claim(self):
		claim("a.txt")
		payload = {"tool_name": "apply_patch", "cwd": home.REPO, "session_id": "me",
		           "tool_input": {"input": "*** Begin Patch\n*** Update File: a.txt\n@@\n-a\n+b\n*** End Patch\n"}}
		err = io.StringIO()
		with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
			rc = codex_patch.main()
		self.assertEqual(rc, 2, err.getvalue())

	def test_permit_is_literal(self):
		key = write_places._owner(os.path.join(home.PROJECT, "zz-notes", "x"))[0]
		with mock.patch.object(write_places, "permits", return_value=[{"project": key, "path": "zz-notes/rev[1].md"}]):
			self.assertIsNone(write_places.refused(os.path.join(home.PROJECT, "zz-notes", "rev[1].md")))
			self.assertTrue(write_places.refused(os.path.join(home.PROJECT, "zz-notes", "rev1.md")))

	def test_drive_path_is_a_target(self):
		for name in ("cp", "mv"):
			writes = write_places.shell_writes(shell_commands.read("%s local.txt C:/work/local.txt" % name, TMP))
			self.assertTrue(any("work" in w.path for w in writes), (name, writes))

	def test_many_folder_changes_are_bounded(self):
		commands = [(["cd", "d%d" % i], None, None) for i in range(16)]
		self.assertEqual(write_places._folders(commands, "/w"), set())


class Gate(unittest.TestCase):
	"""The install gate."""

	def denied(self, tool, inp):
		flag = os.path.join(TMP, "gate.on")
		tkit.write(flag, "")
		payload = {"tool_name": tool, "tool_input": inp, "cwd": os.path.join(TMP, "art"), "hook_event_name": "PreToolUse"}
		out, err = io.StringIO(), io.StringIO()
		with mock.patch.object(write_gate, "DIRS", ["art/"]), mock.patch.object(write_gate, "FLAG", flag), \
		     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
			write_gate.main()
		return "install gate" in out.getvalue() + err.getvalue()

	def test_relative_path_inside_a_gated_folder(self):
		self.assertTrue(self.denied("Write", {"file_path": "sample.txt"}))

	def test_only_running_the_install_script_passes(self):
		for cmd, denied in (("cp tools/install.py art/x", True), ("python3 -I tools/install.py art/x", False),
		                    ("tools/install.py art/x", False), ("python3 tools/install.py a; cp a art/x", True)):
			self.assertEqual(self.denied("Bash", {"command": cmd}), denied, cmd)


class Master(unittest.TestCase):
	"""Messages of the master role."""

	def test_dead_master_is_not_kept(self):
		lock = {"name": "A", "pid": 999999999, "session_id": "B", "fence_token": 1}
		T.write_snapshot(home.STATE, {"session_id": "B", "agents": []}, P.write_atomic)
		with mock.patch.object(master_lock, "read_lock", return_value=lock), mock.patch.object(master_lock, "master_blocks", return_value=None):
			text = common.compaction_reinject_text({"session_id": "B"}) or ""
			is_master = common.compaction_snapshot({"session_id": "B"})[0]
		self.assertNotIn("KEPT", text)
		self.assertFalse(is_master)

	def test_damaged_lock_shows_no_inbox(self):
		tkit.write(os.path.join(home.STATE, "master.json"), "{damaged")
		tkit.write(os.path.join(home.STATE, "master-inbox.jsonl"), json.dumps({"from": "a", "text": "secret"}) + "\n")
		try:
			self.assertIsNone(main_context.unread_inbox_notice("B"))
		finally:
			os.remove(os.path.join(home.STATE, "master.json"))
			os.remove(os.path.join(home.STATE, "master-inbox.jsonl"))

	def test_key_belongs_to_the_text_shown(self):
		inbox = os.path.join(home.STATE, "master-inbox.jsonl")
		tkit.write(inbox, json.dumps({"from": "a", "text": "update"}) + "\n")
		try:
			notice = main_context.unread_inbox_notice()
			before = main_context.inbox_key(notice)
			with open(inbox, "a", encoding="utf-8") as f:
				f.write(json.dumps({"from": "b", "text": "STOP now", "urgent": True}) + "\n")
			self.assertEqual(main_context.inbox_key(notice), before)
			with mock.patch.object(stop.common, "_holds_master", return_value=True), mock.patch("smk.hooks.main_context.notices", return_value="changed policy"):
				self.assertIn("changed policy", stop._stop_nudge_text({"_protocol": "copilot", "session_id": "B"}))
		finally:
			os.remove(inbox)


class Snapshot(unittest.TestCase):
	"""Two writers of the compaction snapshot."""

	def test_a_newer_snapshot_stays_pending(self):
		C = main_context.T
		C.write_snapshot(home.STATE, {"session_id": "A", "context": 100, "post_ts": 1, "ts": 1}, P.write_atomic)
		real_read, calls = C.read_snapshot, []

		def read(state):
			snap = real_read(state)
			if not calls:
				calls.append(1)
				C.write_snapshot(home.STATE, {"session_id": "B", "ts": 2}, P.write_atomic)
			return snap

		with mock.patch.object(C, "read_snapshot", read):
			main_context.reinject_after_compaction("A", 1)
		snap = real_read(home.STATE)
		self.assertEqual((snap["session_id"], snap["pending"]), ("B", True))

	def test_post_compact_keeps_a_newer_snapshot(self):
		T.write_snapshot(home.STATE, {"session_id": "A"}, P.write_atomic)
		real_read, threads = T.read_snapshot, []

		def read(state):
			snap = real_read(state)
			if not threads:
				threads.append(threading.Thread(target=T.write_snapshot, args=(home.STATE, {"session_id": "B"}, P.write_atomic)))
				threads[0].start()
				threads[0].join(0.5)
			return snap

		with mock.patch.object(T, "read_snapshot", read):
			events._compaction_event("PostCompact", "claude", {"session_id": "A"})
		threads[0].join(50)
		self.assertEqual(real_read(home.STATE)["session_id"], "B")


class Process(unittest.TestCase):
	"""The hook process and the stop chain."""

	def test_hook_child_waits_for_its_own_children(self):
		seen = []
		old = signal.signal(signal.SIGCHLD, signal.SIG_IGN) if hasattr(signal, "SIGCHLD") else None
		if old is None:
			self.skipTest("no SIGCHLD")
		req = {"env": dict(os.environ), "cwd": None, "name": "x", "stdin": ""}
		cwd = os.getcwd()

		def run(*a):
			seen.append(signal.getsignal(signal.SIGCHLD))
			return 0, b"", b""

		try:
			with mock.patch.object(served, "send_msg"), mock.patch.object(served, "recv_msg", return_value=req), \
			     mock.patch.object(served, "run_here", run), mock.patch.object(served.os, "_exit"):
				served._child(None, "kit")
		finally:
			signal.signal(signal.SIGCHLD, old)
			os.chdir(cwd)
		self.assertEqual(seen, [signal.SIG_DFL])

	def test_stop_chains_of_two_sessions(self):
		with mock.patch.object(stop, "_stop_nudge_text", lambda data: "remember " + data["session_id"]):
			self.assertEqual(stop._stop_chain_text({"session_id": "A"}, False), "remember A")
			self.assertEqual(stop._stop_chain_text({"session_id": "B"}, False), "remember B")
			self.assertIsNone(stop._stop_chain_text({"session_id": "A"}, True))
			self.assertIsNone(stop._stop_chain_text({"session_id": "B"}, True))


if __name__ == "__main__":
	unittest.main()

#!/usr/bin/env python3
"""Hook notice delivery: changed-only groups, once-per-session tips, one hook per line, soft steps and short task loop lines."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True


def setUpModule():
	"""Load the scripts from one isolated installation with private project and provider state."""
	global PROJECT, STATE, D, HOOK, MASTER, tier_notice, common
	tmp = tempfile.TemporaryDirectory()
	unittest.addModuleCleanup(tmp.cleanup)
	PROJECT = Path(tmp.name).resolve()
	STATE = PROJECT / "state"
	STATE.mkdir()
	kit = PROJECT / "session-master-kit"
	shutil.copytree(ROOT / kit.name, kit, ignore=shutil.ignore_patterns(".state", "__pycache__", "plugins", "session-master*.json"))
	env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(PROJECT), CLAUDE_PROJECT_DIR=str(PROJECT),
	                 MASTER_LEDGER_FILE=str(PROJECT / "ledger.jsonl"),
	                 SESSION_MASTER_DIR=str(STATE), CLAUDE_MASTER_DIR=str(STATE), CLAUDE_CONFIG_DIR=str(PROJECT / "config"),
	                 MASTER_NO_PLUGINS="1", MASTER_NO_CAFFEINE="1", SMK_QUOTA_CACHE_ONLY="1")
	env.start()
	unittest.addModuleCleanup(env.stop)
	with patch.object(sys, "path", [str(kit)] + sys.path):
		import master as MASTER
		import dashboard as D
		from smk.session import tier_notice
		from smk.hooks import common
	HOOK = D._load("main-context-hook")


class Folder(unittest.TestCase):
	"""Each test gets its own state folder."""

	def setUp(self):
		"""A private state folder for the delivery records."""
		folder = tempfile.TemporaryDirectory(dir=STATE)
		self.addCleanup(folder.cleanup)
		self.state = folder.name


class Delivery(Folder):
	"""tier_notice.deliver, once, first_hook and is_binary."""

	def test_deliver_fresh_changed_gone_and_reset(self):
		"""A fresh group is delivered whole, later calls name only the changed or removed kinds, a reset starts over."""
		d = lambda sig: tier_notice.deliver(self.state, "s1", "g", sig)
		self.assertEqual(d({"a": "1", "b": "2"}), (True, ["a", "b"]))
		self.assertEqual(d({"a": "1", "b": "2"}), (False, []))
		self.assertEqual(d({"a": "1", "b": "3"}), (False, ["b"]))
		self.assertEqual(d({"a": "1"}), (False, ["b"]))
		self.assertEqual(tier_notice.deliver(self.state, "s2", "g", {"a": "1"}), (True, ["a"]))
		self.assertEqual(tier_notice.deliver(self.state, "s1", "other", {"a": "1"}), (True, ["a"]))
		tier_notice.reset(self.state, "s1")
		self.assertEqual(d({"a": "1"}), (True, ["a"]))
		self.assertEqual(tier_notice.deliver(self.state, "", "g", {"a": "1"}), (True, ["a"]))

	def test_new_master_claim_redelivers(self):
		"""A new fence of the claim held by the session counts as a fresh context."""
		lock = Path(self.state) / "master.json"
		lock.write_text(json.dumps({"name": "m", "session_id": "s1", "fence_token": 1}))
		self.assertTrue(tier_notice.deliver(self.state, "s1", "g", {"a": "1"})[0])
		self.assertFalse(tier_notice.deliver(self.state, "s1", "g", {"a": "1"})[0])
		lock.write_text(json.dumps({"name": "m", "session_id": "s1", "fence_token": 2}))
		self.assertTrue(tier_notice.deliver(self.state, "s1", "g", {"a": "1"})[0])

	def test_once_per_session_and_kind_survives_reset(self):
		"""A tip comes once per session and kind, also after a compaction."""
		self.assertTrue(tier_notice.once(self.state, "s1", "large-file"))
		self.assertFalse(tier_notice.once(self.state, "s1", "large-file"))
		self.assertTrue(tier_notice.once(self.state, "s1", "large-output-bash"))
		self.assertTrue(tier_notice.once(self.state, "s2", "large-file"))
		tier_notice.reset(self.state, "s1")
		self.assertFalse(tier_notice.once(self.state, "s1", "large-file"))
		self.assertTrue(tier_notice.once(self.state, None, "large-file"))

	def test_first_hook_skips_the_second_hook_of_one_prompt(self):
		"""Two hooks of the same prompt print a line once; the same hook keeps it on later prompts."""
		self.assertTrue(tier_notice.first_hook(self.state, "s1", "critical", "a"))
		self.assertFalse(tier_notice.first_hook(self.state, "s1", "critical", "b"))
		self.assertTrue(tier_notice.first_hook(self.state, "s1", "critical", "a"))
		self.assertTrue(tier_notice.first_hook(self.state, "s2", "critical", "b"))
		self.assertTrue(tier_notice.first_hook(self.state, "s1", "inbox", "b"))
		later = time.time() + tier_notice.TURN_SECONDS + 1
		with patch.object(tier_notice.time, "time", return_value=later):
			self.assertTrue(tier_notice.first_hook(self.state, "s1", "critical", "b"))
		self.assertTrue(tier_notice.first_hook(self.state, "", "critical", "b"))

	def test_records_are_swept(self):
		"""Tip and per-prompt records age out with the session records."""
		tier_notice.once(self.state, "s1", "large-file")
		tier_notice.first_hook(self.state, "s1", "critical", "a")
		tier_notice.deliver(self.state, "s1", "g", {"a": "1"})
		self.assertEqual(tier_notice.sweep(self.state, time.time() + 1, dry=True), 3)
		self.assertEqual(tier_notice.sweep(self.state, time.time() + 1, dry=False), 3)
		self.assertEqual(json.loads((Path(self.state) / tier_notice.STATE_FILE).read_text()), {})

	def test_is_binary(self):
		"""Binary files by suffix or a NUL byte; text and missing files are not."""
		text, blob = Path(self.state) / "a.txt", Path(self.state) / "blob"
		text.write_text("hello\n")
		blob.write_bytes(b"ab\0cd")
		self.assertTrue(tier_notice.is_binary("art/Picture.PNG"))
		self.assertTrue(tier_notice.is_binary(str(blob)))
		self.assertFalse(tier_notice.is_binary(str(text)))
		self.assertFalse(tier_notice.is_binary(str(Path(self.state) / "missing.py")))


class MainContext(Folder):
	"""main-context-hook helpers: provider block, changed-only lines, the one reminder at the hard limit, the hard line where the host compacts."""

	def setUp(self):
		"""Point the hook state at the private folder."""
		super().setUp()
		p = patch.object(HOOK, "STATE", self.state)
		p.start()
		self.addCleanup(p.stop)

	def test_provider_block_full_once_then_meaningful_changes(self):
		"""Full block first, nothing for a moved percentage, one PROVIDER UPDATE line for a real change."""
		block = "QUOTA LOW WARNING: codex (15% 5h left)\nPROVIDER ROUTING: review"
		self.assertEqual(HOOK.provider_block("s1", block), block)
		self.assertIsNone(HOOK.provider_block("s1", block.replace("15%", "9%")))
		self.assertEqual(HOOK.provider_block("s1", "PROVIDER ROUTING: test"),
		                 "PROVIDER UPDATE: PROVIDER ROUTING: test | QUOTA LOW WARNING cleared")
		self.assertIsNone(HOOK.provider_block("s1", "PROVIDER ROUTING: test"))
		self.assertEqual(HOOK.provider_block("s1", ""), "PROVIDER UPDATE: PROVIDER ROUTING cleared")
		self.assertIsNone(HOOK.provider_block("s1", ""))
		update = HOOK.provider_block("s1", "PROVIDER ROUTING: " + "x" * 500)
		self.assertLessEqual(len(update), len("PROVIDER UPDATE: ") + HOOK.UPDATE_PART)
		tier_notice.reset(self.state, "s1")
		self.assertEqual(HOOK.provider_block("s1", block), block)

	def test_changed_only(self):
		"""An unchanged line is not repeated; a change or a compaction shows it again."""
		self.assertEqual(HOOK.changed_only("s1", "inbox", "inbox: 1 unread"), "inbox: 1 unread")
		self.assertIsNone(HOOK.changed_only("s1", "inbox", "inbox: 1 unread"))
		self.assertEqual(HOOK.changed_only("s1", "inbox", "inbox: 2 unread"), "inbox: 2 unread")
		self.assertIsNone(HOOK.changed_only("s1", "inbox", ""))
		tier_notice.reset(self.state, "s1")
		self.assertEqual(HOOK.changed_only("s1", "inbox", "inbox: 2 unread"), "inbox: 2 unread")

	def test_no_line_below_the_hard_limit(self):
		"""Nothing is said below the hard limit; at the limit the reminder comes on every prompt."""
		with patch.object(HOOK, "limits_for", return_value=(150000, "TIME FOR NEW SESSION!")):
			for ctx in (100000, 120000, 149999):
				self.assertNotIn("CONTEXT", HOOK.message(ctx) or "")
			for _ in range(2):
				self.assertIn("CONTEXT 150k >= 150k", HOOK.message(150000))

	def test_hard_line_where_the_host_compacts(self):
		"""A held compaction window replaces the new-session ask with a keep-the-handover-current line."""
		with patch.object(HOOK, "compact_mode", return_value=None), patch.object(HOOK, "native_window", return_value=184000):
			line = HOOK.hard_message(151000, 150000, "TIME FOR NEW SESSION!", "claude")
		self.assertIn("compacts this session at about 150k", line)	# the window minus the provider's margin
		self.assertNotIn("NEW SESSION", line)
		with patch.object(HOOK, "compact_mode", return_value=None), patch.object(HOOK, "native_window", return_value=None):
			self.assertIn("TIME FOR NEW SESSION!", HOOK.hard_message(151000, 150000, "TIME FOR NEW SESSION!", "claude"))

	def transcript(self, *pre_tokens, trigger="auto"):
		"""A Claude transcript with one compaction boundary per PRE_TOKENS and a last request of 160k; return its path."""
		fd, path = tempfile.mkstemp(suffix=".jsonl", dir=self.state)	# a new file each time: the boundary reader caches per path
		os.close(fd)
		lines = [{"type": "system", "subtype": "compact_boundary", "timestamp": "2026-01-01T10:0%d:00Z" % i,
		          "compactMetadata": {"trigger": trigger, "preTokens": n, "postTokens": 20000}} for i, n in enumerate(pre_tokens)]
		lines.append({"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-5", "usage": {"input_tokens": 100,
		              "cache_read_input_tokens": 159900, "cache_creation_input_tokens": 0, "output_tokens": 50}}})
		Path(path).write_text("".join(json.dumps(x) + "\n" for x in lines))
		return path

	def test_measured_compactions_against_the_setting(self):
		"""The hard line warns when this session's automatic compactions came far from the held window's point."""
		hard = lambda path: HOOK.hard_message(160000, 150000, "TIME FOR NEW SESSION!", "claude", path=path)
		with patch.object(HOOK, "compact_mode", return_value=None), patch.object(HOOK, "native_window", return_value=184000):
			line = hard(self.transcript(266400, 268300))
			self.assertIn("about 150k", line)
			self.assertIn("last automatic compaction came at 268k", line)
			self.assertIn("reads the window when a session starts", line)
			for quiet in (self.transcript(151200), self.transcript(), self.transcript(90000, trigger="manual")):
				self.assertNotIn("automatic compaction", hard(quiet))	# near the point, none, or only manual ones


class PromptLines(Folder):
	"""common.changed_lines and common.first_hook."""

	def setUp(self):
		"""Point the hook state at the private folder."""
		super().setUp()
		p = patch.object(common.home, "STATE", self.state)
		p.start()
		self.addCleanup(p.stop)

	def test_changed_lines(self):
		"""Unchanged lines and moved percentages are not repeated; new lines and a compaction show again."""
		data = {"session_id": "s1", "hook_event_name": "UserPromptSubmit"}
		self.assertEqual(common.changed_lines(data, ["a\nb (40% left)"]), ["a", "b (40% left)"])
		self.assertEqual(common.changed_lines(data, ["a\nb (35% left)"]), [])
		self.assertEqual(common.changed_lines(data, ["a", "c"]), ["c"])
		self.assertEqual(common.changed_lines(dict(data, agent_id="sub"), ["a"]), ["a"])
		tier_notice.reset(self.state, "s1")
		self.assertEqual(common.changed_lines(data, ["a"]), ["a"])

	def test_first_hook_shared_with_main_context_hook(self):
		"""The CRITICAL line printed by one prompt hook is skipped by the other for the same prompt."""
		data = {"session_id": "s1"}
		with patch.object(HOOK, "STATE", self.state):
			self.assertTrue(HOOK._first_hook("s1", "critical"))
			self.assertFalse(common.first_hook(data, "critical", "prompt-hook"))
			self.assertTrue(HOOK._first_hook("s1", "critical"))
		with patch.object(tier_notice, "first_hook", side_effect=OSError):
			self.assertTrue(common.first_hook(data, "critical", "prompt-hook"))


class LargeOutputTips(Folder):
	"""LARGE OUTPUT: one short line per session and tool, never for a binary file."""

	def setUp(self):
		"""Run the real PostToolUse hook with private state."""
		super().setUp()
		config = {"large_output_guard": True}
		settings = patch.multiple(MASTER, CONFIG=config, REPO=self.state, STATE=self.state, TOOLING={}, _loaded_plugins=lambda: [])
		settings.start()
		self.addCleanup(settings.stop)

	def post(self, tool, output, sid="s1", **fields):
		"""The context injected for one synthetic tool completion."""
		event = dict(hook_event_name="PostToolUse", session_id=sid, cwd=self.state, tool_name=tool, tool_response=output, **fields)
		out = io.StringIO()
		with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(out):
			self.assertEqual(MASTER.post_hook(), 0)
		return json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {}).get("additionalContext", "")

	def test_once_per_tool_and_session(self):
		"""The Bash and Read tips come once each per session, as one line."""
		first = self.post("Bash", "x" * 40000)
		self.assertTrue(first.startswith("LARGE OUTPUT (39 KB, Bash): "), first)
		self.assertEqual(len(first.splitlines()), 1)
		self.assertNotIn("LARGE OUTPUT", self.post("Bash", "x" * 40000))
		self.assertIn("LARGE OUTPUT", self.post("Read", "x" * 40000, tool_input={"file_path": "notes.txt"}))
		self.assertNotIn("LARGE OUTPUT", self.post("Read", "x" * 40000, tool_input={"file_path": "notes.txt"}))
		self.assertIn("LARGE OUTPUT", self.post("Bash", "x" * 40000, sid="s2"))
		self.assertNotIn("LARGE OUTPUT", self.post("Bash", "x" * 100))

	def test_no_tip_for_a_binary_read(self):
		"""A picture read gives no tip and does not use up the Read tip."""
		self.assertNotIn("LARGE OUTPUT", self.post("Read", "x" * 40000, tool_input={"file_path": "art/hero.png"}))
		self.assertIn("LARGE OUTPUT", self.post("Read", "x" * 40000, tool_input={"file_path": "notes.txt"}))


class TaskLoopLines(unittest.TestCase):
	"""The task loop's start line is one short sentence."""

	def test_start_line_singular_and_plural(self):
		"""`1 agent` and `2 agents`; no old prefix."""
		plugin = tkit.load_path("hook_notice_task_progress", ROOT / "examples/plugins/task_progress.py", register=True)
		self.assertEqual(plugin.START_PREFIX, "Start ")
		self.assertEqual(plugin.WAITING_PREFIX, "Waiting: ")
		self.assertFalse(plugin._loop_blocking(plugin.WAITING_PREFIX + "T2 — task_loop.max_parallel 1"))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

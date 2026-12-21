#!/usr/bin/env python3
"""Compact writing briefs, custom brief paths and local launch preflight."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


class BriefLaunch(unittest.TestCase):
	"""Exercise the CLI and the real launch hook in an isolated project."""

	def setUp(self):
		"""Give each test its own kit, task ledger and registry."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, KIT, skip=(".state", "briefs", "__pycache__", "session-master*.json", ))
		self.state = self.root / "state"
		self.state.mkdir()
		self.env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state),
		                SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_RAG_DIR=str(self.root / "rag"),
		                MASTER_TASKS_FILE=str(self.root / "tasks.md"), MASTER_LEDGER_FILE=str(self.state / "ledger.jsonl"),
		                MASTER_QUESTIONS_FILE=str(self.root / "questions.md"), SESSION_MASTER_KIT_LEDGER_OK="1",
		                MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")

	def run_script(self, script, *args, payload=None):
		"""Run one CLI or hook process with UTF-8 input and output."""
		return subprocess.run([sys.executable, "-I", str(self.kit / script), *map(str, args)], env=self.env, cwd=self.root,
		                      input=json.dumps(payload) if payload else None, capture_output=True, encoding="utf-8", timeout=15)

	def master(self, *args, expected=0):
		"""Run master.py and give failures the full subcommand output."""
		result = self.run_script("master.py", *args)
		self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
		return result

	def test_story_task_writes_a_short_ready_brief(self):
		"""A categorized writing task supplies the text, with a prose-only check and no template markers."""
		self.master("t-add", "--title", "Revise the dialogue", "--category", "story", "Trim the ending.\nKeep the original voice.")
		self.master("t-amend", "1", "Preserve the final line.")
		target = self.root / "my briefs" / "ready.md"
		result = self.master("brief", "T1", "--provider", "claude", "--write", target)
		brief = target.read_text(encoding="utf-8")
		self.assertIn("placeholders left: 0", result.stdout)
		self.assertLess(len(brief.splitlines()), 20)
		for expected in ("rules --kind story", "Trim the ending.", "Keep the original voice.", "Preserve the final line.", "changed text in context"):
			self.assertIn(expected, brief)
		for unwanted in ("INSTALL:", "PRODUCT ACCURACY RULE", "zoom", "demo", "board", "<"):
			self.assertNotIn(unwanted, brief)
		self.assertIn("ready.md: OK", self.master("brief-check", "t1").stdout)

	def test_custom_preview_launch_registers_exact_settings(self):
		"""A ready custom preview registers once and prints the same model and effort the launch hook accepts."""
		self.state.joinpath("general-settings.json").write_text(
			json.dumps({"model_tiers": {"claude": {"mid": "opus, high"}}, "agent_launch_modes": {"claude": "auto"}}), encoding="utf-8")
		target = self.root / "draft.md"
		brief = self.master("brief", "opening", "--no-register", "--kind", "text", "--provider", "claude", "--write", target)
		self.assertNotIn("prefer Agent", brief.stderr)
		self.assertIn("OK", self.master("brief-check", "opening", "--file", target).stdout)
		result = json.loads(self.master("brief-launch", "opening", "--file", target).stdout)
		self.assertNotIn("launch_preference", result)
		inp = result["tool_input"]
		self.assertEqual((result["provider"], result["tier"], inp["model"], inp["effort"]), ("claude", "mid", "opus", "high"))
		self.assertEqual(inp["prompt"], target.read_text(encoding="utf-8"))
		event = dict(tool_name="Agent", hook_event_name="PreToolUse", tool_input=inp)
		hook = self.run_script("agent-brief-hook.py", payload=event)
		self.assertEqual(hook.returncode, 0, hook.stderr)
		event.update(hook_event_name="PostToolUse", tool_response={"agent_id": "worker-1"})
		merged = self.run_script("master.py", "agent-hook", payload=event)
		self.assertEqual(merged.returncode, 0, merged.stderr)
		entries = json.loads(self.state.joinpath("procs.json").read_text(encoding="utf-8"))
		self.assertEqual([(e["agent"], e["brief_model"], e["brief_effort"]) for e in entries], [("opening", "opus", "high")])
		self.assertEqual(entries[0]["agent_id"], "worker-1")
		self.assertIn("draft.md: OK", self.master("brief-check", "opening").stdout)

	def test_claude_can_request_fresh_native_launch(self):
		"""An explicit Claude setting requests a fresh Agent in both CLI commands."""
		self.state.joinpath("general-settings.json").write_text(
			json.dumps({"agent_launch_modes": {"claude": "native_fresh"}}), encoding="utf-8")
		target = self.root / "draft.md"
		brief = self.master("brief", "opening", "--no-register", "--kind", "text", "--provider", "claude", "--write", target)
		self.assertIn("prefer Agent with fresh context", brief.stderr)
		result = json.loads(self.master("brief-launch", "opening", "--file", target).stdout)
		self.assertEqual(result["launch_preference"], {"mode": "native", "context": "fresh", "tool": "Agent", "options": {}})

	def test_codex_prefers_fresh_native_launch(self):
		"""A Codex master gets launch advice without changing settings, the checked prompt or registry."""
		self.env["SESSION_MASTER_PROVIDER"] = "gpt"
		target = self.root / "draft.md"
		brief = self.master("brief", "opening", "--no-register", "--kind", "text", "--provider", "gpt", "--write", target)
		self.assertIn('spawn_agent(fork_turns="none")', brief.stderr)
		result = json.loads(self.master("brief-launch", "opening", "--provider", "gpt", "--file", target).stdout)
		self.assertEqual(result["launch_preference"], {"mode": "native", "context": "fresh", "tool": "spawn_agent",
		                                              "options": {"fork_turns": "none"}})
		self.assertEqual(result["tool_input"]["prompt"], target.read_text(encoding="utf-8"))
		self.assertNotIn("fork_turns", json.dumps(result["tool_input"]))
		self.assertNotIn("launch_preference", self.state.joinpath("procs.json").read_text(encoding="utf-8"))
		self.assertFalse(self.state.joinpath("general-settings.json").exists())

	def test_project_launch_overrides(self):
		"""Recheck saved settings at dispatch, including an explicit Auto overriding the project default."""
		self.env["SESSION_MASTER_PROVIDER"] = "gpt"
		config = {"general_settings": {"agent_launch_modes": {"gpt": "native_inherited"}}}
		self.kit.joinpath("session-master-config.json").write_text(json.dumps(config), encoding="utf-8")
		target = self.root / "draft.md"
		brief = self.master("brief", "opening", "--no-register", "--kind", "text", "--provider", "gpt", "--write", target)
		self.assertIn('spawn_agent(fork_turns="all")', brief.stderr)
		args = ("brief-launch", "opening", "--provider", "gpt", "--file", target)
		result = json.loads(self.master(*args).stdout)
		self.assertEqual(result["launch_preference"], {"mode": "native", "context": "inherited", "tool": "spawn_agent",
		                                              "options": {"fork_turns": "all"}})
		for mode in ("process", "auto"):
			self.state.joinpath("general-settings.json").write_text(json.dumps({"agent_launch_modes": {"gpt": mode}}), encoding="utf-8")
			updated = json.loads(self.master(*args).stdout)
			self.assertEqual(updated["tool_input"], result["tool_input"])
			if mode == "process":
				self.assertEqual(updated["launch_preference"]["mode"], "process")
			else:
				self.assertNotIn("launch_preference", updated)

	def test_unavailable_native_launch_prefers_process(self):
		"""The host must support both the target and the requested context."""
		self.state.joinpath("general-settings.json").write_text(
			json.dumps({"agent_launch_modes": {"claude": "native_inherited", "gemini": "native_fresh"}}), encoding="utf-8")
		for host, provider in (("claude", "gpt"), ("claude", "claude"), ("gemini", "gemini")):
			self.env["SESSION_MASTER_PROVIDER"] = host
			brief = self.master("brief", "opening", "--no-register", "--kind", "text", "--provider", provider,
			                    "--write", self.root / (provider + ".md"))
			self.assertIn("agent-run JOB FILE --provider " + provider, brief.stderr)
			self.assertNotIn("spawn_agent", brief.stderr)

	def test_launch_rejects_unready_briefs_before_registration(self):
		"""Template fields and a launch-hook denial leave the registry untouched."""
		target = self.root / "unfinished.md"
		target.write_text("Read docs/hard-rules.md first.\n<exact quote>\n", encoding="utf-8")
		result = self.master("brief-launch", "draft", "--file", target, expected=1)
		self.assertIn("<exact quote>", result.stdout)
		target.write_text("Status file: docs/agent-status/draft.md\nMODEL: mid\n", encoding="utf-8")
		result = self.master("brief-launch", "draft", "--file", target, expected=1)
		self.assertIn("Blocked:", result.stderr)
		self.assertFalse(self.state.joinpath("procs.json").exists())


if __name__ == "__main__":
	unittest.main()

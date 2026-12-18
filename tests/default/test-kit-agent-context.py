#!/usr/bin/env python3
"""Per-agent context limits in briefs, the launch hook and the dashboard."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.dont_write_bytecode = True
sys.path.insert(0, str(KIT))
import dashboard as D


class AgentContext(unittest.TestCase):
	"""Exercise the CLI and real transcript hook with independent project state."""

	def setUp(self):
		"""Create a kit and state directory in a private temporary project."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.root = Path(folder.name)
		self.kit = self.root / "session-master-kit"
		tkit.copy_kit(self.kit, KIT, skip=(".state", "briefs", "__pycache__", "session-master*.json", ))
		self.state = self.root / "state"
		self.state.mkdir()
		self.env = dict(os.environ, SESSION_MASTER_DIR=str(self.state), SESSION_MASTER_PROJECT_DIR=str(self.root),
		                SESSION_MASTER_PROVIDER="claude", MASTER_TASKS_FILE=str(self.root / "tasks.md"),
		                MASTER_LEDGER_FILE=str(self.state / "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1",
		                MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
		for key in ("CONTEXT_CAP_OFF", "CONTEXT_CAP_TOKENS"):
			self.env.pop(key, None)

	def config(self, **cap):
		"""Write isolated context configuration."""
		self.kit.joinpath("session-master-config.json").write_text(json.dumps({"context_cap": cap}), encoding="utf-8")

	def script(self, name, *args, expected=0, payload=None):
		"""Run an isolated kit CLI or hook and check the exit status."""
		result = subprocess.run([sys.executable, "-I", str(self.kit / name), *map(str, args)],
		                        env=self.env, cwd=self.root, input=json.dumps(payload) if payload else None,
		                        capture_output=True, encoding="utf-8", timeout=15)
		self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
		return result.stdout

	def test_estimation_and_manual_handoff(self):
		"""Keep the default without data or opt-in, then use planned size and carry a bounded override forward."""
		self.script("master.py", "t-add", "--title", "Review text", "--category", "story", "Review the opening.")
		targets = [self.root / (label + ".md") for label in ("off", "empty", "estimated", "manual", "successor")]
		self.config(estimate_per_agent=True, max_agent_tokens=320000)
		self.script("master.py", "brief", "t1", "--no-register", "--write", targets[1])
		self.assertIn("CONTEXT: 200,000 tokens (configured default)", targets[1].read_text(encoding="utf-8"))
		self.state.joinpath("token-ledger.jsonl").write_text(json.dumps({"agent": "peer", "kind": "story", "tasks": [2], "tokens": 120000}) + "\n", encoding="utf-8")
		db = self.state / "plugins" / "task_progress" / "task_progress.db"
		db.parent.mkdir(parents=True)
		with closing(sqlite3.connect(db)) as conn, conn:
			conn.execute("CREATE TABLE task_progress (task_id INTEGER, est_seconds INTEGER)")
			conn.executemany("INSERT INTO task_progress VALUES (?, ?)", [(1, 7200), (2, 3600)])
		self.config(max_agent_tokens=320000)
		self.script("master.py", "brief", "t1", "--no-register", "--write", targets[0])
		self.assertIn("CONTEXT: 200,000 tokens (configured default)", targets[0].read_text(encoding="utf-8"))
		self.config(estimate_per_agent=True, max_agent_tokens=320000)
		self.script("master.py", "brief", "t1", "--no-register", "--write", targets[2])
		self.assertIn("CONTEXT: 300,000 tokens (estimate: 1 finished story runs, adjusted for planned duration)", targets[2].read_text(encoding="utf-8"))
		self.script("master.py", "brief", "t1", "--write", targets[3], "--context-limit", "380000")
		entry = json.loads(self.state.joinpath("procs.json").read_text(encoding="utf-8"))[0]
		status = self.root / entry["status"]
		status.parent.mkdir(parents=True)
		status.write_text("STATUS: HANDOFF\n", encoding="utf-8")
		self.script("master.py", "brief", "t1", "--continue", "--no-register", "--write", targets[4])
		for target in targets[3:]:
			text = target.read_text(encoding="utf-8")
			self.assertIn("CONTEXT: 320,000 tokens (manual override, bounded from 380,000 tokens)", text)
			self.assertIn("At your context limit", text)
		self.assertEqual(entry["context_limit"]["tokens"], 320000)

	def transcript(self, name, tokens, prompt=""):
		"""Build one Claude sub-agent transcript with an initial brief and token usage."""
		path = self.root / "sess" / "subagents" / ("agent-" + name + ".jsonl")
		path.parent.mkdir(parents=True, exist_ok=True)
		rows = [{"type": "user", "isSidechain": True, "message": {"role": "user", "content": prompt}},
		        {"type": "assistant", "isSidechain": True, "message": {"model": "claude-sonnet-5-5", "usage": {"input_tokens": tokens}}}]
		path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
		return path

	def fire(self, path):
		"""Send a PostToolUse event and return the hook output."""
		return self.script("context-cap-hook.py", payload={"transcript_path": str(path), "session_id": "sess", "hook_event_name": "PostToolUse"})

	def test_hook_dashboard_and_windows_use_the_assigned_limit(self):
		"""Suppress the default warning for a larger agent and use its own cap before and after registration."""
		cfg = {"context_cap": {"max_agent_tokens": 310000}, "context_tuning": {"compact_buffer": 0}}
		self.kit.joinpath("session-master-config.json").write_text(json.dumps(cfg), encoding="utf-8")
		entry = {"agent": "job", "kind": "agent", "provider": "claude", "agent_id": "registered",
		         "brief_model": "sonnet", "context_limit": {"tokens": 300000, "reason": "manual override"}}
		self.state.joinpath("procs.json").write_text(json.dumps([entry]), encoding="utf-8")
		self.assertEqual(self.fire(self.transcript("registered", 250000)), "")
		self.assertIn("cap 300k", self.fire(self.transcript("registered", 300000)))
		self.assertIn("cap 200k", self.fire(self.transcript("ordinary", 250000)))
		initial = "CONTEXT: 300,000 tokens (manual override)."
		path = self.transcript("unbound", 250000, initial)
		self.assertIn("cap 300k -> would not fire", self.script("context-cap-hook.py", "--check", path, expected=1))
		self.assertIn("cap 300k", self.fire(self.transcript("unbound", 300000, initial)))
		live = {"_lock": {"provider": "claude"}, "_agents": {"job": entry}, "_inbox": ([], 0)}
		with mock.patch.object(D.M, "CONFIG", cfg), mock.patch.object(D.M, "STATE", str(self.state)):
			context = D._context_part(live, [], [], quick=True)[0]
		self.assertEqual(context["subagents"][0]["cap"], 300000)
		doc = {"models": {"claude-sonnet-5-5": {"provider": "claude", "ceiling": 200000}}}
		window = D.CT.claude_windows(doc, cfg, {}, D.P, str(self.state))["claude-sonnet-5-5"]
		self.assertGreater(window, 300000)


if __name__ == "__main__":
	unittest.main()

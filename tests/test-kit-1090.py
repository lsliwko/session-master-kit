#!/usr/bin/env python3
"""T85 tests: sub-agents named after task numbers (brief --task rename, Agent hook hint). Usage: python3 test-kit-1090.py [KIT_PROJECT_ROOT]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings

warnings.simplefilter("ignore")
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")


class T(unittest.TestCase):
	def setUp(self):
		self.T = tempfile.mkdtemp(prefix="kit1090-")
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		os.makedirs(os.path.join(self.P, "docs", "agent-status"))
		open(os.path.join(self.P, "docs", "hard-rules.md"), "w").write("rules\n")
		shutil.copytree(KIT, os.path.join(self.P, "session-master-kit"), ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master.json"))
		self.state = os.path.join(self.T, "state")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.state,
		                CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_PROVIDER"):
			self.env.pop(k, None)
		self.M = os.path.join(self.P, "session-master-kit", "master.py")

	def run_k(self, *args):
		r = subprocess.run([sys.executable, "-I", self.M, *args], capture_output=True, text=True, cwd=self.P, env=self.env, timeout=60)
		return r.returncode, r.stdout + r.stderr

	def brief_files(self):
		d = os.path.join(self.P, "session-master-kit", "briefs")
		return sorted(os.listdir(d)) if os.path.isdir(d) else []

	def test_brief_hint_no_rename(self):
		for n in (60, 63):
			self.run_k("t-add", "--title", "task %d" % n)
		self.run_k("t-add", "--title", "x")
		rc, out = self.run_k("brief", "Loop", "--task", "1,2")
		self.assertIn("name jobs after their tasks, e.g. t1-t2-Loop", out)
		self.assertIn("Loop.md", self.brief_files())

	def test_already_named_unchanged(self):
		self.run_k("t-add", "--title", "a")
		rc, out = self.run_k("brief", "t1-keep", "--task", "1")
		self.assertIn("t1-keep.md", self.brief_files())
		self.assertNotIn("t1-t1", "".join(self.brief_files()))

	def test_no_task_unchanged_with_hint(self):
		rc, out = self.run_k("brief", "plainjob")
		self.assertIn("plainjob.md", self.brief_files())
		self.assertIn("hint", out)

	def hook(self, desc):
		self.run_k("t-add", "--title", "a")
		self.run_k("brief", "t1-job", "--task", "1")
		prompt = "Read docs/hard-rules.md first. Status file: docs/agent-status/t1-job.md"
		inp = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"description": desc, "prompt": prompt, "model": "sonnet"}}
		r = subprocess.run([sys.executable, "-I", os.path.join(self.P, "session-master-kit", "agent-brief-hook.py")], input=json.dumps(inp),
		                   capture_output=True, text=True, cwd=self.P, env=self.env, timeout=60)
		return r

	def test_hook_hint_when_missing(self):
		r = self.hook("some summary")
		self.assertEqual(r.returncode, 0)
		self.assertIn("T1", r.stdout)
		self.assertIn("additionalContext", r.stdout)

	def test_hook_silent_when_present(self):
		r = self.hook("T1 some summary")
		self.assertEqual(r.returncode, 0)
		self.assertNotIn("Name the sub-agent", r.stdout)


if __name__ == "__main__":
	unittest.main()

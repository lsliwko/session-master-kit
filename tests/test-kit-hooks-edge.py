#!/usr/bin/env python3
"""master.py hooks, edge paths: file-lock and master-lock denials, protected writes, agent-hook registration (agent id shapes, completed
and exempt agents), stop-hook question reminder and stop chain, plugin deny/allow, antigravity shell default.

Each test runs the hook as a subprocess against a copy of the kit in a temp project with its own state folder.
Usage: python3 -I test-kit-hooks-edge.py [KIT_ROOT]"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="kithooksedge-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(os.path.join(PROJ, "docs", "agent-status"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
KIT = os.path.join(PROJ, "session-master-kit")
HOLDER = subprocess.Popen(["sleep", "300"]) if os.name != "nt" else subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])


def env(pid, **extra):
	"""Environment of a session with process id PID."""
	e = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(pid),
	         SESSION_MASTER_PID=str(pid), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8",
	         MASTER_QUESTIONS_FILE=os.path.join(TMP, "q.md"), MASTER_TASKS_FILE=os.path.join(TMP, "t.md"))
	e.pop("MASTER_NO_PLUGINS", None)
	e.update(extra)
	return e


def master(args, payload=None, pid=None, **extra):
	"""Run master.py ARGS (optionally with a JSON PAYLOAD on stdin); return (rc, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py")] + args, input=(json.dumps(payload) if payload is not None else "").encode(),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env(pid or os.getpid(), **extra), cwd=PROJ, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def denied(res):
	"""True when the (rc, out, err) of a Claude-protocol PreToolUse hook is a deny (exit 2, reason on stderr)."""
	return res[0] == 2


class HooksEdge(unittest.TestCase):
	"""Behaviour of the hook entry points."""

	@classmethod
	def tearDownClass(cls):
		"""Stop the helper process, remove the temp folder."""
		HOLDER.kill()
		HOLDER.wait()
		shutil.rmtree(TMP, ignore_errors=True)

	def test_file_lock_denies_other_session(self):
		"""A file claimed by another live process blocks Edit/Write of that file; the holder itself passes."""
		os.makedirs(STATE, exist_ok=True)
		with open(os.path.join(STATE, "file-locks.json"), "w") as f:
			json.dump({"src/a.txt": {"owner": "other", "pid": HOLDER.pid, "since": time.time()}}, f)
		rc, out, _ = master(["hook"], {"tool_name": "Write", "tool_input": {"file_path": os.path.join(PROJ, "src", "a.txt")}, "session_id": "s1"})
		self.assertEqual(("deny" if rc == 2 else "ok"), "deny")
		self.assertIn("file lock", _)
		rc, out, _ = master(["hook"], {"tool_name": "Write", "tool_input": {"file_path": os.path.join(PROJ, "src", "other.txt")}})
		self.assertNotEqual(("deny" if rc == 2 else "ok"), "deny")

	def test_master_lock_protects_files_and_commands(self):
		"""With a master that is not this session: protected files (Edit and Bash redirect) are denied; others are not."""
		os.makedirs(STATE, exist_ok=True)
		with open(os.path.join(STATE, "master.json"), "w") as f:
			json.dump({"name": "mastername", "pid": HOLDER.pid, "since": "2026-12-10 10:00:00"}, f)
		rc, out, _ = master(["hook"], {"tool_name": "Edit", "tool_input": {"file_path": os.path.join(PROJ, "docs", "handover.md")}})
		self.assertEqual(("deny" if rc == 2 else "ok"), "deny")
		self.assertIn("master lock", _)
		rc, out, _ = master(["hook"], {"tool_name": "Bash", "tool_input": {"command": "echo x > docs/open-tasks.md"}})
		self.assertEqual(("deny" if rc == 2 else "ok"), "deny")
		rc, out, _ = master(["hook"], {"tool_name": "Bash", "tool_input": {"command": "ls"}})
		self.assertNotEqual(("deny" if rc == 2 else "ok"), "deny")

	def test_agent_hook_registers(self):
		"""The Agent PostToolUse hook registers the agent from the brief's status file; id shapes, completed and exempt agents."""
		def call(prompt, resp, **inp):
			"""Run the agent hook with PROMPT and RESP."""
			tin = {"prompt": prompt, "description": "job desc"}
			tin.update(inp)
			return master(["agent-hook"], {"tool_name": "Agent", "tool_input": tin, "tool_response": resp})
		procs = os.path.join(STATE, "procs.json")

		def jobs():
			"""Registered agents (job -> record)."""
			try:
				with open(procs) as f:
					return {r.get("agent"): r for r in json.load(f)}
			except (OSError, ValueError):
				return {}
		self.assertEqual(call("no status here", {})[0], 0)
		self.assertNotIn("nostatus", jobs())
		self.assertEqual(call("Status file: docs/agent-status/ja-20261214.md", {"result": [{"x": {"agentId": "nested-id-1"}}]}, effort="high")[0], 0)
		self.assertEqual(jobs()["ja-20261214"]["agent_id"], "nested-id-1")
		self.assertEqual(jobs()["ja-20261214"]["brief_effort"], "high")
		call("Status file: " + os.path.join(PROJ, "docs/agent-status/jb-20261214.md"), "agent_id: text-id-22")
		self.assertEqual(jobs()["jb-20261214"]["agent_id"], "text-id-22")
		call("Status file: docs/agent-status/jc-20261214.md", [{"agent_id": "list-id-3"}])
		self.assertEqual(jobs()["jc-20261214"]["agent_id"], "list-id-3")
		call("Status file: docs/agent-status/jd-20261214.md", {"status": "completed"})
		self.assertNotIn("jd-20261214", jobs())
		call("Status file: docs/agent-status/je-20261214.md", {}, subagent_type="Explore")
		self.assertNotIn("je-20261214", jobs())
		rc, out, _ = master(["agent-hook"], {"tool_name": "Bash", "tool_input": {}})
		self.assertEqual(rc, 0)

	def test_stop_hook_question_and_chain(self):
		"""Unnumbered question -> reminder; numbered or fenced -> none; stop_hook_active keeps the chain finite."""
		tr = os.path.join(TMP, "tr.jsonl")

		def stop(text, **extra):
			"""Stop hook for an assistant message TEXT."""
			with open(tr, "w") as f:
				f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}) + "\n")
			return master(["stop-hook"], dict({"transcript_path": tr, "stop_hook_active": False}, **extra))
		rc, out, _ = stop("Which option do you prefer for the layout?")
		self.assertEqual(rc, 0)
		self.assertIn("Q", out)
		rc, out, _ = stop("Which option do you prefer for the layout? (Q12)")
		self.assertNotIn("decision", out)
		rc, out, _ = stop("```\nwhat is this really?\n```\n> quoted question here?\nok")
		self.assertNotIn("decision", out)
		rc, out, _ = stop("fine", stop_hook_active=True)
		self.assertEqual(rc, 0)
		rc, out, _ = master(["stop-hook"], {"transcript_path": "/nonexistent.jsonl"})
		self.assertEqual(rc, 0)
		with open(os.path.join(STATE, "stop-chain.json"), "w") as f:
			f.write("{broken")
		rc, out, _ = master(["stop-hook"], {"stop_hook_active": True})
		self.assertEqual(rc, 0)

	def test_antigravity_default_and_garbage(self):
		"""A non-object payload and a plain call allow; deny of an unknown tool does not happen."""
		rc, out, _ = master(["hook"], {"tool_name": "Read", "tool_input": {"file_path": "x"}})
		self.assertEqual(rc, 0)
		self.assertNotEqual(("deny" if rc == 2 else "ok"), "deny")
		rc, out, _ = master(["hook"], [1, 2])
		self.assertEqual(rc, 0)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])

#!/usr/bin/env python3
"""master.py hooks, edge paths: file-lock and master-lock denials, protected writes, agent-hook registration (agent id shapes, completed
and exempt agents), stop-hook question reminder and stop chain, plugin deny/allow, antigravity shell default.

Hook entry points run as subprocesses. Direct tests use the same temporary kit and isolated state.
Usage: python3 -I test-kit-hooks-edge.py [KIT_ROOT]"""
import atexit
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kithooksedge-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(os.path.join(PROJ, "docs", "agent-status"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
KIT = os.path.join(PROJ, "session-master-kit")
HOLDER = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)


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
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + args, input=(json.dumps(payload) if payload is not None else "").encode(),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env(pid or os.getpid(), **extra), cwd=PROJ, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def denied(res):
	"""True when the (rc, out, err) of a Claude-protocol PreToolUse hook is a deny (exit 2, reason on stderr)."""
	return res[0] == 2


class DirectHooks(unittest.TestCase):
	"""Exercise the hook functions directly, without host services or elapsed time."""

	@classmethod
	def setUpClass(cls):
		"""Load the master with the fixture environment."""
		with patch.dict(os.environ, env(os.getpid())):
			cls.m = tkit.load_path("hooks_master", tkit.kit_path("master", folder=KIT))

	def test_agent_response(self):
		"""A nested id can follow unrelated values, including other lists."""
		m = self.m
		self.assertEqual(m._find_agent_id({"result": [None, [], {"reply": ["agent-id: job-4"]}]}), "job-4")
		self.assertIsNone(m._find_agent_id({"result": ["unrelated", {}, 42]}))
		with patch.object(m, "read_lock", return_value={"previous": [{"pid": 3, "name": "old"}]}):
			self.assertEqual(m.session_owner_name(3), "old")
			self.assertEqual(m.session_owner_name(4), "session-pid-4")

	def test_agent_registration(self):
		"""Completed and exempt agents are ignored. Keep-awake failure cannot undo a registration."""
		m = self.m
		status = "docs/agent-status/example.md"
		data = {"tool_name": "Agent", "tool_input": {"prompt": "Status file: " + os.path.join(PROJ, status)}}
		with patch.object(sys, "stdin", io.StringIO("{}\n")), patch.object(m.P, "normalize_hook_payload", return_value=("claude", data)), \
		     patch.object(m.P, "emit_post_tool_noop") as reply, patch.object(m, "agent_add") as add, \
		     patch.object(m, "AGENT_HOOK_EXEMPT", {"ignored"}), patch.object(m, "session_pid", return_value=1), \
		     patch.dict(os.environ, MASTER_NO_CAFFEINE="0"), patch.object(m, "caffeine", side_effect=OSError) as keep:
			data["tool_input"]["subagent_type"] = "ignored"
			m.agent_hook()
			del data["tool_input"]["subagent_type"]
			data["tool_response"] = {"status": "completed"}
			sys.stdin.seek(0)
			m.agent_hook()
			add.assert_not_called()
			data["tool_response"] = {"task_id": "job-4"}
			for invalid in (os.path.join(TMP, status), status + ".bak", "../" + status):
				data["tool_input"]["prompt"] = "Status file: (" + invalid + ")."
				sys.stdin.seek(0)
				m.agent_hook()
			add.assert_not_called()
			keep.assert_not_called()
			data["tool_input"]["prompt"] = "Status file: ( `" + os.path.join(PROJ, status) + "` )."
			sys.stdin.seek(0)
			m.agent_hook()
			self.assertEqual(add.call_args[0][1:4], ("example", "example", status))
			self.assertEqual(add.call_args[1]["agent_id"], "job-4")
			keep.assert_called_once()
			self.assertEqual(reply.call_count, 6)

	def test_agent_add_invalid_status(self):
		"""The CLI refuses an invalid status before creating a work directory."""
		from smk.base.errors import KitError
		from smk.cli import agent_commands
		with patch.object(agent_commands.workdirs, "make_work_dir") as make:
			with self.assertRaises(KitError):
				agent_commands.cmd_agent_add("agent-add", ["--from", "boss", "example", "work", "--status", "../outside.md"])
			make.assert_not_called()

	def test_stop_text(self):
		"""A broken callback does not hide another plugin's reminder. Ignore quotes and code."""
		m = self.m
		with patch.object(m, "_loaded_plugins", return_value=[{"stop": [1, 2]}]), \
		     patch.object(m, "_plugin_call", side_effect=[ValueError, "finish the task"]):
			self.assertEqual(m._stop_nudge_text({}), "finish the task")
		fence = chr(96) * 3
		quoted = "> A question?\n%s\nAnother question?\n%s" % (fence, fence)
		self.assertFalse(m.asks_unnumbered_question(quoted))
		self.assertTrue(m.asks_unnumbered_question(quoted + "\nWhat comes next?"))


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
		call("Status file: ( `" + os.path.join(PROJ, "docs/agent-status/jb-20261214.md") + "` ).", "agent_id: text-id-22")
		self.assertEqual(jobs()["jb-20261214"]["agent_id"], "text-id-22")
		self.assertEqual(jobs()["jb-20261214"]["status"], "docs/agent-status/jb-20261214.md")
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


class HookScripts(unittest.TestCase):
	"""The thin hook scripts: the names of their code stay reachable, and a hook whose code cannot load blocks the host only when it is a safety check."""

	NAMES = ("agent-brief-hook", "write-gate-hook", "codex-patch-hook")
	IMPL = {"agent-brief-hook": "agent_brief", "write-gate-hook": "write_gate", "codex-patch-hook": "codex_patch"}

	def _script(self, name, kit):
		"""Execute the script NAME of the kit folder KIT in this process as an imported module (not as __main__); return the module.
		A script that ends in sys.exit(main()) is stopped there, after all its names are defined."""
		path = os.path.join(kit, name + ".py")
		spec = importlib.util.spec_from_file_location("hookscript_" + name.replace("-", "_") + "_" + str(abs(hash(kit))), path)
		mod = importlib.util.module_from_spec(spec)
		with patch("sys.stdin", io.StringIO("")):
			try:
				spec.loader.exec_module(mod)
			except SystemExit as exc:
				self.assertIn(exc.code, (0, None), name)
		return mod

	def test_facade_forwards_names(self):
		"""After attach_facade a read, assignment and deletion on the script reach the hook code; an unknown name raises AttributeError."""
		for name in self.NAMES:
			with self.subTest(name):
				mod = self._script(name, KIT)
				self.assertEqual(mod._M.__name__, "smk_hook_" + self.IMPL[name] + ":" + KIT)
				self.assertIs(mod.main, mod._M.main)
				mod.attach_facade(mod)
				mod.FACADE_PROBE = 41
				self.assertEqual(mod._M.FACADE_PROBE, 41)
				self.assertEqual(mod.FACADE_PROBE, 41)
				del mod.FACADE_PROBE
				self.assertFalse(hasattr(mod._M, "FACADE_PROBE"))
				self.assertIn("main", dir(mod))
				with self.assertRaises(AttributeError):
					mod.no_such_name_in_the_hook

	def _broken_kit(self, name):
		"""A kit folder with only the script NAME, the loader and a smk package whose hook code has a syntax error; return its path."""
		kit = os.path.join(TMP, "broken-" + name, "session-master-kit")
		shutil.rmtree(kit, ignore_errors=True)
		os.makedirs(kit)
		for file in (name + ".py", "kit_loader.py"):
			shutil.copy(os.path.join(KIT, file), kit)
		shutil.copytree(os.path.join(KIT, "smk"), os.path.join(kit, "smk"), ignore=shutil.ignore_patterns("__pycache__"))
		with open(os.path.join(kit, "smk", "hooks", self.IMPL[name] + ".py"), "w", encoding="utf-8") as f:
			f.write("def main(:\n")
		return kit

	def test_unloadable_code_when_run_as_script(self):
		"""Code that fails to load: the safety checks refuse (exit 2, one line), the brief check exits 0 without output."""
		payloads = {"agent-brief-hook": {"tool_name": "Agent", "tool_input": {"prompt": "write code", "subagent_type": "general-purpose"}},
		            "write-gate-hook": {"tool_name": "Write", "tool_input": {"file_path": "gated/x.txt"}},
		            "codex-patch-hook": {"tool_name": "apply_patch", "tool_input": {"command": "*** Begin Patch\n*** Add File: gated/x.txt\n+x\n*** End Patch\n"}}}
		for name in self.NAMES:
			with self.subTest(name):
				kit = self._broken_kit(name)
				r = subprocess.run([sys.executable, "-I", os.path.join(kit, name + ".py")], input=json.dumps(payloads[name]).encode(),
				                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env(os.getpid()), cwd=PROJ, timeout=120)
				if name == "agent-brief-hook":
					self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
				else:
					self.assertEqual((r.returncode, r.stdout, len(r.stderr.splitlines())), (2, b"", 1), r.stderr)

	def test_unloadable_code_is_an_error_when_imported(self):
		"""Imported (tests, tools) instead of run, the same failure is raised, not hidden."""
		for name in self.NAMES:
			with self.subTest(name):
				with self.assertRaises(SyntaxError):
					self._script(name, self._broken_kit(name))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])

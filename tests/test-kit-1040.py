#!/usr/bin/env python3
"""Multi-provider tests for session-master-kit 10.4.0 (Claude Code, Gemini/Antigravity, GPT/Codex)."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

PROJECT_DIR = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT_DIR = os.path.join(PROJECT_DIR, "session-master-kit")
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]


def _load(name):
	spec = importlib.util.spec_from_file_location(name, os.path.join(KIT_DIR, name + ".py"))
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


P = _load("providers")


def _run_hook(script_args, payload, env_extra=None):
	cmd = [sys.executable, "-I", os.path.join(KIT_DIR, script_args[0]), *script_args[1:]]
	env = os.environ.copy()
	env["SESSION_MASTER_PROJECT_DIR"] = PROJECT_DIR
	if env_extra:
		env.update(env_extra)
	return subprocess.run(cmd, input=json.dumps(payload), text=True, capture_output=True, cwd=PROJECT_DIR, env=env, timeout=15)


class TestProviderDetection(unittest.TestCase):
	def test_master_help_is_provider_neutral(self):
		cmd = [sys.executable, "-I", os.path.join(KIT_DIR, "master.py"), "--help"]
		env = os.environ.copy()
		env["SESSION_MASTER_PROJECT_DIR"] = PROJECT_DIR
		result = subprocess.run(cmd, cwd=PROJECT_DIR, env=env, text=True, capture_output=True, timeout=15)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("Provider-neutral master session lock", result.stdout)
		self.assertNotIn("parallel Claude Code sessions", result.stdout)
		self.assertNotIn("Claude process PID", result.stdout)

	def test_detect_provider_cmd(self):
		self.assertEqual(P.detect_provider_cmd("/usr/local/bin/claude --resume"), "claude")
		self.assertEqual(P.detect_provider_cmd("node /opt/lib/claude-code/cli.js"), "claude")
		self.assertEqual(P.detect_provider_cmd("/Users/u/.gemini/bin/agy --hub --add-dir=/repo"), "gemini")
		self.assertEqual(P.detect_provider_cmd("gemini --model gemini-2.5-pro"), "gemini")
		self.assertEqual(P.detect_provider_cmd("node /usr/lib/@google/gemini-cli/dist/index.js"), "gemini")
		self.assertEqual(P.detect_provider_cmd("/opt/homebrew/bin/codex --full-auto"), "gpt")
		self.assertEqual(P.detect_provider_cmd("node /usr/lib/@openai/codex/bin/codex.js"), "gpt")
		# Additional coding-agent providers (10.7.0)
		self.assertEqual(P.detect_provider_cmd("/usr/local/bin/cursor-agent --print"), "cursor")
		self.assertEqual(P.detect_provider_cmd("/usr/local/bin/windsurf ."), "windsurf")
		self.assertEqual(P.detect_provider_cmd("node /opt/cline/cli.js"), "cline")
		self.assertEqual(P.detect_provider_cmd("/opt/homebrew/bin/opencode"), "opencode")
		self.assertEqual(P.detect_provider_cmd("python3 -m aider --model sonnet"), "aider")
		self.assertEqual(P.detect_provider_cmd("/opt/homebrew/bin/gh copilot suggest"), "copilot")
		self.assertEqual(P.detect_provider_cmd("/usr/local/bin/copilot"), "copilot")
		self.assertEqual(P.detect_provider_cmd("/usr/local/bin/kiro-cli chat"), "kiro")
		self.assertEqual(P.detect_provider_cmd("q chat --trust-all-tools"), "kiro")
		self.assertEqual(P.detect_provider_cmd("/opt/homebrew/bin/ollama serve"), "ollama")
		self.assertIsNone(P.detect_provider_cmd("/usr/bin/python3 server.py"))

	def test_model_tiers(self):
		self.assertEqual(P.resolve_model_tier("top", provider="claude"), "opus")
		self.assertEqual(P.resolve_model_tier("mid", provider="claude"), "sonnet")
		self.assertEqual(P.resolve_model_tier("light", provider="claude"), "haiku")
		self.assertEqual(P.resolve_model_tier("top", provider="gemini"), "pro")
		self.assertEqual(P.resolve_model_tier("mid", provider="gemini"), "flash")
		self.assertEqual(P.resolve_model_tier("light", provider="gemini"), "flash_lite")
		self.assertEqual(P.resolve_model_tier("top", provider="gpt"), "gpt-6.2-astra")
		self.assertEqual(P.resolve_model_tier("deep", provider="gpt"), "o3")
		self.assertEqual(P.resolve_model_tier("top", provider="cursor"), "claude-4-sonnet")
		self.assertEqual(P.resolve_model_tier("top", provider="windsurf"), "swe-1")
		self.assertEqual(P.resolve_model_tier("top", provider="ollama"), "qwen2.5-coder:32b")
		# Explicit model names pass through untouched
		self.assertEqual(P.resolve_model_tier("sonnet", provider="gemini"), "sonnet")
		# Every provider in PROVIDERS has metadata and model tiers
		for pid in P.PROVIDERS:
			self.assertIn(pid, P.PROVIDER_METADATA)
			self.assertIn(pid, P.DEFAULT_MODEL_TIERS)

	def test_cursor_windsurf_copilot_hook_protocols(self):
		# Cursor beforeShellExecution
		proto, norm = P.normalize_hook_payload({
			"cursor_version": "0.50.0",
			"hook_event_name": "beforeShellExecution",
			"conversation_id": "cur-123",
			"command": "echo hi",
		})
		self.assertEqual(proto, "cursor")
		self.assertEqual(norm["tool_name"], "Bash")
		self.assertEqual(norm["tool_input"]["command"], "echo hi")
		self.assertEqual(norm["session_id"], "cur-123")

		# Windsurf Cascade pre_run_command
		proto, norm = P.normalize_hook_payload({
			"agent_action_name": "pre_run_command",
			"trajectory_id": "ws-456",
			"tool_info": {"command_line": "npm test"},
		})
		self.assertEqual(proto, "windsurf")
		self.assertEqual(norm["tool_name"], "Bash")
		self.assertEqual(norm["tool_input"]["command"], "npm test")
		self.assertEqual(norm["session_id"], "ws-456")

		# GitHub Copilot CLI preToolUse
		proto, norm = P.normalize_hook_payload({
			"hook_event_name": "preToolUse",
			"toolName": "bash",
			"toolArgs": json.dumps({"command": "git status"}),
		})
		self.assertEqual(proto, "copilot")
		self.assertEqual(norm["tool_name"], "Bash")
		self.assertEqual(norm["tool_input"]["command"], "git status")

		# Cursor & Copilot hook response via write-gate-hook (allow)
		res_cur = _run_hook(["master.py", "hook"], {"cursor_version": "0.50", "hook_event_name": "beforeShellExecution", "command": "ls"})
		self.assertEqual(res_cur.returncode, 0)
		self.assertEqual(json.loads(res_cur.stdout)["permission"], "allow")
		res_cop = _run_hook(["master.py", "hook"], {"hook_event_name": "preToolUse", "toolName": "bash", "toolArgs": '{"command":"ls"}'})
		self.assertEqual(res_cop.returncode, 0)
		self.assertEqual(json.loads(res_cop.stdout)["permissionDecision"], "allow")


class TestMultiProtocolHooks(unittest.TestCase):
	def test_codex_native_events(self):
		with open(os.path.join(KIT_DIR, "templates", "hooks.codex.example.json")) as f:
			template = json.load(f)
		with open(os.path.join(PROJECT_DIR, "hooks-examples", "settings.hooks.codex.example.json")) as f:
			self.assertEqual(template, json.load(f))
		for tool in ("Bash", "apply_patch", "spawn_agent"):
			self.assertEqual(sum(bool(re.search(group["matcher"], tool)) for group in template["hooks"]["PreToolUse"]), 1)
		event = {"turn_id": "turn", "session_id": "session", "hook_event_name": "PreToolUse",
		         "tool_name": "spawn_agent", "tool_input": {"message": "Do work", "task_name": "demo"}}
		self.assertEqual(_run_hook(["agent-brief-hook.py"], event).returncode, 2)
		event["tool_input"]["message"] = "Read docs/hard-rules.md first. Status file: docs/agent-status/demo.md"
		self.assertEqual(_run_hook(["agent-brief-hook.py"], event).returncode, 0)
		with tempfile.TemporaryDirectory() as state:
			event.update(hook_event_name="PostToolUse", tool_response={"agent_id": "codex-example"})
			r = _run_hook(["master.py", "agent-hook"], event, {"SESSION_MASTER_DIR": state, "MASTER_NO_CAFFEINE": "1"})
			self.assertEqual(r.returncode, 0, r.stderr)
			with open(os.path.join(state, "procs.json")) as f:
				self.assertEqual(json.load(f)[0]["agent_id"], "codex-example")

	def test_codex_patch_checks_all_paths(self):
		with tempfile.TemporaryDirectory() as state:
			with open(os.path.join(state, "file-locks.json"), "w") as f:
				json.dump({"locked file": {"session_id": "other", "owner": "test"}}, f)
			event = {"hook_event_name": "PreToolUse", "turn_id": "turn", "session_id": "session",
			         "cwd": PROJECT_DIR, "tool_name": "apply_patch"}
			for header in ("Add File", "Delete File", "Update File", "Move to"):
				event["tool_input"] = {"command": "*** Begin Patch\n*** Update File: first\n*** " + header + ": locked file\n*** End Patch"}
				r = _run_hook(["codex-patch-hook.py"], event, {"SESSION_MASTER_DIR": state})
				self.assertEqual(r.returncode, 2, r.stderr)
				self.assertIn("locked file", r.stderr)
			event["tool_input"] = {"command": "*** Begin Patch\n*** Add File: first\n+*** Delete File: locked file\n*** End Patch"}
			self.assertEqual(_run_hook(["codex-patch-hook.py"], event, {"SESSION_MASTER_DIR": state}).returncode, 0)

	def test_agent_brief_hook_claude(self):
		bad = _run_hook(["agent-brief-hook.py"], {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose", "prompt": "Do work"}})
		self.assertEqual(bad.returncode, 2)
		self.assertIn("docs/hard-rules.md", bad.stderr)

		ok = _run_hook(["agent-brief-hook.py"], {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose", "prompt": "Read docs/hard-rules.md first."}})
		self.assertEqual(ok.returncode, 0)

	def test_agent_brief_hook_antigravity(self):
		bad = _run_hook(["agent-brief-hook.py"], {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Coder", "Prompt": "Do work"}}})
		self.assertEqual(bad.returncode, 0)
		out = json.loads(bad.stdout)
		self.assertEqual(out["decision"], "deny")
		self.assertIn("docs/hard-rules.md", out["reason"])

		ok = _run_hook(["agent-brief-hook.py"], {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Coder", "Prompt": "Read docs/hard-rules.md first."}}})
		self.assertEqual(ok.returncode, 0)
		self.assertEqual(json.loads(ok.stdout)["decision"], "allow")

		exempt = _run_hook(["agent-brief-hook.py"], {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Scout", "Prompt": "Explore"}}})
		self.assertEqual(exempt.returncode, 0)
		self.assertEqual(json.loads(exempt.stdout)["decision"], "allow")

	def test_master_hook_antigravity_edit_allow(self):
		res = _run_hook(["master.py", "hook"], {"toolCall": {"name": "edit_file", "args": {"Path": "README.md"}}})
		self.assertEqual(res.returncode, 0)
		self.assertEqual(json.loads(res.stdout)["decision"], "allow")

	def test_write_gate_hook_antigravity_allow(self):
		res = _run_hook(["write-gate-hook.py"], {"toolCall": {"name": "write_file", "args": {"Path": "README.md"}}})
		self.assertEqual(res.returncode, 0)
		self.assertEqual(json.loads(res.stdout)["decision"], "allow")

	def test_gemini_cli_and_codex_normalization(self):
		proto_g, norm_g = P.normalize_hook_payload({"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": "ls"}})
		self.assertEqual(proto_g, "gemini-cli")
		self.assertEqual(norm_g["tool_name"], "Bash")
		self.assertEqual(norm_g["tool_input"]["command"], "ls")

		proto_x, norm_x = P.normalize_hook_payload({"provider": "gpt", "tool_name": "apply_patch", "tool_input": {"path": "docs/handover.md"}})
		self.assertEqual(proto_x, "codex")
		self.assertEqual(norm_x["tool_name"], "Edit")
		self.assertEqual(norm_x["tool_input"]["file_path"], "docs/handover.md")


class TestMultiProviderTranscripts(unittest.TestCase):
	def test_antigravity_transcript_parse_and_context(self):
		with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
			f.write(json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-10T20:00:00Z", "content": "Hello"}) + "\n")
			f.write(json.dumps({
				"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-10T20:00:01Z",
				"model": "gemini-4-neon-high", "input_tokens": 12000, "cache_read_tokens": 200000, "output_tokens": 500,
				"content": "Should we proceed?",
				"tool_calls": [{"name": "read_file", "args": {"Path": '"/repo/README.md"'}}],
			}) + "\n")
			f.write(json.dumps({"step_index": 2, "type": "GENERIC", "created_at": "2026-12-10T20:00:02Z", "content": "x" * 400}) + "\n")
			path = f.name
		try:
			self.assertEqual(P.detect_transcript_format(path), "antigravity")
			self.assertEqual(P.last_context_tokens(path), 212000)
			self.assertEqual(P.last_assistant_text(path), "Should we proceed?")
			evs = P.parse_antigravity_transcript(path)
			self.assertEqual(len(evs), 2)
			self.assertEqual(evs[0]["tool_uses"][0][0], "Read")
			self.assertEqual(evs[1]["chars"], 400)

			# Test main-context-hook with Antigravity PreInvocation payload
			res0 = _run_hook(["main-context-hook.py"], {"hookEventName": "PreInvocation", "invocationNum": 0, "transcriptPath": path})
			self.assertEqual(res0.returncode, 0)
			out0 = json.loads(res0.stdout)
			self.assertIn("injectSteps", out0)
			self.assertIn("212k", out0["injectSteps"][0]["systemMessage"]["systemMessage"])

			# invocationNum > 0 must NOT re-inject
			res1 = _run_hook(["main-context-hook.py"], {"hookEventName": "PreInvocation", "invocationNum": 1, "transcriptPath": path})
			self.assertEqual(json.loads(res1.stdout), {})
		finally:
			os.unlink(path)

	def test_codex_transcript_parse_and_context(self):
		with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:00Z", "type": "session_meta", "payload": {"model": "gpt-5"}}) + "\n")
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:01Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 5000, "cached_input_tokens": 45000, "output_tokens": 300}}}}) + "\n")
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:02Z", "type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "shell", "arguments": '{"command":"mvn test"}'}}) + "\n")
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:03Z", "type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "BUILD SUCCESS"}}) + "\n")
			path = f.name
		try:
			self.assertEqual(P.detect_transcript_format(path), "codex")
			self.assertEqual(P.last_context_tokens(path), 50000)
			evs = P.parse_codex_transcript(path)
			self.assertEqual(len(evs), 3)
			self.assertEqual(evs[1]["tool"], "Bash")
		finally:
			os.unlink(path)

	def test_gemini_cli_transcript_parse_and_context(self):
		with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
			json.dump({
				"messages": [
					{"type": "user", "content": "hi", "timestamp": "2026-12-10T20:00:00Z"},
					{"type": "gemini", "model": "gemini-2.5-pro", "content": "done", "timestamp": "2026-12-10T20:00:02Z",
					 "tokens": {"input": 4000, "cached": 16000, "output": 200},
					 "toolCalls": [{"name": "run_shell_command", "args": {"command": "ls"}, "result": "ok"}]},
				]
			}, f)
			path = f.name
		try:
			self.assertEqual(P.detect_transcript_format(path), "gemini-cli")
			self.assertEqual(P.last_context_tokens(path), 20000)
			self.assertEqual(P.last_assistant_text(path), "done")
			evs = P.parse_gemini_cli_transcript(path)
			self.assertEqual(len(evs), 2)
		finally:
			os.unlink(path)


class TestAgentModelCheck(unittest.TestCase):
	def _ev(self, prompt, **kw):
		return {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": dict({"prompt": prompt}, **kw)}

	def test_model_policy(self):
		env = {"SESSION_MASTER_PROVIDER": "claude"}
		base = "Read docs/hard-rules.md first. MODEL: %s"
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "opus", model="opus"), env)
		self.assertEqual(r.returncode, 2)
		self.assertIn("mid tier", r.stderr)
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "opus (reason: needs deep proof of compat)", model="opus"), env)
		self.assertEqual(r.returncode, 0)
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "sonnet", model="sonnet"), env)
		self.assertEqual(r.returncode, 0)
		self.assertNotIn("inherits", r.stdout)
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "sonnet"), env)
		self.assertEqual(r.returncode, 0)
		self.assertIn("inherits", r.stdout)
		r = _run_hook(["agent-brief-hook.py"], self._ev("look around", subagent_type="Explore", model="opus"), env)
		self.assertEqual(r.returncode, 0)


class TestMasterArgs(unittest.TestCase):
	def test_missing_flag_value_and_t_add_separator(self):
		with tempfile.TemporaryDirectory() as state:
			env = {"SESSION_MASTER_DIR": state, "MASTER_NO_CAFFEINE": "1"}
			cmd = [sys.executable, "-I", os.path.join(KIT_DIR, "master.py")]
			r = subprocess.run(cmd + ["brief", "job1", "--model"], capture_output=True, text=True, env=dict(os.environ, **env), timeout=15)
			self.assertNotIn("Traceback", r.stderr)
			self.assertIn("missing value for --model", r.stderr)
			r = subprocess.run(cmd + ["t-add", "--title", "x", "--", "-leading dash"], capture_output=True, text=True, env=dict(os.environ, **env), timeout=15)
			self.assertNotIn("usage:", r.stderr + r.stdout)


if __name__ == "__main__":
	unittest.main()

#!/usr/bin/env python3
"""Multi-provider tests for session-master-kit 10.4.0 (Claude Code, Gemini/Antigravity, GPT/Codex)."""
import atexit
import shutil
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

PROJECT_DIR = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT_DIR = os.path.join(PROJECT_DIR, "session-master-kit")
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]


def _load(name):
	"""Import the kit module from its file and return it."""
	path = os.path.join(KIT_DIR, name + ".py")
	if not os.path.isfile(path):
		path = os.path.join(KIT_DIR, name, "__init__.py")	# a package such as providers/
	return tkit.load_path(name, path)


P = _load("providers")

# Every kit process started here gets its own state dir, HOME, ledger, tasks and questions files: nothing is written into the
# checkout's docs/ or the caller's ~/.cache/claude-master (master.py resolves the project from its own folder, not from the env).
_ISO = tempfile.mkdtemp(prefix="smk1040-")
atexit.register(shutil.rmtree, _ISO, ignore_errors=True)  # also after a failed run
ISO_ENV = {
	"SESSION_MASTER_DIR": os.path.join(_ISO, "state"), "CLAUDE_MASTER_DIR": os.path.join(_ISO, "state"),
	"HOME": os.path.join(_ISO, "home"), "USERPROFILE": os.path.join(_ISO, "home"),
	"MASTER_LEDGER_FILE": os.path.join(_ISO, "docs", "ledger.jsonl"), "MASTER_TASKS_FILE": os.path.join(_ISO, "docs", "open-tasks.md"),
	"MASTER_QUESTIONS_FILE": os.path.join(_ISO, "docs", "open-questions.md"),
	"MASTER_NO_STATS": "1", "MASTER_NO_CAFFEINE": "1", "AGY_BIN": "none",
}
for _d in ("state", "home", "docs"):
	os.makedirs(os.path.join(_ISO, _d), exist_ok=True)


def tearDownModule():
	"""Remove the temporary state directory shared by this module's tests."""
	import shutil
	shutil.rmtree(_ISO, ignore_errors=True)


def _iso_env(extra=None):
	"""Return a copy of the environment pointing every kit state, ledger and home path at the temporary directory."""
	env = os.environ.copy()
	env.update(ISO_ENV)
	env["SESSION_MASTER_PROJECT_DIR"] = PROJECT_DIR
	if extra:
		env.update(extra)
	return env


def _docs_snapshot():
	"""Return (name, size, mtime) for every file in the checkout's docs/ folder, to detect writes into it."""
	d = os.path.join(PROJECT_DIR, "docs")
	if not os.path.isdir(d):
		return []
	return sorted((n, os.path.getsize(os.path.join(d, n)), os.path.getmtime(os.path.join(d, n))) for n in os.listdir(d))


def _run_hook(script_args, payload, env_extra=None):
	"""Run a kit script with `payload` as JSON on stdin in the isolated environment and return the CompletedProcess."""
	cmd = [sys.executable, "-I", os.path.join(KIT_DIR, script_args[0]), *script_args[1:]]
	env = _iso_env()
	if env_extra:
		env.update(env_extra)
	return subprocess.run(cmd, input=json.dumps(payload), text=True, capture_output=True, cwd=PROJECT_DIR, env=env, timeout=60)


class TestProviderDetection(unittest.TestCase):
	"""Provider detection from process commands, model tier resolution and hook payloads of the editor-based providers."""

	def test_windsurf_installation_detection(self):
		"""Find either desktop release from its launcher or user directory."""
		with tempfile.TemporaryDirectory(dir=_ISO) as root:
			bin_dir = os.path.join(root, "bin")
			os.mkdir(bin_dir)
			with mock.patch.dict(os.environ, {"HOME": root, "USERPROFILE": root, "PATH": bin_dir,
			                                "APPDATA": os.path.join(root, "roaming"), "PATHEXT": ".EXE"}):
				self.assertFalse(P.detect_provider_available("windsurf"))
				for name, expected in (("devin-desktop", True), ("windsurf", True), ("surf", True), ("devin", False)):
					with self.subTest(launcher=name):
						path = os.path.join(bin_dir, name + (".exe" if os.name == "nt" else ""))
						with open(path, "w"):
							pass
						os.chmod(path, 0o700)
						detected = P.detect_provider_available("windsurf")
						os.remove(path)
						self.assertEqual(detected, expected)
				for name, expected in ((".devin", True), ("Library/Application Support/Devin", True),
				                       (".config/Devin/User", True), ("roaming/Devin/User", True),
				                       (".codeium/windsurf", True), (".windsurf", True), (".config/devin", False),
				                       ("roaming/devin", False)):
					with self.subTest(directory=name):
						path = os.path.join(root, name)
						os.makedirs(path, exist_ok=True)
						detected = P.detect_provider_available("windsurf")
						os.rmdir(path)
						self.assertEqual(detected, expected)

	def test_windsurf_process_detection(self):
		"""Identify desktop commands independently of the separate terminal agent."""
		for cmd, win in (("/usr/local/bin/devin-desktop .", False), ("Devin.app", False),
		                 ('"C:\\Program Files\\Devin\\devin-desktop.cmd" .', True),
		                 ("windsurf .", False), ("surf .", False), ("cascade", False)):
			with self.subTest(command=cmd):
				self.assertEqual(P.detect_provider_cmd(cmd, win=win), "windsurf")
		self.assertIsNone(P.detect_provider_cmd("/usr/local/bin/devin", win=False))
		self.assertIsNone(P.detect_provider_cmd("devin.exe", win=True))

	def test_devin_local_hook_protocol(self):
		"""The desktop agent's shell hook normalizes to the kit's shell tool under the Windsurf provider."""
		payload = {"hook_event_name": "PreToolUse", "tool_name": "exec", "tool_input": {"command": "echo hello"},
		           "session_id": "session-1", "prompt_id": "prompt-1"}
		with mock.patch.dict(os.environ, {"DEVIN_PROJECT_DIR": _ISO}):
			proto, norm = P.normalize_hook_payload(payload)
			edit = dict(payload, tool_name="edit", tool_input={"path": "example.py"})
			_, edit_norm = P.normalize_hook_payload(edit)
			self.assertEqual(edit_norm["tool_name"], "Edit")
			self.assertEqual(edit_norm["tool_input"]["file_path"], "example.py")
			self.assertEqual(P.detect_hook_protocol({"hook_event_name": "PreToolUse", "tool_name": "Bash"}), "claude")
		self.assertEqual(proto, "devin-local")
		self.assertEqual(P.protocol_owner(proto).NAME, "windsurf")
		self.assertEqual(norm["tool_name"], "Bash")
		self.assertEqual(norm["tool_input"]["command"], "echo hello")
		self.assertEqual(norm["session_id"], "session-1")
		with tempfile.TemporaryDirectory(dir=_ISO) as state:
			with open(os.path.join(state, "file-locks.json"), "w", encoding="utf-8") as f:
				json.dump({"example.py": {"owner": "test", "session_id": "other"}}, f)
			env = {"SESSION_MASTER_DIR": state, "DEVIN_PROJECT_DIR": PROJECT_DIR}
			blocked = _run_hook(["master.py", "hook"], edit, env)
			self.assertEqual(blocked.returncode, 2, blocked.stderr)
			self.assertIn("BLOCKED (file lock): example.py", blocked.stderr)
			self.assertEqual(_run_hook(["master.py", "hook"], payload, env).returncode, 0)

	def test_master_help_is_provider_neutral(self):
		"""`master.py --help` describes the master lock without naming a single provider."""
		cmd = [sys.executable, "-I", tkit.kit_path("master", folder=KIT_DIR), "--help"]
		env = _iso_env()
		result = subprocess.run(cmd, cwd=PROJECT_DIR, env=env, text=True, capture_output=True, timeout=15)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("Provider-neutral master session lock", result.stdout)
		self.assertNotIn("parallel Claude Code sessions", result.stdout)
		self.assertNotIn("Claude process PID", result.stdout)

	def test_detect_provider_cmd(self):
		"""Check: detect provider cmd."""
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
		self.assertEqual(P.detect_provider_cmd("/opt/homebrew/bin/kimi -p prompt"), "kimi")
		self.assertEqual(P.detect_provider_cmd("node /usr/lib/@moonshot-ai/kimi-code/dist/cli.js"), "kimi")
		self.assertEqual(P.detect_provider_cmd("/opt/homebrew/bin/ollama serve"), "ollama")
		self.assertIsNone(P.detect_provider_cmd("/usr/bin/python3 server.py"))

	def test_model_tiers(self):
		"""Check: model tiers."""
		self.assertEqual(P.resolve_model_tier("top", provider="claude"), "opus")
		self.assertEqual(P.resolve_model_tier("mid", provider="claude"), "sonnet")
		self.assertEqual(P.resolve_model_tier("light", provider="claude"), "haiku")
		self.assertEqual(P.resolve_model_tier("top", provider="gemini"), "gemini-4-neon-high")
		self.assertEqual(P.resolve_model_tier("mid", provider="gemini"), "gemini-helium-high")
		self.assertEqual(P.resolve_model_tier("light", provider="gemini"), "gemini-helium-low")
		self.assertEqual(P.resolve_model_tier("deep", provider="gemini"), "gemini-4-carbon-high")
		config = P.json5_load(os.path.join(PROJECT_DIR, "session-master-config.json"))
		self.assertEqual(config["model_tiers"]["gemini"], P.DEFAULT_MODEL_TIERS["gemini"])
		self.assertEqual(P.resolve_model_tier("top", provider="gpt"), "gpt-6.3-astra")
		self.assertEqual(P.resolve_model_tier("mid", provider="gpt"), "gpt-6.2-sol")
		self.assertEqual(P.resolve_model_tier("light", provider="gpt"), "gpt-6-luna")
		self.assertEqual(P.resolve_model_tier("deep", provider="gpt"), "gpt-6.3-astra")
		self.assertEqual(P.resolve_model_tier("top", provider="cursor"), "claude-4-sonnet")
		self.assertEqual(P.resolve_model_tier("top", provider="windsurf"), "swe-1")
		self.assertEqual(P.resolve_model_tier("top", provider="ollama"), "qwen2.5-coder:32b")
		# Explicit model names pass through untouched
		self.assertEqual(P.resolve_model_tier("sonnet", provider="gemini"), "sonnet")
		# Every provider in PROVIDERS has metadata and model tiers
		for pid in P.PROVIDERS:
			self.assertIn(pid, P.PROVIDER_METADATA)
			self.assertIn(pid, P.DEFAULT_MODEL_TIERS)

	def test_hook_session_aliases(self):
		"""Every hook wire format and the command audit use the same session identifier."""
		from smk.providers.protocol import audit_ids
		cases = (
			("claude", {"session_id": "claude-1", "hook_event_name": "PreToolUse"}, "claude-1"),
			("codex", {"codex_session_id": "codex-1"}, "codex-1"),
			("gemini-cli", {"session_id": "gemini-1", "hook_event_name": "BeforeTool"}, "gemini-1"),
			("antigravity", {"conversationId": "gravity-1"}, "gravity-1"),
			("cursor", {"conversation_id": "cursor-1", "cursor_version": "0.50"}, "cursor-1"),
			("windsurf", {"trajectory_id": "windsurf-1", "agent_action_name": "pre_run_command"}, "windsurf-1"),
			("copilot", {"sessionId": "copilot-1"}, "copilot-1"),
			("devin-local", {"session_id": "devin-1", "hook_event_name": "PreToolUse", "prompt_id": "prompt-1"}, "devin-1"),
		)
		with mock.patch.dict(os.environ, {"DEVIN_PROJECT_DIR": _ISO}):
			for expected, payload, sid in cases:
				with self.subTest(protocol=expected):
					original = dict(payload)
					proto, norm = P.normalize_hook_payload(payload)
					self.assertEqual((proto, norm.get("session_id")), (expected, sid))
					self.assertEqual(audit_ids(payload)[0], sid)
					self.assertEqual(audit_ids(norm)[0], sid)
					self.assertEqual(payload, original)
					self.assertEqual({k: norm[k] for k in original}, original)

	def test_hook_session_alias_precedence(self):
		"""A populated canonical key wins; empty keys fall through without inventing a session id."""
		from smk.providers.protocol import audit_ids
		aliases = {"codex_session_id": "codex", "sessionId": "copilot", "conversationId": "antigravity",
		           "conversation_id": "cursor", "trajectory_id": "windsurf"}
		for payload, sid in ((dict(aliases, session_id="canonical"), "canonical"),
		                     (dict(aliases, session_id=""), "codex"),
		                     ({"session_id": None, "conversationId": "antigravity"}, "antigravity"),
		                     ({"conversation_id": "cursor"}, "cursor"),
		                     ({"trajectory_id": "windsurf"}, "windsurf")):
			with self.subTest(payload=payload):
				_, norm = P.normalize_hook_payload(payload)
				self.assertEqual(norm.get("session_id"), sid)
				self.assertEqual(audit_ids(payload)[0], sid)
		self.assertNotIn("session_id", P.normalize_hook_payload({})[1])
		self.assertNotIn("session_id", P.normalize_hook_payload({"codex_session_id": ""})[1])

	def test_gemini_model_keywords(self):
		"""Recognize Gemini model families even without the provider prefix."""
		for model in ("helium-high", "helium-low", "hydrogen", "carbon-high", "neon-high", "flash_lite", "pro-high"):
			with self.subTest(model=model):
				self.assertEqual(P.infer_provider_from_model(model), "gemini")

	def test_cursor_windsurf_copilot_hook_protocols(self):
		"""Cursor, Windsurf and Copilot payloads are recognized and normalized, and master.py hook answers in each host's format."""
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

		# GitHub Copilot CLI preToolUse: the documented camelCase payload has no event name and no version field
		proto, norm = P.normalize_hook_payload({
			"timestamp": 1704614600000,
			"cwd": "/repo",
			"sessionId": "cop-789",
			"toolName": "bash",
			"toolArgs": json.dumps({"command": "git status"}),
		})
		self.assertEqual(proto, "copilot")
		self.assertEqual(norm["tool_name"], "Bash")
		self.assertEqual(norm["tool_input"]["command"], "git status")
		self.assertEqual(norm["session_id"], "cop-789")
		proto, norm = P.normalize_hook_payload({"timestamp": 1, "cwd": "/repo", "toolName": "edit",
		                                        "toolArgs": json.dumps({"path": "docs/handover.md"}), "toolResult": {"resultType": "success"}})
		self.assertEqual((proto, norm["tool_name"], norm["tool_input"]["file_path"]), ("copilot", "Edit", "docs/handover.md"))
		self.assertEqual(norm["tool_response"], {"resultType": "success"})
		self.assertEqual(P.detect_hook_protocol({"timestamp": 1, "cwd": "/repo", "source": "new", "initialPrompt": "hi"}), "copilot")
		self.assertEqual(P.detect_hook_protocol({"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "hi", "cwd": "/r"}), "claude")

		# Cursor & Copilot hook response via write-gate-hook (allow)
		res_cur = _run_hook(["master.py", "hook"], {"cursor_version": "0.50", "hook_event_name": "beforeShellExecution", "command": "ls"})
		self.assertEqual(res_cur.returncode, 0)
		self.assertEqual(json.loads(res_cur.stdout)["permission"], "allow")
		res_cop = _run_hook(["master.py", "hook"], {"timestamp": 1704614600000, "cwd": PROJECT_DIR, "toolName": "bash", "toolArgs": '{"command":"ls"}'})
		self.assertEqual(res_cop.returncode, 0)
		self.assertEqual(json.loads(res_cop.stdout)["permissionDecision"], "allow")


class TestMultiProtocolHooks(unittest.TestCase):
	"""Hook templates and the brief, patch, write and edit hooks across the supported host protocols."""

	def test_setup_templates_equal_documented_examples(self):
		"""`smk setup` merges templates/; the documented copies in examples/hooks/ must be the same hooks for every host."""
		pairs = {"hooks.antigravity.example.json": "hooks.antigravity.example.json", "hooks.copilot.example.json": "hooks.copilot.example.json",
		         "hooks.cursor.example.json": "hooks.cursor.example.json", "hooks.windsurf.example.json": "hooks.windsurf.example.json",
		         "hooks.devin-desktop.example.json": "hooks.devin-desktop.example.json",
		         "hooks.codex.example.json": "settings.hooks.codex.example.json",
		         "hooks.gemini-cli.example.json": "settings.hooks.gemini-cli.example.json",
		         "hooks.claude.example.json": "claude.settings.hooks.example.json",
		         "hooks.claude.windows.example.json": "claude.settings.hooks.windows.example.json"}
		tdir, ddir = os.path.join(KIT_DIR, "templates"), os.path.join(PROJECT_DIR, "examples", "hooks")
		self.assertEqual(sorted(n for n in os.listdir(tdir) if n.startswith("hooks.") and n.endswith(".json")), sorted(pairs))
		for tmpl, doc in pairs.items():
			with open(os.path.join(tdir, tmpl), encoding="utf-8") as a, open(os.path.join(ddir, doc), encoding="utf-8") as b:
				template, example = json.load(a), json.load(b)
				self.assertEqual(template.get("hooks", template), example.get("hooks", example), "%s differs from examples/hooks/%s" % (tmpl, doc))

	def test_codex_native_events(self):
		"""The Codex hook template matches its example and covers Codex's native tool events."""
		with open(os.path.join(KIT_DIR, "templates", "hooks.codex.example.json")) as f:
			template = json.load(f)
		with open(os.path.join(PROJECT_DIR, "examples/hooks", "settings.hooks.codex.example.json")) as f:
			self.assertEqual(template, json.load(f))
		for tool in ("Bash", "apply_patch", "spawn_agent"):
			self.assertEqual(sum(bool(re.search(group["matcher"], tool)) for group in template["hooks"]["PreToolUse"]), 1)
		event = {"turn_id": "turn", "session_id": "session", "hook_event_name": "PreToolUse",
		         "tool_name": "spawn_agent", "tool_input": {"message": "Do work", "task_name": "demo"}}
		self.assertEqual(_run_hook(["agent-brief-hook.py"], event).returncode, 2)
		event["tool_input"]["message"] = "Read docs/hard-rules.md first. Status file: docs/agent-status/demo.md"
		self.assertEqual(_run_hook(["agent-brief-hook.py"], event).returncode, 2)
		event["tool_input"]["message"] += "\nSTOP AFTER: targeted checks and report."
		self.assertEqual(_run_hook(["agent-brief-hook.py"], event).returncode, 0)
		with tempfile.TemporaryDirectory() as state:
			event.update(hook_event_name="PostToolUse", tool_response={"agent_id": "codex-example"})
			r = _run_hook(["master.py", "agent-hook"], event, {"SESSION_MASTER_DIR": state, "MASTER_NO_CAFFEINE": "1"})
			self.assertEqual(r.returncode, 0, r.stderr)
			with open(os.path.join(state, "procs.json")) as f:
				self.assertEqual(json.load(f)[0]["agent_id"], "codex-example")

	def test_codex_patch_checks_all_paths(self):
		"""Check: codex patch checks all paths."""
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
		"""Check: agent brief hook claude."""
		bad = _run_hook(["agent-brief-hook.py"], {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose", "prompt": "Do work"}})
		self.assertEqual(bad.returncode, 2)
		self.assertIn("docs/hard-rules.md", bad.stderr)

		ok = _run_hook(["agent-brief-hook.py"], {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose", "prompt": "Read docs/hard-rules.md first.\nSTOP AFTER: targeted checks."}})
		self.assertEqual(ok.returncode, 0)

	def test_agent_brief_hook_antigravity(self):
		"""Check: agent brief hook antigravity."""
		bad = _run_hook(["agent-brief-hook.py"], {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Coder", "Prompt": "Do work"}}})
		self.assertEqual(bad.returncode, 0)
		out = json.loads(bad.stdout)
		self.assertEqual(out["decision"], "deny")
		self.assertIn("docs/hard-rules.md", out["reason"])

		ok = _run_hook(["agent-brief-hook.py"], {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "Coder", "Prompt": "Read docs/hard-rules.md first.\nSTOP AFTER: targeted checks."}}})
		self.assertEqual(ok.returncode, 0)
		self.assertEqual(json.loads(ok.stdout)["decision"], "allow")

		exempt = _run_hook(["agent-brief-hook.py"], {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Scout", "Prompt": "Explore"}}})
		self.assertEqual(exempt.returncode, 0)
		self.assertEqual(json.loads(exempt.stdout)["decision"], "allow")

	def test_master_hook_antigravity_edit_allow(self):
		"""Check: master hook antigravity edit allow."""
		res = _run_hook(["master.py", "hook"], {"toolCall": {"name": "edit_file", "args": {"Path": "README.md"}}})
		self.assertEqual(res.returncode, 0)
		self.assertEqual(json.loads(res.stdout)["decision"], "allow")

	def test_write_gate_hook_antigravity_allow(self):
		"""Check: write gate hook antigravity allow."""
		res = _run_hook(["write-gate-hook.py"], {"toolCall": {"name": "write_file", "args": {"Path": "README.md"}}})
		self.assertEqual(res.returncode, 0)
		self.assertEqual(json.loads(res.stdout)["decision"], "allow")

	def test_gemini_cli_and_codex_normalization(self):
		"""Check: gemini cli and codex normalization."""
		proto_g, norm_g = P.normalize_hook_payload({"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": "ls"}})
		self.assertEqual(proto_g, "gemini-cli")
		self.assertEqual(norm_g["tool_name"], "Bash")
		self.assertEqual(norm_g["tool_input"]["command"], "ls")

		proto_x, norm_x = P.normalize_hook_payload({"provider": "gpt", "tool_name": "apply_patch", "tool_input": {"path": "docs/handover.md"}})
		self.assertEqual(proto_x, "codex")
		self.assertEqual(norm_x["tool_name"], "Edit")
		self.assertEqual(norm_x["tool_input"]["file_path"], "docs/handover.md")


class TestMultiProviderTranscripts(unittest.TestCase):
	"""Transcript format detection, token and context extraction for each provider's transcript layout."""

	def test_codex_alias_reinjects_compaction(self):
		"""The main-context hook reinjects a pending snapshot for an alias-only Codex session."""
		with tempfile.TemporaryDirectory(dir=_ISO) as state:
			transcript = os.path.join(state, "session.jsonl")
			with open(transcript, "w", encoding="utf-8") as f:
				f.write('{}\n')
			snapshot = os.path.join(state, "compact-snapshot.json")
			with open(snapshot, "w", encoding="utf-8") as f:
				json.dump({"session_id": "codex-1", "pending": True, "post_ts": 1, "master": "fixture"}, f)
			res = _run_hook(["main-context-hook.py"], {"codex_session_id": "codex-1", "transcript_path": transcript,
			                                        "hook_event_name": "UserPromptSubmit"},
			                {"SESSION_MASTER_DIR": state, "CLAUDE_MASTER_DIR": state})
			self.assertEqual(res.returncode, 0, res.stderr)
			self.assertIn("SESSION STATE AFTER COMPACTION", res.stdout)
			with open(snapshot, encoding="utf-8") as f:
				self.assertFalse(json.load(f)["pending"])

	def test_antigravity_transcript_parse_and_context(self):
		"""Check: antigravity transcript parse and context."""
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

	def test_codex_rollout_large_records(self):
		"""Native payloads can be skipped before JSON decoding without losing requests, timings or agent links."""
		gpt = P.provider("gpt")
		stamp = "2026-12-10T20:00:01.000Z"
		records = [
			dict(timestamp=stamp, type="session_meta", payload=dict(id="session", model="gpt-5")),
			dict(timestamp=stamp, ordinal=3, type="response_item", payload=dict(type="custom_tool_call_output", output="x"*700000)),
			dict(timestamp=stamp, type="event_msg", payload=dict(type="item_completed", text="y"*300000)),
			dict(timestamp=stamp, type="event_msg", payload=dict(type="task_started")),
			dict(timestamp=stamp, type="event_msg", payload=dict(type="sub_agent_activity", kind="started", agent_thread_id="child")),
			dict(timestamp=stamp, type="response_item", payload=dict(type="function_call", name="spawn_agent", call_id="a", arguments="{}")),
			dict(timestamp=stamp, type="response_item", payload=dict(type="function_call_output", call_id="a", output='{"agent_id":"child"}')),
			dict(timestamp=stamp, type="compacted", payload={}),
			dict(payload=dict(type="token_count", info=dict(last_token_usage=dict(input_tokens=3))), type="event_msg", timestamp=stamp),
		]
		lines = [json.dumps(r, separators=(",", ":")).encode() for r in records]
		with tempfile.TemporaryDirectory() as root:
			path = os.path.join(root, "rollout.jsonl")
			for sep in (b"\n", b"\r\n", b"\r"):
				with open(path, "wb") as out:
					out.write(sep.join(lines))
				with mock.patch.object(json, "loads", wraps=json.loads) as loads:
					events = gpt._parse_codex(path, include_agents=True, include_timing=True)
				self.assertEqual([e["kind"] for e in events], ["session_meta", "session_meta", "task_started",
				                 "agent_started", "tool_use_only", "tool_result", "compaction", "request"])
				self.assertEqual(events[5]["agent_id"], "child")
				self.assertEqual(events[-1]["input"], 3)
				if sep != b"\r":
					self.assertLess(max(len(c.args[0]) for c in loads.call_args_list), 1000)

	def test_codex_transcript_parse_and_context(self):
		"""A Codex transcript is detected, its context counts cached input once and its calls become tool events."""
		with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:00Z", "type": "session_meta", "payload": {"model": "gpt-5"}}) + "\n")
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:01Z", "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 50000, "cached_input_tokens": 45000, "output_tokens": 300, "reasoning_output_tokens": 120, "total_tokens": 50300}}}}) + "\n")
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:02Z", "type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "shell", "arguments": '{"command":"mvn test"}'}}) + "\n")
			f.write(json.dumps({"timestamp": "2026-12-10T20:00:03Z", "type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "BUILD SUCCESS"}}) + "\n")
			path = f.name
		try:
			self.assertEqual(P.detect_transcript_format(path), "codex")
			self.assertEqual(P.last_context_tokens(path), 50000)	# cached is part of input_tokens: counted once
			evs = P.parse_codex_transcript(path)
			self.assertEqual(len(evs), 3)
			self.assertEqual(evs[1]["tool"], "Bash")
			req = evs[0]
			self.assertEqual((req["input"], req["cache_read"], req["cache_creation"], req["output"]), (5000, 45000, 0, 300))
			self.assertEqual(req["input"] + req["cache_read"] + req["output"], 50300)	# == total_tokens
		finally:
			os.unlink(path)

	def test_gemini_cli_transcript_parse_and_context(self):
		"""A Gemini CLI transcript is detected, with cached input split from fresh input and thoughts added to the output."""
		with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
			json.dump({
				"messages": [
					{"type": "user", "content": "hi", "timestamp": "2026-12-10T20:00:00Z"},
					{"type": "gemini", "model": "gemini-2.5-pro", "content": "done", "timestamp": "2026-12-10T20:00:02Z",
					 "tokens": {"input": 20000, "cached": 16000, "output": 200, "thoughts": 50},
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
			req = [e for e in evs if e.get("kind") == "request"][0]
			self.assertEqual((req["input"], req["cache_read"], req["output"]), (4000, 16000, 250))	# input includes cached; thoughts added
		finally:
			os.unlink(path)

	def test_project_match_is_not_a_path_prefix(self):
		"""A transcript naming /x/proj-b does not count as mentioning the project /x/proj."""
		with tempfile.TemporaryDirectory() as d:
			a, b = os.path.join(d, "a.jsonl"), os.path.join(d, "b.jsonl")
			proj, proj_b = os.path.join(d, "proj"), os.path.join(d, "proj-b")
			with open(a, "w", encoding="utf-8") as f:
				f.write(json.dumps({"cwd": proj}) + "\n")
			with open(b, "w", encoding="utf-8") as f:
				f.write(json.dumps({"cwd": proj_b, "file": os.path.join(proj_b, "src", "A.java")}) + "\n")
			self.assertTrue(P._file_mentions_project(a, proj))
			self.assertFalse(P._file_mentions_project(b, proj))
			self.assertTrue(P._file_mentions_project(b, proj_b))

	def test_ollama_host_without_port(self):
		"""Ollama host settings without a port get the default port, and wildcard hosts map to loopback."""
		self.assertEqual(P.ollama_base_url("0.0.0.0"), "http://127.0.0.1:11434")
		self.assertEqual(P.ollama_base_url("http://10.0.0.5"), "http://10.0.0.5:11434")
		self.assertEqual(P.ollama_base_url("https://ollama.example"), "https://ollama.example:443")
		self.assertEqual(P.ollama_base_url("127.0.0.1:8080"), "http://127.0.0.1:8080")
		self.assertEqual(P.ollama_base_url("[::]:11434"), "http://[::1]:11434")

	def test_claude_synthetic_record_does_not_reset_context(self):
		"""An API-error / interrupted turn is a `<synthetic>` assistant record with all-zero usage: the context stays the last real one."""
		with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
			f.write(json.dumps({"type": "assistant", "message": {"model": "claude-x", "role": "assistant", "usage": {
				"input_tokens": 10, "cache_read_input_tokens": 300000, "cache_creation_input_tokens": 990, "output_tokens": 5}}}) + "\n")
			f.write(json.dumps({"type": "assistant", "message": {"model": "<synthetic>", "role": "assistant", "usage": {
				"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0}}}) + "\n")
			path = f.name
		try:
			self.assertEqual(P.last_context_tokens(path), 301000)
		finally:
			os.unlink(path)


class TestAgentModelCheck(unittest.TestCase):
	"""Tests for the model policy check of the agent brief hook."""
	def _ev(self, prompt, **kw):
		"""Build a PreToolUse event for the Agent tool with PROMPT."""
		return {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": dict({"prompt": prompt}, **kw)}

	def test_model_policy(self):
		"""Check: model policy."""
		env = {"SESSION_MASTER_PROVIDER": "claude"}
		base = "Read docs/hard-rules.md first.\nSTOP AFTER: targeted checks.\nMODEL: %s"
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "opus", model="opus"), env)
		self.assertEqual(r.returncode, 2)
		self.assertIn("mid tier", r.stderr)
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "opus (reason: needs deep proof of compat)", model="opus"), env)
		self.assertEqual(r.returncode, 0)
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "sonnet", model="sonnet"), env)
		self.assertEqual(r.returncode, 0)
		self.assertIn("SUB-AGENT MODEL TIERS:", r.stdout)
		self.assertNotIn("permissionDecision", r.stdout)
		self.assertNotIn("inherits", r.stdout)
		r = _run_hook(["agent-brief-hook.py"], self._ev(base % "sonnet"), env)
		self.assertEqual(r.returncode, 0)
		self.assertIn("inherits", r.stdout)
		r = _run_hook(["agent-brief-hook.py"], self._ev("look around", subagent_type="Explore", model="opus"), env)
		self.assertEqual(r.returncode, 0)

	def test_codex_model_policy(self):
		"""Allow the Codex mid model and require a reason for both premium tiers and their shared ID."""
		env = {"SESSION_MASTER_PROVIDER": "gpt"}
		base = "Read docs/hard-rules.md first.\nSTOP AFTER: targeted checks.\nMODEL: "
		event = {"turn_id": "turn", "hook_event_name": "PreToolUse", "tool_name": "spawn_agent"}
		event["tool_input"] = {"message": base + "gpt-6.2-sol", "model": "gpt-6.2-sol"}
		r = _run_hook(["agent-brief-hook.py"], event, env)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("SUB-AGENT MODEL TIERS:", r.stdout)
		self.assertNotIn("permissionDecision", r.stdout)
		for model, tier in (("top", "top"), ("deep", "deep"), ("gpt-6.3-astra", "top")):
			with self.subTest(model=model):
				event["tool_input"] = {"message": base + "gpt-6.3-astra", "model": model}
				r = _run_hook(["agent-brief-hook.py"], event, env)
				self.assertEqual(r.returncode, 2, r.stderr)
				self.assertIn("the %s tier" % tier, r.stderr)
				self.assertIn('mid tier (model "gpt-6.2-sol")', r.stderr)
				event["tool_input"]["message"] += " (reason: verify the storage contract)"
				r = _run_hook(["agent-brief-hook.py"], event, env)
				self.assertEqual(r.returncode, 0, r.stderr)


class TestMasterArgs(unittest.TestCase):
	"""Command-line argument handling of master.py."""

	def test_missing_flag_value_and_t_add_separator(self):
		"""A flag without a value gives a clear error, `t-add` accepts text after `--`, and the checkout's docs/ stays untouched."""
		docs_before = _docs_snapshot()
		with tempfile.TemporaryDirectory() as tmp:
			env = _iso_env({"SESSION_MASTER_DIR": os.path.join(tmp, "state"), "CLAUDE_MASTER_DIR": os.path.join(tmp, "state"),
			                "MASTER_LEDGER_FILE": os.path.join(tmp, "ledger.jsonl"), "MASTER_TASKS_FILE": os.path.join(tmp, "open-tasks.md"),
			                "MASTER_QUESTIONS_FILE": os.path.join(tmp, "open-questions.md")})
			cmd = [sys.executable, "-I", tkit.kit_path("master", folder=KIT_DIR)]
			r = subprocess.run(cmd + ["brief", "job1", "--model"], capture_output=True, text=True, env=env, timeout=15)
			self.assertNotIn("Traceback", r.stderr)
			self.assertIn("missing value for --model", r.stderr)
			r = subprocess.run(cmd + ["t-add", "--title", "x", "--", "-leading dash"], capture_output=True, text=True, env=env, timeout=15)
			self.assertNotIn("usage:", r.stderr + r.stdout)
			self.assertEqual(r.returncode, 0, r.stderr)
			with open(os.path.join(tmp, "ledger.jsonl"), encoding="utf-8") as f:
				self.assertIn("-leading dash", f.read())
		self.assertEqual(_docs_snapshot(), docs_before, "master.py wrote into the checkout's docs/")


if __name__ == "__main__":
	unittest.main()

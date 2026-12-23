#!/usr/bin/env python3
"""Cursor Agent: every Cursor-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import json
import re

from provider_base import Provider


class CursorProvider(Provider):
	"""The Cursor Agent provider."""

	NAME = "cursor"
	SELF_COMPACT_REASON = "not possible: its hooks cannot start a compaction"
	LABEL = "Cursor Agent"
	HOOKS_FILE = ".cursor/hooks.json"
	BINS = ("cursor-agent", "cursor")
	DIRS = ("~/.cursor",)
	ENVS = ("CURSOR_SESSION_ID", "CURSOR_TRACE_ID")
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ("CURSOR_SESSION_ID",)
	TIERS = {"top": "claude-4-sonnet", "mid": "cursor-fast", "light": "cursor-small", "deep": "claude-4-opus"}
	EFFORT_LEVELS = ("low", "medium", "high")
	SKILL_PATH = ".agents/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "Cursor"
	HOOK_TEMPLATE_HOSTS = {"cursor": "cursor"}	# installer --provider names -> this provider
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Interactive multi-file code edits and scoped refactoring."}
	HOOK_DETECT_PRIORITY = 20
	PROTOCOLS = ("cursor",)
	TOOL_ALIASES = {
		"run_terminal_cmd": "Bash",
		"beforeShellExecution": "Bash",
		"afterFileEdit": "Edit",
		"beforeReadFile": "Read",
	}

	def effort_args(self, model, effort):
		"""Select effort through Cursor's parameterized model flag, retaining other overrides."""
		if not effort:
			return []
		name, _, suffix = model.partition("[")
		parts = [part for part in suffix.rstrip("]").split(",") if part and not part.startswith("effort=")]
		return ["--model", name + "[" + ",".join([*parts, "effort=" + effort]) + "]"]

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL, script file stem STEM) is the Cursor agent CLI."""
		if n in ("cursor-agent", "cursor"):
			return True
		return n in ("node", "bun") and any(re.search(r"/cursor-agent([/.]|$)", t) for t in tail)

	def detect_protocol(self, data):
		"""Return "cursor" when the hook payload DATA has the Cursor shape, else None."""
		if "cursor_version" in data or data.get("hook_event_name") in (
			"beforeShellExecution", "beforeReadFile", "afterFileEdit", "beforeSubmitPrompt", "beforeMCPExecution",
		):
			return "cursor"
		return None

	def normalize(self, proto, data, norm):
		"""Fill the Claude-style keys of NORM from the Cursor payload DATA; returns NORM."""
		ev = data.get("hook_event_name") or ""
		raw_tool = data.get("tool_name") or ev
		canon = self.P.canonical_tool_name(raw_tool)
		inp = dict(data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {})
		if data.get("command"):
			inp.setdefault("command", data.get("command"))
		if data.get("file_path"):
			inp.setdefault("file_path", data.get("file_path"))
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		if data.get("prompt"):
			norm.setdefault("prompt", data.get("prompt"))
		return norm

	def emit_context(self, protocol, event_name, text):
		"""A sessionStart answer is read from `additional_context`; other events use the default format. Returns 0."""
		if event_name != "SessionStart":
			return super().emit_context(protocol, event_name, text)
		if text:
			print(json.dumps({"additional_context": text}))
		return 0

	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Answer a PreToolUse hook in the Cursor format; returns the exit code (0)."""
		if denied_reason:
			print(json.dumps({"permission": "deny", "userMessage": denied_reason, "agentMessage": denied_reason}))
		else:
			print(json.dumps({"permission": "allow"}))
		return 0


PROVIDER = CursorProvider()

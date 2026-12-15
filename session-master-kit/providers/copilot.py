#!/usr/bin/env python3
"""GitHub Copilot CLI: every Copilot-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import json
import re

from provider_base import Provider


class CopilotProvider(Provider):
	"""The GitHub Copilot CLI provider."""

	NAME = "copilot"
	LABEL = "GitHub Copilot CLI"
	HOOKS_FILE = ".github/hooks/session-master.json"
	BINS = ("copilot",)
	DIRS = ("~/.copilot", "~/.config/gh-copilot")
	ENVS = ("COPILOT_SESSION_ID", "GITHUB_COPILOT_SESSION_ID")
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	SUBAGENT_CLI = "copilot -p"
	TIERS = {"top": "claude-sonnet-4", "mid": "gpt-5", "light": "gpt-5-mini", "deep": "claude-opus-4"}
	SKILL_PATH = ".github/skills/session-master-handover/SKILL.md"
	SKILL_LABEL = "GitHub Copilot CLI"
	COMPACT_COMMAND = "/compact"
	COMPACT_SETTING = "no setting: Copilot CLI compacts at about 80-95 % of the window"
	HELPER_CLI = {"bins": ("copilot",), "model": "", "model_flag": ["--model"],
	              "argv": ["-p", "{prompt}", "-s", "--no-ask-user", "--no-custom-instructions", "--deny-tool=shell", "--deny-tool=write"]}
	HELPER_PRIORITY = 5
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Quick code completions, repo search, and doc lookups."}
	HOOK_TEMPLATE_HOSTS = {"copilot": "copilot"}	# installer --provider names -> this provider
	HOOK_DETECT_PRIORITY = 40
	PROTOCOLS = ("copilot",)
	TOOL_ALIASES = {"bash": "Bash", "edit": "Edit", "create": "Write", "view": "Read"}
	COMMAND_TOOLS = ("bash",)	# tool names whose arguments hold the shell command
	FILE_TOOLS = ("edit", "create", "view")	# tool names whose arguments hold a file path

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL) is the Copilot CLI."""
		if n == "copilot":
			return True
		if n == "gh" and tail and tail[0] == "copilot":
			return True
		return n in ("node", "bun") and any(re.search(r"/(@github/)?copilot([/.]|$)", t) for t in tail)

	def detect_protocol(self, data):
		"""Return "copilot" when the hook payload DATA has the Copilot shape, else None."""
		if "copilot_version" in data or data.get("hook_event_name") in ("preToolUse", "postToolUse", "sessionStart"):
			return "copilot"
		# Copilot CLI hook payloads are camelCase ({timestamp, cwd, toolName, toolArgs[, toolResult]}, sessionStart/
		# userPromptSubmitted: {timestamp, cwd, source|prompt}, optional sessionId) and carry no event name or version field.
		if "toolName" in data or "toolArgs" in data or "toolResult" in data or (
			"sessionId" in data and "hook_event_name" not in data and "session_id" not in data
		) or ("timestamp" in data and "cwd" in data and ("initialPrompt" in data or "source" in data or "prompt" in data)
		      and "hook_event_name" not in data and "session_id" not in data):
			return "copilot"
		return None

	def normalize_extra(self, data, norm):
		"""Copy the camelCase Copilot payload fields to the Claude-style keys in NORM."""
		if data.get("sessionId") and not data.get("session_id"):
			norm["session_id"] = data.get("sessionId")
		if "toolResult" in data and "tool_response" not in data:
			norm["tool_response"] = data.get("toolResult")
		if data.get("initialPrompt") and not data.get("prompt"):
			norm["prompt"] = data.get("initialPrompt")

	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Answer a PreToolUse hook in the Copilot format; returns the exit code (0)."""
		if denied_reason:
			print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason": denied_reason}))
		else:
			print(json.dumps({"permissionDecision": "allow"}))
		return 0


PROVIDER = CopilotProvider()

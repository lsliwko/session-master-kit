#!/usr/bin/env python3
"""Cline / Roo Code: every Cline-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import re

from provider_base import Provider


class ClineProvider(Provider):
	"""The Cline / Roo Code provider."""

	NAME = "cline"
	SELF_COMPACT_REASON = "not possible: no call found, /compact works only when typed"
	LABEL = "Cline / Roo Code"
	HOOKS_FILE = ".clinerules / VS Code"
	BINS = ("cline", "roo")
	DIRS = ("~/.cline", "~/.roo-code")
	ENVS = ("CLINE_TASK_ID", "ROO_TASK_ID")
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	TIERS = {"top": "claude-sonnet-4", "mid": "deepseek-chat", "light": "claude-haiku-4", "deep": "claude-opus-4"}
	EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh")
	EFFORT_FLAG = "--thinking"
	SKILL_PATH = ".agents/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "Cline / Roo Code"
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Autonomous edit-and-test coding loops."}
	TOOL_ALIASES = {
		"execute_command": "Bash",
		"replace_in_file": "Edit",
		"write_to_file": "Write",
		"new_task": "Agent",
		"search_files": "Grep",
	}
	COMMAND_TOOLS = ("execute_command",)	# tool names whose arguments hold the shell command

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL) is the Cline / Roo Code CLI."""
		if n in ("cline", "roo", "roo-code"):
			return True
		return n in ("node", "bun") and any(re.search(r"/(cline|roo-code)([/.]|$)", t) for t in tail)


PROVIDER = ClineProvider()

#!/usr/bin/env python3
"""Kiro / Amazon Q: every Kiro-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""

from provider_base import Provider


class KiroProvider(Provider):
	"""The Kiro / Amazon Q provider."""

	NAME = "kiro"
	SELF_COMPACT_REASON = "not possible yet: a compact command of its ACP server is undocumented and unproven"
	LABEL = "Kiro / Amazon Q"
	HOOKS_FILE = ".kiro/hooks/"
	BINS = ("kiro", "kiro-cli")	# no bare "q": any executable of that name would mark Kiro available (detect_cmd checks `q chat|agent|translate`)
	DIRS = ("~/.kiro", "~/.aws/amazonq")
	ENVS = ("KIRO_SESSION_ID", "AMAZON_Q_SESSION_ID")
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	TIERS = {"top": "claude-sonnet-4", "mid": "claude-sonnet-4", "light": "claude-haiku-4", "deep": "claude-opus-4"}
	EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
	EFFORT_FLAG = "--effort"
	EFFORT_CLI = "kiro-cli chat"
	SKILL_PATH = ".kiro/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "Kiro / Amazon Q"
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Spec-driven implementation and verification."}
	TOOL_ALIASES = {"execute_bash": "Bash", "fs_write": "Write", "fs_read": "Read"}
	COMMAND_TOOLS = ("execute_bash",)	# tool names whose arguments hold the shell command
	FILE_TOOLS = ("fs_write", "fs_read")	# tool names whose arguments hold a file path

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL) is the Kiro / Amazon Q CLI."""
		if n in ("kiro", "kiro-cli"):
			return True
		return n == "q" and bool(tail) and tail[0] in ("chat", "agent", "translate")


PROVIDER = KiroProvider()

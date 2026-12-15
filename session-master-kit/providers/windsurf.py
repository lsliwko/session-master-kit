#!/usr/bin/env python3
"""Windsurf / Cascade: every Windsurf-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""

from provider_base import Provider


class WindsurfProvider(Provider):
	"""The Windsurf / Cascade provider."""

	NAME = "windsurf"
	LABEL = "Windsurf / Cascade"
	HOOKS_FILE = ".windsurf/hooks.json"
	BINS = ("windsurf",)
	DIRS = ("~/.codeium/windsurf", "~/.windsurf")
	ENVS = ("WINDSURF_SESSION_ID", "CASCADE_SESSION_ID")
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	TIERS = {"top": "swe-1", "mid": "swe-1-lite", "light": "swe-1-mini", "deep": "claude-4-opus"}
	PRICING = {"swe-1": (1.5, 0.15, 1.5, 6.0)}
	SKILL_PATH = ".agents/skills/session-master-handover-windsurf/SKILL.md"
	SKILL_LABEL = "Windsurf / Cascade"
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Scoped code edits and codebase navigation."}
	HOOK_TEMPLATE_HOSTS = {"windsurf": "windsurf"}	# installer --provider names -> this provider
	HOOK_DETECT_PRIORITY = 30
	PROTOCOLS = ("windsurf",)
	TOOL_ALIASES = {
		"pre_run_command": "Bash",
		"pre_write_code": "Edit",
		"post_write_code": "Edit",
	}

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N is the Windsurf / Cascade CLI."""
		return n in ("windsurf", "cascade")

	def detect_protocol(self, data):
		"""Return "windsurf" when the hook payload DATA has the Windsurf shape, else None."""
		return "windsurf" if "agent_action_name" in data else None

	def normalize(self, proto, data, norm):
		"""Fill the Claude-style keys of NORM from the Windsurf payload DATA; returns NORM."""
		ev = data.get("agent_action_name") or ""
		ti = data.get("tool_info") if isinstance(data.get("tool_info"), dict) else {}
		canon = self.P.canonical_tool_name(ev)
		inp = dict(ti)
		if ti.get("command_line"):
			inp.setdefault("command", ti.get("command_line"))
		if ti.get("file_path"):
			inp.setdefault("file_path", ti.get("file_path"))
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = ev
			norm["tool_input"] = inp
		if data.get("trajectory_id"):
			norm.setdefault("session_id", data.get("trajectory_id"))
		return norm


PROVIDER = WindsurfProvider()

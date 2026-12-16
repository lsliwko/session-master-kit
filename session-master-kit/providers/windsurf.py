#!/usr/bin/env python3
"""Windsurf / Cascade: every Windsurf-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""

import json
import os

from provider_base import Provider


class WindsurfProvider(Provider):
	"""The Windsurf / Cascade provider."""

	NAME = "windsurf"
	LABEL = "Devin Desktop"
	HOOKS_FILE = ".windsurf/hooks.json"
	_DESKTOP_BIN = "devin-desktop"
	_DESKTOP_DIRS = ("~/.devin", "~/Library/Application Support/Devin", "~/.config/Devin/User", "$APPDATA/Devin/User")
	_DESKTOP_HOOKS = ".devin/hooks.v1.json"
	BINS = (_DESKTOP_BIN, "windsurf", "surf")
	DIRS = ("~/.codeium/windsurf", "~/.windsurf") + _DESKTOP_DIRS
	ENVS = ("WINDSURF_SESSION_ID", "CASCADE_SESSION_ID")
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	TIERS = {"top": "swe-1", "mid": "swe-1-lite", "light": "swe-1-mini", "deep": "claude-4-opus"}
	PRICING = {"swe-1": (1.5, 0.15, 1.5, 6.0)}
	SKILL_PATH = ".agents/skills/session-master-handover-windsurf/SKILL.md"
	SKILL_LABEL = "Windsurf / Cascade"
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Scoped code edits and codebase navigation."}
	HOOK_TEMPLATE_HOSTS = {"windsurf": "windsurf", _DESKTOP_BIN: "windsurf"}
	HOOK_DETECT_PRIORITY = 30
	PROTOCOLS = ("windsurf", "devin-local")
	TOOL_ALIASES = {
		"pre_run_command": "Bash",
		"pre_write_code": "Edit",
		"post_write_code": "Edit",
	}

	def detect_cmd(self, n, tail, stem):
		"""True for Devin Desktop and legacy Windsurf or Cascade commands."""
		return n in self.BINS or n in ("devin.app", "cascade")

	def host_detected(self, host):
		"""Offer Devin Local hooks when the current desktop app is detected."""
		if host == self._DESKTOP_BIN:
			return self.P.detect_provider_available(self.NAME, bins=(self._DESKTOP_BIN,), dirs=self._DESKTOP_DIRS)
		return super().host_detected(host)

	def hook_file(self, host):
		"""Return the project hook file for Devin Local or Cascade."""
		return self._DESKTOP_HOOKS if host == self._DESKTOP_BIN else self.HOOKS_FILE

	def settings_files(self, project_dir):
		"""Return both project hook files used by the desktop app."""
		return super().settings_files(project_dir) + [os.path.join(project_dir, self._DESKTOP_HOOKS)]

	def detect_protocol(self, data):
		"""Identify Cascade by its event key and Devin Local by its hook environment."""
		if "agent_action_name" in data:
			return "windsurf"
		if "hook_event_name" in data and "prompt_id" in data and os.environ.get("DEVIN_PROJECT_DIR"):
			return "devin-local"

	def normalize(self, proto, data, norm):
		"""Fill the Claude-style keys of NORM from the desktop hook payload."""
		if proto == "devin-local":
			raw_tool = data.get("tool_name")
			tool = {"exec": "Bash", "edit": "Edit", "write": "Write"}.get(raw_tool) if isinstance(raw_tool, str) else None
			if tool:
				norm.update(tool_name=tool, raw_tool_name=raw_tool)
				inp = data.get("tool_input")
				if tool in ("Edit", "Write") and isinstance(inp, dict) and "path" in inp:
					norm["tool_input"] = dict(inp, file_path=inp.get("file_path") or inp["path"])
			return norm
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

	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Use Devin Local's approval format and the common exit code for a denial."""
		if protocol == "devin-local" and not denied_reason and allow_reason:
			print(json.dumps({"decision": "approve", "reason": allow_reason}))
			return 0
		return super().emit_pre_tool(protocol, denied_reason, allow_reason, default_decision)


PROVIDER = WindsurfProvider()

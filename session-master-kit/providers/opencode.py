#!/usr/bin/env python3
"""OpenCode: every OpenCode-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import json
import re
import time

from provider_base import Provider


class OpencodeProvider(Provider):
	"""The OpenCode provider."""

	NAME = "opencode"
	LABEL = "OpenCode"
	HOOKS_FILE = ".opencode/opencode.json"
	BINS = ("opencode",)
	BIN_DIRS = ("$PATH", "$PACKAGES", "~/.opencode/bin")
	DIRS = ("~/.local/share/opencode", "~/.config/opencode")
	ENVS = ("OPENCODE_SESSION_ID",)
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	SUBAGENT_CLI = "opencode run"
	TIERS = {"top": "claude-sonnet-4", "mid": "gpt-5-mini", "light": "gemini-2.5-flash", "deep": "o3"}
	SKILL_PATH = ".opencode/skills/session-master-handover/SKILL.md"
	SKILL_LABEL = "OpenCode"
	COMPACT_COMMAND = "/compact"
	COMPACT_SETTING = "compaction.buffer in opencode.json (share of the window kept free)"
	HELPER_CLI = {"bins": BINS, "dirs": BIN_DIRS, "model": "", "model_flag": ["-m"], "argv": ["run", "{prompt}"], "sub": 1, "free_only": True}
	HELPER_PRIORITY = 1
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Terminal-first code editing and test execution."}
	TOOL_ALIASES = {
		"bash": "Bash",
		"edit": "Edit",
		"write": "Write",
		"read": "Read",
		"glob": "Glob",
		"grep": "Grep",
		"task": "Agent",
	}
	COMMAND_TOOLS = ("bash",)	# tool names whose arguments hold the shell command
	FILE_TOOLS = ("edit", "write", "read")	# tool names whose arguments hold a file path

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL) is OpenCode."""
		if n in ("opencode", "opencode-cli"):
			return True
		return n in ("node", "bun") and any(re.search(r"/opencode(?:-ai)?([/.]|$)", t) for t in tail)

	def is_free_model(self, model):
		"""Return True when MODEL is an OpenCode free model: "opencode/<name>-free" or any name ending ":free"."""
		m = (model or "").strip()
		return bool(m) and ((m.startswith("opencode/") and m.endswith("-free")) or Provider.is_free_model(self, m))

	def selected_model(self):
		"""Only read recent model metadata, never attribute another project's sessions or tokens."""
		import sqlite3
		from contextlib import closing
		from pathlib import Path
		db = Path(self.P.PC.user_data_dir()) / "opencode/opencode.db"
		try:
			if not db.is_file():
				return ""
			with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as conn:
				# OpenCode stores timestamps in milliseconds. Ignore stale and archived selections.
				row = conn.execute("SELECT model FROM session_v2 WHERE time_archived IS NULL AND model IS NOT NULL "
				                   "AND time_updated >= ? ORDER BY time_updated DESC LIMIT 1", (int((time.time()-30*86400)*1000),)).fetchone()
			data = json.loads(row[0]) if row else {}
			if not isinstance(data, dict):
				return ""
			pid, model = data.get("providerID"), data.get("id")
			if all(isinstance(v, str) and re.fullmatch(r"[\w./:@+_-]{1,160}", v) for v in (pid, model)):
				return pid + "/" + model
		except (OSError, sqlite3.Error, ValueError, TypeError):
			pass
		return ""


PROVIDER = OpencodeProvider()

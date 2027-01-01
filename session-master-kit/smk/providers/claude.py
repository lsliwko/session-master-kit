#!/usr/bin/env python3
"""Claude Code: every Claude-specific constant and function of the kit (interface and defaults: Provider in smk/providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import contextlib
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time

from .base import Provider
from smk import project
from smk.base import once, reuse, side_files
from smk.base import identity
from .compact_advice import compact_advice as _compact_advice


def _names_server(entries, name):
	"""True when the MCP server list ENTRIES (allowedMcpServers / deniedMcpServers) has an entry with serverName NAME."""
	return isinstance(entries, list) and any(isinstance(e, dict) and e.get("serverName") == name for e in entries)


def _mcp_server(name):
	"""Return the server part of an MCP tool name `mcp__<server>__<tool>`, else None."""
	parts = name.split("__", 2) if isinstance(name, str) else ()
	return parts[1] if len(parts) == 3 and parts[0] == "mcp" and parts[1] and parts[2] else None


class ClaudeProvider(Provider):
	"""The Claude Code provider."""

	NAME = "claude"
	LABEL = "Claude Code"
	ALIASES = ("claude-code",)
	HOOKS_FILE = ".claude/settings.json"
	BINS = ("claude",)
	LOGIN_COMMAND = "claude auth login"
	DIRS = ("~/.claude",)
	ENVS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_PID", "ANTHROPIC_API_KEY")
	SIGN_IN_ENVS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
	SESSION_ENVS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_PID")	# variables that only a running Claude Code session sets
	SESSION_ID_ENVS = ("CLAUDE_CODE_SESSION_ID",)
	PID_ENVS = ("CLAUDE_SESSION_PID",)
	SERVICE_ENV_DROP = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_SSE_PORT", "AI_AGENT")
	SERVICE_ENV_PREFIXES = ("CLAUDE_CODE_SESSION_", "CLAUDE_CODE_CHILD_", "CLAUDE_CODE_MESSAGING_")
	PROJECT_DIR_ENVS = ("CLAUDE_PROJECT_DIR",)
	MASTER_DIR_ENVS = ("CLAUDE_MASTER_DIR",)
	RAG_DIR_ENVS = ("CLAUDE_RAG_DIR",)
	SUBAGENT_CLI = "claude -p"
	NATIVE_AGENT_LAUNCHES = {"native_fresh": ("Agent", {})}
	EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
	EFFORT_FLAG = "--effort"
	AGENT_STARTUP = "response"
	AGENT_SESSION_KEY = "SESSION"
	AGENT_OUTPUTS = ("claude.stderr.log", "claude-mcp.json", "claude-settings.json", "claude-rules.md")
	AGENT_DEFAULT_MINUTES = None
	AGENT_LEAN_TOOLS = ("Bash", "Read", "Edit", "Write")
	_TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")
	PROJECT_DIRS = (".claude",)
	INSTRUCTION_FILES = ("CLAUDE.md",)
	INSTRUCTION_IMPORTS = True
	TIERS = {"top": "opus", "mid": "sonnet", "light": "haiku", "deep": "fable"}
	# USD per 1M tokens (input, cache_read, 5-minute cache_creation, output), platform.claude.com/docs pricing page of 2026-12-23
	PRICING = {
		"opus": (4.0, 0.20, 5.0, 20.0),
		"fable": (8.0, 0.20, 10.0, 40.0),
		"sonnet": (2.0, 0.10, 2.50, 10.0),
		"haiku": (0.10, 0.01, 0.125, 0.50),
		"opus-5": (5.0, 0.50, 6.25, 25.0),
		"opus-5-5": (4.0, 0.20, 5.0, 20.0),
		"opus-5-6": (4.0, 0.20, 5.0, 20.0),
		"opus-4": (15.0, 1.50, 18.75, 75.0),
		**{"opus-4-" + minor: (15.0, 1.50, 18.75, 75.0) for minor in ("0", "1")},
		**{"opus-4-" + minor: (5.0, 0.50, 6.25, 25.0) for minor in ("5", "6", "7", "8")},
		"fable-5": (10.0, 1.0, 12.50, 50.0),
		"fable-5-1": (10.0, 0.25, 12.50, 50.0),
		"fable-5-2": (8.0, 0.20, 10.0, 40.0),
		"mythos-5": (10.0, 1.0, 12.50, 50.0),
		"mythos-5-1": (10.0, 0.25, 12.50, 50.0),
		"mythos-5-2": (8.0, 0.20, 10.0, 40.0),
		"sonnet-5": (2.0, 0.20, 2.50, 10.0),
		"sonnet-5-5": (2.0, 0.10, 2.50, 10.0),
		"sonnet-5-6": (2.0, 0.10, 2.50, 10.0),
		"sonnet-4": (3.0, 0.30, 3.75, 15.0),
		**{"sonnet-4-" + minor: (3.0, 0.30, 3.75, 15.0) for minor in ("0", "5", "6")},
		"haiku-5-5": (0.10, 0.01, 0.125, 0.50),
		"haiku-4-5": (1.0, 0.10, 1.25, 5.0),
		"3-5-haiku": (0.8, 0.08, 1.0, 4.0),
		"3-5-sonnet": (3.0, 0.30, 3.75, 15.0),
		"3-7-sonnet": (3.0, 0.30, 3.75, 15.0),
	}
	PRICING_1H_WRITE = {key: 2 * rates[0] for key, rates in PRICING.items()}	# 1-hour cache writes: twice the input price (same page)
	# factors on every price of one request (same page): fast mode (only the models named there), US-only inference, Batch API, and
	# Claude Haiku 5.5 prompts over 100,000 tokens (input + cache writes + cache reads)
	_FAST_FACTOR, _US_FACTOR, _BATCH_FACTOR, _LONG_FACTOR = 2.0, 1.1, 0.5, 5.0
	_FAST_MODEL = re.compile(r"(?:fable-5-2|mythos-5-2|opus-5|opus-5-5|opus-5-6)(?!-?\d{1,2}(?!\d))")
	_LONG_MODEL, _LONG_PROMPT = "haiku-5-5", 100000
	KNOWN_MODELS = ["claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
	EXEMPT_AGENT_TYPES = ("web-fetch", "claude-code-guide", "statusline-setup", "Explore")
	MODEL_KEYWORDS = ("claude", "opus", "sonnet", "haiku", "fable")	# infer_provider_from_model
	PREMIUM_KEYWORDS = (("fable", "deep"), ("opus", "top"))	# an unknown model id with these words is premium (premium_tier)
	CHART_LABEL = "Claude Code"
	DEFAULT_RULE = {
		"complexity": "very_high",
		"instructions": "Very suitable for session master (top tier) and coding tasks (mid tier). Most suitable for complex architecture and multi-file refactors.",
		"master_context": 500000,
		"agent_context": 230000,
		"research_context": "max",
	}
	HELPER_PRIORITY = 2
	SKILL_PATH = ".claude/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "Claude Code"
	AGENT_MAIL = "hook"
	AGENT_MAIL_EVENTS = ("PostToolUse", "PostToolUseFailure", "Stop")
	MASTER_WAKE = "background"

	def rejected_tool_calls(self, project):
		"""The rejected calls, read from the transcripts of the project."""
		home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
		base = glob.escape(os.path.join(home, "projects", re.sub(r"[^A-Za-z0-9]", "-", project)))
		rejected = re.compile(r"doesn.t want to proceed")
		for path in glob.glob(os.path.join(base, "*.jsonl")) + glob.glob(os.path.join(base, "*", "subagents", "*.jsonl")):
			uses = {}
			try:
				with open(path, encoding="utf-8", errors="replace") as f:
					lines = f.readlines()
			except OSError:
				continue
			for line in lines:
				if '"tool_use"' not in line and "want to proceed" not in line:
					continue
				try:
					row = json.loads(line)
					content = row["message"]["content"]
				except (ValueError, KeyError, TypeError):
					continue
				for part in content if isinstance(content, list) else []:
					if not isinstance(part, dict):
						continue
					if part.get("type") == "tool_use":
						uses[part.get("id")] = part
					elif part.get("type") == "tool_result" and part.get("is_error") and rejected.search(json.dumps(part.get("content"))):
						use = uses.get(part.get("tool_use_id")) or {}
						yield row.get("timestamp", ""), use.get("name", "?"), use.get("input") or {}

	def agent_mail_args(self, args, box, command):
		"""A settings file of the run; --settings adds its hooks to those of the project and the user."""
		path = os.path.join(str(box), "settings.json")
		run = {"command": command[0], "args": command[1:]} if isinstance(command, list) else {"command": command}
		hooks = {event: [{"hooks": [dict(run, type="command", timeout=10)]}] for event in self.AGENT_MAIL_EVENTS}
		with open(path, "w", encoding="utf-8") as f:
			json.dump({"hooks": hooks}, f, indent="\t")
		return args + ["--settings", path]

	COMPACT_COMMAND = "/compact"
	SELF_COMPACT = "mod"
	SELF_COMPACT_REASON = ""
	SELF_COMPACT_FILES = (("templates/smk-self-compact/compact-on-request", ".claude/skills/compact-on-request",
	                       (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/register.ts", "tests/register.test.ts", "README.md")),)
	MODEL_SWITCH_COMMAND = "/model"

	def self_compaction_problem(self):
		"""The mod makes the call: without the kit's mod in the project's skill folder nothing reads the marker."""
		_, folder, files = self.SELF_COMPACT_FILES[0]
		root = os.path.join(project.current.path, folder)
		reason = "not possible: the self-compaction mod is not installed (%s/%s %s)"
		for rel in files[:3]:	# manifest, hook list, hook
			if not os.path.isfile(os.path.join(root, rel)):
				return reason % (folder, rel, "is missing")
		try:
			with open(os.path.join(root, files[0]), encoding="utf-8") as f:
				ours = '"name": "%s"' % os.path.basename(folder) in f.read()	# the installer's test
		except (OSError, ValueError):
			ours = False
		return "" if ours else reason % (folder, files[0], "is not the kit's")
	COMPACT_SETTING = "top-level autoCompactWindow = <hard + 34000> in .claude/settings.local.json (all models; `context-tune --apply-host`); sub-agents: `claude --autocompact` per run"
	AGENT_COMPACT_FLAG = ("--autocompact", "{window}")
	CONTEXT_END_MARKS = ("prompt is too long", "context_window_exceeded", "model_context_window_exceeded")
	CACHE_TTL_KEYS = {"master": "promptCacheTtl", "agent": "subagentPromptCacheTtl"}
	CACHE_TTL_NOTE = ("settings keys promptCacheTtl (master) and subagentPromptCacheTtl (sub-agents), Claude Code 2.1.242 or later; the variables "
	                  "CLAUDE_CODE_PROMPT_CACHE_TTL, CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL and FORCE_PROMPT_CACHING_5M override them")
	CACHE_LIFETIME_MINUTES = 5

	def cache_lifetime_minutes(self, path=None):
		"""The lifetime the latest cache write of the main session really had (60 or 5); without one, 5."""
		try:
			with open(path, "rb") as f:
				f.seek(max(0, f.seek(0, os.SEEK_END) - 262144))
				lines = f.read().decode("utf-8", "replace").splitlines()
		except (OSError, TypeError):
			return self.CACHE_LIFETIME_MINUTES
		for line in reversed(lines):
			if "ephemeral_" not in line:
				continue
			try:
				row = json.loads(line)
				written = None if row.get("isSidechain") else row["message"]["usage"]["cache_creation"]
				if written and written.get("ephemeral_1h_input_tokens"):
					return 60
				if written and written.get("ephemeral_5m_input_tokens"):
					return 5
			except (ValueError, KeyError, TypeError, AttributeError):
				continue
		return self.CACHE_LIFETIME_MINUTES

	MIN_CONTEXT_LIMIT = 100000	# smallest autoCompactWindow Claude Code accepts, so also the smallest limit
	COMPACT_SETTINGS_FILE = os.path.join(".claude", "settings.local.json")
	MOVES_COMPACT_WINDOW = True
	COMPACT_MARGIN = 33500	# measured: Claude Code compacts about 33.5k tokens below the window (below limits.HOST_MARGIN)
	_COMPACT_MIN_WINDOW = 100000	# smallest autoCompactWindow Claude Code accepts
	MODEL_WINDOWS = {"haiku": 200000, "sonnet": 1000000, "opus": 1000000, "fable": 1000000}
	OUTPUT_STYLE_KEY = "outputStyle"	# settings key of the output style; written to COMPACT_SETTINGS_FILE by `context-tune --apply-claude`
	OUTPUT_STYLE = "Concise"	# built-in Claude Code output style recommended for kit sessions
	OUTPUT_STYLE_NOTE = "applies after /clear or a restart"	# Claude Code reads a style changed in a settings file at session start
	# Built-in MCP servers whose tool definitions and instructions join every session that connects them, and the project-local
	# setting that keeps each one off: a deniedMcpServers entry (Claude in Chrome has no project-level switch of its own) or
	# enableArtifact = false (project and local settings may only turn Artifacts off).
	BUILTIN_MCP_OFF = (("claude-in-chrome", "deniedMcpServers"), ("claude-artifacts", "enableArtifact"))
	BUILTIN_MCP_NOTE = "applies to new sessions"
	HELPER_CLI = {"bins": ("claude",), "model": "haiku", "model_flag": ["--model"],
	              "argv": ["-p", "--no-session-persistence", "--safe-mode", "--tools="]}
	HOOK_TEMPLATE_HOSTS = {"claude": "claude"}	# installer --provider names -> this provider
	HOOK_EXAMPLE = "Claude example: merge %(kit)s/templates/hooks.claude.example.json into %(target)s/.claude/settings.json"
	CONTEXT_CAP_EXAMPLE = "examples/hooks/claude.settings.context-cap.example.json"
	PROTOCOLS = ("claude",)	# the default hook wire format (base.py emit_*; also used by Codex, Windsurf, Kiro and OpenCode)
	PROTOCOL_FEATURES = {"claude": ("agent_model_hints", "precompact")}	# the Agent tool takes a model; PreCompact hooks exist
	TRANSCRIPT_FORMATS = ("claude",)
	EVENT_FORMATS = ("claude",)
	USAGE_LINE_FORMATS = ("claude",)
	SYNTHETIC_MODELS = ("<synthetic>",)	# API error or interrupted turn
	DEFAULT_TRANSCRIPT = True	# the format a transcript with no recognised shape is read as
	SNIFF_PRIORITY = 30
	TRANSCRIPT_DIR_ENVS = ("CLAUDE_TRANSCRIPTS_DIR",)
	TRANSCRIPT_EXCLUSIVE_OVERRIDE = True	# with only this folder override set, session discovery looks at this provider alone
	QUOTA_SOURCE = "claude-telemetry"
	QUOTA_HINT = (
		"Claude Code writes no usage or remaining-allowance figure locally. Candidate sources to investigate: "
		"(1) the status-line command input JSON (settings.json statusLine; recent Claude Code versions pass rate-limit "
		"usage windows for subscription plans), (2) `rate_limit_info` / `apiErrorParams` rows in "
		"~/.claude/projects/*/*.jsonl (written only when a limit is hit; already read by provider_quota "
		"`claude-telemetry`), (3) the `/usage` command output, (4) a plan token budget in session-master.json "
		"(`provider_quotas.budgets.claude.weekly_token_budget`, source `local-budget`)."
	)

	def model_effort_levels(self):
		"""Return known exceptions to the effort levels of the current model families."""
		legacy = ("low", "medium", "high", "max")
		return {"claude-opus-4-6": legacy, "claude-sonnet-4-6": legacy,
		        "claude-haiku-4-5": (), "claude-haiku-4-5-20251001": (),
		        "claude-sonnet-4-5": (), "claude-sonnet-4-5-20250929": (),
		        "claude-opus-4-5": (), "claude-opus-4-5-20251101": ()}

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL, script file stem STEM) is Claude Code."""
		if n == "claude":
			return True
		return n in ("node", "bun") and any(re.search(r"/claude-code/|/claude[/.]|/claude$", t) for t in tail)

	def settings_files(self, project_dir):
		"""Return .claude/settings.json and .claude/settings.local.json of PROJECT_DIR, then the user's settings.json ($CLAUDE_CONFIG_DIR, else ~/.claude)."""
		return [os.path.join(project_dir, ".claude", "settings.json"), os.path.join(project_dir, ".claude", "settings.local.json"),
		        os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "settings.json")]

	def hook_template(self, host):
		"""Return "claude.windows" on Windows (hook commands for cmd.exe), else HOST."""
		return host + ".windows" if self.P.PC.is_windows() else host

	def matches_process(self, cmd):
		"""True when CMD is the claude CLI: executable `claude`, or node/bun with a claude-code script in its first three arguments."""
		n = self.P.PC.exe_base(self.P.PC.exe_name(cmd))
		if n == "claude":
			return True
		return n in ("node", "bun") and any(re.search(r"/claude-code/|/claude[/.]|/claude$", self.P.PC.posix_path(t))
		                                    for t in self.P.PC.cmd_tokens(cmd)[1:4])

	def memory_index(self, project_dir):
		"""Return <config dir>/projects/<PROJECT_DIR, non-alphanumerics as '-'>/memory/MEMORY.md ($CLAUDE_CONFIG_DIR, else ~/.claude)."""
		return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects",
		                    re.sub(r"[^A-Za-z0-9]", "-", project_dir), "memory", "MEMORY.md")

	def session_title(self, pid):
		"""Return the "name" of ~/.claude/sessions/PID.json (the title Claude Code shows), or ""; $SESSION_MASTER_CLAUDE_SESSIONS_DIR overrides the folder."""
		folder = os.environ.get("SESSION_MASTER_CLAUDE_SESSIONS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "sessions")
		try:
			with open(os.path.join(folder, "%s.json" % pid), encoding="utf-8") as f:
				data = json.load(f)
			return str(data.get("name") or "").strip() if isinstance(data, dict) else ""
		except (OSError, ValueError):
			return ""

	def session_activity(self, pid):
		"""Return the "status" ("busy" or "idle") of ~/.claude/sessions/PID.json, or None; $SESSION_MASTER_CLAUDE_SESSIONS_DIR overrides the folder."""
		folder = os.environ.get("SESSION_MASTER_CLAUDE_SESSIONS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "sessions")
		try:
			with open(os.path.join(folder, "%s.json" % pid), encoding="utf-8") as f:
				data = json.load(f)
		except (OSError, ValueError):
			return None
		status = data.get("status") if isinstance(data, dict) else None
		return status if status in ("busy", "idle") else None

	def session_env_extra(self, out, pid):
		"""Add the Claude messaging socket of the process PID to the session metadata dict OUT."""
		sock = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET", "")
		if sock and pid and str(pid) in os.path.basename(sock):
			out["socket"] = sock

	def transcript_dir(self, project_dir):
		"""Return the folder where Claude Code keeps the transcripts of PROJECT_DIR (every non-alphanumeric character of the path becomes '-')."""
		return os.environ.get("CLAUDE_TRANSCRIPTS_DIR") or os.path.join(
			os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"),
			"projects", re.sub(r"[^A-Za-z0-9]", "-", project_dir))

	def request_transcript(self, project_dir, session_id):
		"""Look up the named main transcript directly in the project's Claude transcript folder."""
		path = os.path.join(self.transcript_dir(project_dir), session_id + ".jsonl")
		return (path, "claude") if os.path.isfile(path) and not self.is_agent_transcript(path) else None

	def native_agent_jobs(self, project_dir, now=None):
		"""Read only project sidechains. A pending tool call gives evidence of an unfinished turn."""
		root = self.transcript_dir(os.fspath(project_dir))
		if not os.path.isdir(root):
			return None
		now = time.time() if now is None else now
		files = []
		for folder in self._native_entries(root, directories=True):
			sub = os.path.join(folder, "subagents")
			try:
				real = stat.S_ISDIR(os.lstat(sub).st_mode)	# no link; most sessions have no such folder
			except OSError:
				real = False
			if real:
				files.extend((mt, path, os.path.basename(folder)) for mt, path in self._native_entries(sub) if mt >= now - 86400)
			if len(files) >= 512:
				break
		seen = []
		for modified, path, parent in sorted(files, reverse=True)[:64]:
			aid = self.transcript_agent_id(path)
			if not all(re.fullmatch(r"[\w-]{1,128}", s) for s in (aid, parent)):
				continue
			try:
				with open(path, "rb") as stream:
					first = json.loads(stream.readline(65536))
					if (first.get("isSidechain") is not True or first.get("agentId") != aid
					        or first.get("sessionId") != parent or not os.path.isabs(first["cwd"])
					        or os.path.realpath(first["cwd"]) != os.path.realpath(project_dir)):
						continue
					closed, stamp = self._native_tail(stream, aid, parent, first["cwd"])
				seen.append((aid, parent, closed and min(modified, stamp or modified), max(stamp or 0, modified), self._native_meta(path)))
			except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
				continue
		# Claude Code writes no closing record for a child. The parent transcript holds its task notification.
		silent = {}
		for aid, parent, closed, active, _ in seen:
			if not closed and now - active > 60:
				silent.setdefault(parent, {})[aid] = active
		notices = {}
		for parent, wanted in silent.items():
			notices.update(self._native_notices(os.path.join(root, parent + ".jsonl"), wanted))
		jobs = []
		gone = {}
		for aid, parent, closed, active, meta in seen:
			if parent not in gone:
				gone[parent] = self._native_parent_gone(parent)
			finished = None
			if closed:
				state, finished = "DONE", closed
			elif aid in notices:
				state, finished = "DONE", notices[aid] or active
			elif gone[parent]:
				state, finished = "DONE", active
			else:
				state = "RUNNING" if -5 <= now - active <= 1800 else "UNKNOWN"
			jobs.append(dict(provider=self.NAME, agent_id=aid, parent=parent, state=state, finished_at=finished, active_at=active, **meta))
		return jobs

	def _native_tail(self, stream, aid, parent, cwd):
		"""Return (closed, epoch of the newest message) from the transcript tail; CLOSED is a final assistant record (end_turn)."""
		end = stream.seek(0, 2)
		for size in (262144, 2097152):  # one tool result can fill a whole line
			start = max(0, end - size)
			stream.seek(start)
			lines = stream.read(end - start).split(b"\n")
			if start:
				lines = lines[1:]  # cut at the start of the window
			last = None
			for line in lines:
				if b'"assistant"' not in line and b'"user"' not in line:
					continue
				try:
					row = json.loads(line)
					message = row["message"]
				except (ValueError, KeyError, TypeError):
					continue
				if (row.get("type") not in ("assistant", "user") or row.get("agentId") != aid or row.get("sessionId") != parent
				        or row.get("isSidechain") is not True or row.get("cwd") != cwd or not isinstance(message, dict)):
					continue
				stamp = self.P._iso_to_epoch(row.get("timestamp"))
				if stamp:
					last = (row["type"] == "assistant" and message.get("stop_reason") in ("end_turn", "stop_sequence"), stamp)
			if last:
				return last
		return False, None

	def _native_notices(self, path, wanted, chunk=1048576, limit=33554432):
		"""Return {agent id: epoch of its task notification} for the WANTED ids ({id: last activity epoch}) found in the parent transcript
		PATH. The file is read backwards in chunks, only down to the oldest last activity and at most LIMIT bytes, for each id only the part
		that was not searched for it before; another, shorter or rewritten file is searched from its end again."""
		cache = self.__dict__.setdefault("_notice_cache", {})	# path -> (file, size, time, {id: notice}, {id: searched up to}, last bytes)
		found = {}
		try:
			with open(path, "rb") as stream:
				st = os.fstat(stream.fileno())
				end, identity = st.st_size, (st.st_dev, st.st_ino)
				before, size, changed, known, searched, last = cache.get(path, (None, 0, 0, {}, {}, b""))
				stream.seek(max(0, min(size, end) - len(last)))
				if before != identity or size > end or size == end and changed != st.st_mtime_ns or stream.read(len(last)) != last:
					known, searched = {}, {}
				found.update({k: v for k, v in known.items() if k in wanted})
				todo = set(wanted) - set(found)
				first = min((searched.get(k, 0) for k in todo), default=end)
				pos, tail, done = end, b"", end
				while todo and pos > first and end - pos < limit:
					start = max(first, pos - chunk)
					stream.seek(start)
					data = stream.read(pos - start) + tail
					lines = data.split(b"\n")
					if pos == end:
						done = end - len(lines[-1])  # an unfinished last line is read again next time
						lines = lines[:-1]
					tail = b""
					if start > first:
						tail, lines = lines[0], lines[1:]
					pos = start
					oldest = None
					for line in reversed(lines):
						stamp = re.search(rb'"timestamp":\s*"([^"]{1,40})"', line)
						stamp = self.P._iso_to_epoch(stamp[1].decode("ascii", "replace")) if stamp else None
						oldest = stamp or oldest
						if not re.match(rb'\{"type":\s*"queue-operation",\s*"operation":\s*"enqueue"', line):
							continue
						for note in re.finditer(rb"<task-id>([\w-]{1,128})</task-id>.{0,600}?<status>(\w+)</status>", line, re.S):
							key = note[1].decode("ascii")
							if key in todo and note[2] in (b"completed", b"failed", b"killed", b"stopped"):
								found[key] = stamp
								todo.discard(key)
					left = [wanted[k] for k in todo if searched.get(k, 0) < pos]
					if not left or oldest and oldest < min(left) - 120:
						break
				stream.seek(max(0, end - 256))
				cache.pop(path, None)
				cache[path] = (identity, end, st.st_mtime_ns, {**known, **found}, {**searched, **dict.fromkeys(todo, done)}, stream.read(256))
				for other in list(cache)[:-64]:
					cache.pop(other, None)
		except (OSError, ValueError):
			return found
		return found

	def _native_parent_gone(self, parent):
		"""True when the session record of PARENT names a process that no longer exists; False when unknown or alive."""
		return self.session_alive(parent) is False

	def workflow_dir(self, session_dir):
		"""The folder of the workflow runs below the transcript folder SESSION_DIR."""
		return os.path.join(session_dir, "subagents", "workflows")

	def workflow_usage(self, row):
		"""(message id, model, effort, fresh tokens) of a transcript record of a run's agent, else None."""
		message = row.get("message")
		if row.get("type") != "assistant" or not isinstance(message, dict):
			return None
		usage = message.get("usage")
		if not isinstance(usage, dict) or message.get("model") == "<synthetic>":
			return None
		parts = [usage.get(k) for k in ("input_tokens", "cache_creation_input_tokens", "output_tokens")]
		effort = row.get("effort")
		return (str(message.get("id")), message.get("model"), effort if isinstance(effort, str) else None,
		        sum(n for n in parts if type(n) is int and n > 0))

	def session_alive(self, session_id):
		"""Whether the process of the session record that names SESSION_ID runs; None without such a record."""
		folder = os.environ.get("SESSION_MASTER_CLAUDE_SESSIONS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "sessions")
		try:
			names = [n for n in os.listdir(folder) if n.endswith(".json")]
		except OSError:
			return None
		for name in names:
			try:
				with open(os.path.join(folder, name), encoding="utf-8") as f:
					record = json.load(f)
				if record.get("sessionId") == session_id:
					return self.P.PC.pid_alive(record.get("pid")) is not False
			except (OSError, ValueError, AttributeError):
				continue
		return None

	def _native_meta(self, path):
		"""Return the optional {description, model} of the child's .meta.json (short plain strings only)."""
		try:
			with open(path[:-6] + ".meta.json", encoding="utf-8") as f:
				data = json.load(f)
		except (OSError, ValueError):
			return {}
		if not isinstance(data, dict):
			return {}
		return {k: data[k][:120] for k in ("description", "model") if isinstance(data.get(k), str) and data[k]}

	def discover(self, project_dir):
		"""Return the Claude Code session records of PROJECT_DIR: {provider, sid, main_path, mtime, files: [(path, kind)]}."""
		sessions = []
		cdir = self.transcript_dir(project_dir)
		if os.path.isdir(cdir):
			for p in glob.glob(os.path.join(cdir, "*.jsonl")):
				if not self._own(p, project_dir):
					continue
				sid = os.path.basename(p)[:-6]
				files = [(p, "session")] + self._agent_files(cdir, sid)
				try:
					mt = once.stat(p).st_mtime
				except OSError:
					mt = 0
				sessions.append({"provider": "claude", "sid": sid, "main_path": p, "mtime": mt, "files": files})
		return sessions

	def _own(self, transcript, project_dir):
		"""True when the transcript belongs to PROJECT_DIR: different folders can share one encoded name (`app-b`, `app_b`, `app/b`), so the
		transcript's own working folder decides (no `cwd` in it, or an explicit $CLAUDE_TRANSCRIPTS_DIR: it counts)."""
		if os.environ.get("CLAUDE_TRANSCRIPTS_DIR"):
			return True
		cwd = self.P.transcript_cwd(transcript)
		return not cwd or self.P.cwd_belongs(cwd, project_dir)

	def _agent_files(self, folder, sid):
		"""Return [(path, kind)] of the sub-agent transcripts of the session SID in FOLDER; kind is "agent[:description:model]"."""
		out = []
		sub = os.path.join(folder, sid, "subagents")	# the agents of a workflow run lie one folder per run below it
		for path in sorted(glob.glob(os.path.join(sub, "*.jsonl")) + glob.glob(os.path.join(sub, "workflows", "*", "agent-*.jsonl"))):
			kind = "agent"
			try:
				with open(path[:-6] + ".meta.json", encoding="utf-8") as f:
					meta = json.load(f)
				kind = "agent:" + (meta.get("description") or "")[:40] + ":" + (meta.get("model") or "")
			except Exception:
				pass
			out.append((path, kind))
		return out

	def session_files(self, project_dir, sid):
		"""Return the main transcript <transcript_dir>/SID.jsonl (when it exists) and the transcripts of its sub-agents as [(path, kind)]."""
		folder = self.transcript_dir(project_dir)
		main = os.path.join(folder, sid + ".jsonl")
		if os.path.exists(main) and not self._own(main, project_dir):
			return []
		return ([(main, "session")] if os.path.exists(main) else []) + self._agent_files(folder, sid)

	def _kit_hook_matchers(self, project_dir, event, command):
		"""Return ([matcher, ...], newest settings mtime) of the hooks for EVENT that run the kit command `master.py COMMAND`."""
		matchers, newest = [], 0.0
		for path in self.settings_files(project_dir):
			try:
				with open(path, encoding="utf-8") as f:
					groups = json.load(f)["hooks"][event]
				found = [str(g.get("matcher") or "") for g in groups for h in g.get("hooks") or []
				         if re.search(r"(?:master\.py|hook\.sh|hook\.cmd)[\"']?\s+%s\b" % re.escape(command), str(h.get("command") or ""))]
				if found:
					matchers += found
					newest = max(newest, os.path.getmtime(path))
			except (OSError, ValueError, KeyError, TypeError, AttributeError):
				continue
		return matchers, newest

	def hook_calls_since(self, project_dir, sid, since):
		"""Return the epochs of the typed prompts and of the successful tool calls that match the kit's configured hooks.

		Only the main transcript counts. A settings file changed after SINCE moves SINCE forward: its hooks were not active before. Failed and
		unanswered tool calls (PostToolUse does not run for them), slash commands and notifications are left out.
		"""
		posts, post_at = self._kit_hook_matchers(project_dir, "PostToolUse", "post-hook")
		prompts, prompt_at = self._kit_hook_matchers(project_dir, "UserPromptSubmit", "prompt-hook")
		path = os.path.join(self.transcript_dir(project_dir), sid + ".jsonl") if sid else ""
		if not (posts or prompts) or not os.path.isfile(path):
			return None
		since = max(since, post_at, prompt_at)
		done, out = set(), []	# ids of the tool calls that returned without an error (read newest first, so before their call)
		for r in self.P._records_newest_first(path, self, "claude", 2097152):
			ts = self.P._iso_to_epoch(r.get("timestamp"))
			if ts is None or r.get("isSidechain"):
				continue
			if ts <= since:
				break
			msg = r.get("message") if isinstance(r.get("message"), dict) else {}
			content = msg.get("content")
			if r.get("type") == "user" and isinstance(content, str):
				if prompts and not r.get("isMeta") and content.strip() and content.lstrip()[0] not in "<[/":
					out.append(ts)
				continue
			for b in content if isinstance(content, list) else ():
				if not isinstance(b, dict):
					continue
				if b.get("type") == "tool_result" and not b.get("is_error"):
					done.add(b.get("tool_use_id"))
				elif b.get("type") == "tool_use" and b.get("id") in done and any(self._matcher_hits(m, str(b.get("name") or "")) for m in posts):
					out.append(ts)
		return out[::-1]

	def _matcher_hits(self, matcher, tool):
		"""True when the hook MATCHER of a settings file (empty or "*" = every tool, else a regular expression) selects TOOL."""
		try:
			return matcher in ("", "*") or re.fullmatch(matcher, tool) is not None
		except re.error:
			return False

	def is_agent_transcript(self, path, first=None):
		"""True for a file in a `subagents` folder or a first record with "isSidechain": true."""
		return "subagents" in self.P.PC.posix_path(path).split("/")[:-1] or (isinstance(first, dict) and first.get("isSidechain") is True)

	def agent_message_target(self, entry):
		"""Address the native child by ID. A brief's job name alone need not be a host name."""
		if entry.get("agent_id"):
			return "SendMessage", "to", entry["agent_id"]

	def agent_transcript_path(self, main_path, session_id, agent_id):
		"""Return <folder of MAIN_PATH>/<session id>/subagents/agent-<AGENT_ID>.jsonl when it exists, else ""."""
		name = agent_id if agent_id.startswith("agent-") else "agent-" + agent_id
		path = os.path.join(os.path.dirname(main_path), session_id or os.path.splitext(os.path.basename(main_path))[0], "subagents", name + ".jsonl")
		return path if os.path.exists(path) else ""

	def transcript_agent_id(self, path):
		"""Return ID of a file name agent-ID.jsonl, else ""."""
		stem = os.path.splitext(os.path.basename(path))[0]
		return stem[6:] if stem.startswith("agent-") else ""

	def transcript_read_paths(self, path, agent):
		"""The paths of the Read and Grep calls in a transcript of Claude Code. A sub-agent's own file only (<session>/subagents/agent-ID.jsonl):
		what the session that started it has read does not count."""
		if agent and self.transcript_agent_id(path) != agent:
			path = os.path.join(os.path.splitext(path)[0], "subagents", "agent-%s.jsonl" % agent)
		if not os.path.exists(path):
			return []
		found = []
		with open(path, encoding="utf-8", errors="replace") as stream:
			for line in stream:
				if '"tool_use"' not in line or "docs" not in line:
					continue
				try:
					for block in json.loads(line)["message"]["content"]:
						if block.get("type") == "tool_use" and block.get("name") in ("Read", "Grep"):
							inp = block.get("input") or {}
							found.append(str(inp.get("file_path") or inp.get("path") or ""))
				except (ValueError, KeyError, TypeError, AttributeError):
					continue	# another format or a half-written line
		return found

	def hook_agent_id(self, data):
		"""Return the `agent_id` of a hook payload sent from inside a sub-agent, else ""."""
		aid = data.get("agent_id")
		return aid.strip() if isinstance(aid, str) else ""

	# ---- native auto-compaction (autoCompactWindow) ----

	def applySessionOptimizations(self, project_dir, master):
		"""Preview the project's compaction window, the recommended output style and the built-in MCP servers to switch off."""
		return _compact_advice(self, project_dir, self.LABEL, "autoCompactWindow",
		                      extra=[self._output_style_advice(project_dir), self._builtin_mcp_advice(project_dir)])

	def _builtin_mcp_advice(self, project_dir):
		"""Return the built-in MCP server item of the session advice ({topic, only, warning, lines}), or None when nothing is recommended."""
		path = os.path.join(project_dir, self.COMPACT_SETTINGS_FILE)
		try:
			if self.P.is_home_or_parent(project_dir) or os.path.islink(os.path.dirname(path)) or os.path.islink(path):
				return None
			changes = self.builtin_mcp_changes(project_dir)
		except (OSError, ValueError, TypeError, AttributeError, RecursionError):
			return None
		if not changes:
			return None
		key = self.COMPACT_SETTINGS_FILE.replace(os.sep, "/")
		return {"topic": "built-in MCP servers", "only": "builtin-mcp",
		        "warning": "Switch off the built-in %s MCP servers %s for this project (%s)." % (
		                   self.LABEL, ", ".join(name for name, _ in changes), self.BUILTIN_MCP_NOTE),
		        "lines": ["%s off: %s in %s (%s)" % (name, setting, key, self.BUILTIN_MCP_NOTE) for name, setting in changes]}

	def builtin_mcp_changes(self, project_dir, servers=None):
		"""Return [(server, setting)] for each built-in server of BUILTIN_MCP_OFF (or of SERVERS) that should be switched off in
		PROJECT_DIR's COMPACT_SETTINGS_FILE; SETTING is the change as text.

		A server needs no change when a settings level (project, project local, user) already switches it off. The user's own choice
		is kept: an `allowedMcpServers` entry naming the server, or any `enableArtifact` value for Artifacts. Raises ValueError when a
		settings file exists but is not a JSON object, or when the local `deniedMcpServers` is not a list.
		"""
		docs = [self._settings_doc(p)[1] for p in self.settings_files(project_dir)]
		if not isinstance(docs[1].get("deniedMcpServers", []), list):
			raise ValueError("%s: deniedMcpServers is not a list" % self.COMPACT_SETTINGS_FILE)
		changes = []
		for name, key in self.BUILTIN_MCP_OFF:
			if servers is not None and name not in servers:
				continue
			if any(_names_server(d.get("allowedMcpServers"), name) or _names_server(d.get("deniedMcpServers"), name) for d in docs):
				continue
			if key == "enableArtifact":
				if any("enableArtifact" in d or d.get("disableArtifact") is True for d in docs):
					continue
				changes.append((name, "enableArtifact = false"))
			else:
				changes.append((name, '%s += {"serverName": "%s"}' % (key, name)))
		return changes

	def apply_builtin_mcp(self, project_dir, write_atomic, servers=None, dry_run=False):
		"""Switch off the built-in MCP servers builtin_mcp_changes() recommends (only those in SERVERS when given) in PROJECT_DIR's
		COMPACT_SETTINGS_FILE.

		Keeps every other key and uses the same lock and compare-before-replace as apply_compact_window. Returns the list of
		(server, setting) changes (empty when nothing is recommended). Raises ValueError as builtin_mcp_changes() does.
		"""
		path = os.path.join(project_dir, self.COMPACT_SETTINGS_FILE)
		changes = self.builtin_mcp_changes(project_dir, servers)
		if dry_run or not changes:	# nothing to do: no lock file is created either
			return changes
		with side_files.lock(path):
			for _ in range(5):
				before, doc = self._settings_doc(path)
				changes = self.builtin_mcp_changes(project_dir, servers)
				if not changes:
					return []
				if self.read_only(path):
					raise OSError("%s is read-only; not written" % path)
				for name, _ in changes:
					key = dict(self.BUILTIN_MCP_OFF)[name]
					if key == "enableArtifact":
						doc["enableArtifact"] = False
					else:
						doc.setdefault(key, []).append({"serverName": name})
				os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
				if self._settings_bytes(path) == before:
					write_atomic(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
					return changes
			raise OSError("%s keeps changing; not written" % path)

	def _output_style_advice(self, project_dir):
		"""Return the output style item of the session advice ({topic, warning, line}), or None when nothing is recommended."""
		path = os.path.join(project_dir, self.COMPACT_SETTINGS_FILE)
		try:
			if self.P.is_home_or_parent(project_dir) or os.path.islink(os.path.dirname(path)) or os.path.islink(path):
				return None
			change = self.output_style_change(project_dir)
		except (OSError, ValueError, TypeError, AttributeError, RecursionError):
			return None
		if not change:
			return None
		key = self.COMPACT_SETTINGS_FILE.replace(os.sep, "/")
		return {"topic": "output style", "only": "output-style",
		        "warning": "Set the %s output style to %s (%s)." % (self.LABEL, self.OUTPUT_STYLE, self.OUTPUT_STYLE_NOTE),
		        "line": '%s = "%s" in %s (currently %s; %s)' % (self.OUTPUT_STYLE_KEY, self.OUTPUT_STYLE, key,
		                                                     "unset" if change[0] is None else "default", self.OUTPUT_STYLE_NOTE)}

	def output_style_change(self, project_dir):
		"""Return (old, new) when PROJECT_DIR's COMPACT_SETTINGS_FILE should get `outputStyle` = OUTPUT_STYLE, else None.

		Recommended only while no settings level (project, project local, user) chooses a style other than "default"; any other
		value is the user's choice and is kept. A local, project or user OUTPUT_STYLE that is already in effect needs no change.
		OLD is the local value: None (unset) or the "default" string. Raises ValueError when a settings file exists but is not a
		JSON object.
		"""
		shared, local, user = (self._settings_doc(p)[1].get(self.OUTPUT_STYLE_KEY) for p in self.settings_files(project_dir))
		chosen = [v for v in (local, shared, user) if v is not None and not (isinstance(v, str) and v.lower() == "default")]
		if any(v != self.OUTPUT_STYLE for v in chosen):
			return None
		effective = next((v for v in (local, shared, user) if v is not None), None)
		return None if effective == self.OUTPUT_STYLE else (local, self.OUTPUT_STYLE)

	def apply_output_style(self, project_dir, write_atomic, dry_run=False):
		"""Write `outputStyle` = OUTPUT_STYLE into PROJECT_DIR's COMPACT_SETTINGS_FILE when output_style_change() recommends it.

		Keeps every other key and uses the same lock and compare-before-replace as apply_compact_window. Returns the list of
		(old, new) changes (empty when nothing is recommended). Raises ValueError when a settings file is not a JSON object.
		"""
		path = os.path.join(project_dir, self.COMPACT_SETTINGS_FILE)
		change = self.output_style_change(project_dir)
		if dry_run or not change:	# nothing to do: no lock file is created either
			return [change] if change else []
		with side_files.lock(path):
			for _ in range(5):
				before, doc = self._settings_doc(path)
				change = self.output_style_change(project_dir)
				if not change:
					return []
				if self.read_only(path):
					raise OSError("%s is read-only; not written" % path)
				doc[self.OUTPUT_STYLE_KEY] = self.OUTPUT_STYLE
				os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
				if self._settings_bytes(path) == before:
					write_atomic(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
					return [change]
			raise OSError("%s keeps changing; not written" % path)

	def _settings_doc(self, path):
		"""Return (file bytes, settings object) of the Claude settings file PATH: (None, {}) when it does not exist."""
		raw = self._settings_bytes(path)
		text = raw.decode("utf-8") if raw is not None else ""
		doc = json.loads(text) if text.strip() else {}
		if not isinstance(doc, dict):
			raise ValueError("%s is not a JSON object" % path)
		return raw, doc

	@staticmethod
	def _settings_bytes(path):
		"""Return the bytes of the file PATH, or None when it does not exist."""
		try:
			with open(path, "rb") as f:
				return f.read()
		except FileNotFoundError:
			return None

	def held_compact_window(self, settings_path, model):
		"""Return the top-level `autoCompactWindow` of the Claude settings file SETTINGS_PATH (one value for every MODEL), or None."""
		try:
			with open(settings_path, encoding="utf-8") as f:
				value = json.load(f).get("autoCompactWindow")
			return value if type(value) is int and value > 0 else None
		except (OSError, ValueError, AttributeError):
			return None

	def held_setting(self, settings_path, key):
		"""Return the text value of the top-level KEY of the Claude settings file SETTINGS_PATH, or None."""
		try:
			with open(settings_path, encoding="utf-8") as f:
				value = json.load(f).get(key)
			return value if isinstance(value, str) else None
		except (OSError, ValueError, AttributeError):
			return None

	def apply_compact_window(self, settings_path, window, write_atomic, dry_run=False):
		"""Set the top-level `autoCompactWindow` = WINDOW in SETTINGS_PATH (all models); return [(None, old, new)] or [] when unchanged.

		Every other key stays; leftover `modelSettings.<model>.autoCompactWindow` entries are left alone and named by
		compact_leftovers().
		"""
		return self.apply_setting(settings_path, "autoCompactWindow", int(window), write_atomic, dry_run=dry_run)

	def apply_setting(self, settings_path, key, value, write_atomic, dry_run=False):
		"""Set the top-level KEY = VALUE in SETTINGS_PATH; return [(None, old, VALUE)] or [] when unchanged. Every other key stays."""
		with contextlib.nullcontext() if dry_run else side_files.lock(settings_path):	# a preview writes no lock file
			for _ in range(5):
				before = self._settings_bytes(settings_path)
				doc = json.loads(before.decode("utf-8")) if before and before.strip() else {}
				if not isinstance(doc, dict):
					raise ValueError("%s is not a JSON object" % settings_path)
				old = doc.get(key)
				if old == value:
					return []
				if dry_run:
					return [(None, old, value)]
				if self.read_only(settings_path):	# the rename would replace it all the same
					raise OSError("%s is read-only; not written" % settings_path)
				doc[key] = value
				os.makedirs(os.path.dirname(os.path.abspath(settings_path)), exist_ok=True)
				if self._settings_bytes(settings_path) == before:
					write_atomic(settings_path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
					return [(None, old, value)]
			raise OSError("%s keeps changing; not written" % settings_path)

	def apply_master_window(self, settings_path, hard, config, write_atomic, dry_run=False):
		"""Set the top-level `autoCompactWindow` for the master's HARD limit (host_window)."""
		window = max(self.P.host_window(self.NAME, hard, None, config), self._COMPACT_MIN_WINDOW)
		return self.apply_compact_window(settings_path, window, write_atomic, dry_run=dry_run)

	def compact_leftovers(self, settings_path):
		"""Return the per-model keys `modelSettings.<model>.autoCompactWindow` still set in SETTINGS_PATH (ignored by the kit;
		Claude Code may still prefer them for that model)."""
		try:
			with open(settings_path, encoding="utf-8") as f:
				ms = json.load(f).get("modelSettings") or {}
			return sorted("modelSettings.%s.autoCompactWindow" % k for k, v in ms.items() if isinstance(v, dict) and "autoCompactWindow" in v)
		except (OSError, ValueError, AttributeError):
			return []

	# ---- quota ----

	def quota_native(self, quota, state_dir, config, now, force_refresh=False):
		"""Return (answer, recovered note): the /usage snapshot, else the rate-limit records of the transcripts (no extra error scan)."""
		failure = self._refresh_claude_usage(quota, state_dir, config, now, force_refresh)
		if failure:
			return failure, ""
		probe = self._probe_claude_usage(quota, state_dir=state_dir, config=config, now=now, force_refresh=force_refresh)
		note = ""
		native = (self._probe_claude_native(quota, now=now) if force_refresh else self.quota_offline(quota, now)) if probe is None else None
		if isinstance(native, dict):
			if native.get("remaining_pct") is not None:
				probe = native
			elif native.get("recovered_note"):
				note = native["recovered_note"]
		return probe, note

	log_kind = "claude"

	def log_line(self, reader, raw, line):
		"""Entries of one line of a session of this provider (log search)."""
		h = reader.helpers
		pending = reader.state.setdefault("pending", {})
		# byte tests first: most lines (tool results, pictures, file contents) are never parsed
		if b'"queued_command"' not in raw and b'"assistant"' not in raw and b'"user"' not in raw:
			return
		if (b'"tool_use_id"' in raw and b'"is_error":true' not in raw and b'"is_error": true' not in raw
				and not any(i.encode() in raw for i in pending)):
			return
		if b'"assistant"' in raw and b'"text"' not in raw and b'"Bash"' not in raw and b'"tool_use_id"' not in raw:
			return
		o = h.load(raw)
		t, cwd, ts, entry = o.get("type"), o.get("cwd") or "", o.get("timestamp"), o.get("entrypoint") or ""
		if not reader.env.allowed(cwd):
			reader.state["excluded"] = True
			return
		agent = entry in h.INTERACTIVE_OFF or bool(o.get("isSidechain")) or "/subagents/" in reader.path.replace(os.sep, "/")
		msg = o.get("message") if isinstance(o.get("message"), dict) else {}
		content = msg.get("content")
		if t == "assistant" and isinstance(content, list):
			for b in content:
				if b.get("type") == "tool_use" and b.get("name") == "Bash":
					cmd = str((b.get("input") or {}).get("command") or "")
					ident = str(b.get("id"))
					kept = reader.command(cmd, cwd, ident)
					if kept is not None:
						pending[ident] = [kept, bool(h.TESTCMD.search(cmd))]
					while len(pending) > 20:
						pending.pop(next(iter(pending)))
			text = h.text_of(content)
			if text.strip():
				reader.add("agent" if agent else "master", ts, text, cwd, line)
		elif t == "user":
			results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(content, list) else []
			for b in results:
				cmd, is_test = pending.pop(b.get("tool_use_id"), ["", False])
				out = h.text_of(b.get("content"))
				if b.get("is_error") or (is_test and h.TESTBAD.search(out)):
					reader.failed(ts, cmd, out, cwd, line)
			if results or o.get("isMeta") or o.get("isCompactSummary"):
				return
			text = h.text_of(content)
			m = h.BRIEF.search(text[:400])
			if m:
				reader.take_job(m.group(1), cwd)
				return
			kind = (o.get("origin") or {}).get("kind")
			if not agent and kind in (None, "human") and o.get("promptSource") != "system":
				reader.add("author", ts, h.author_text(text), cwd, line)
		elif t == "attachment":
			a = o.get("attachment") or {}
			if (a.get("type") == "queued_command" and a.get("commandMode") == "prompt" and not a.get("isMeta") and not agent
					and (a.get("origin") or {}).get("kind") in (None, "human")):
				reader.add("author", ts or a.get("timestamp"), h.author_text(h.text_of(a.get("prompt"))), cwd, line)

	def log_sources(self):
		"""Every transcript, those of sub-agents too ($CLAUDE_TRANSCRIPTS_DIR or <config dir>/projects)."""
		folder = os.path.expanduser(os.environ.get("CLAUDE_TRANSCRIPTS_DIR")
		                            or os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude", "projects"))
		return [(p, "claude") for p in glob.glob(os.path.join(glob.escape(folder), "**", "*.jsonl"), recursive=True)]

	def rate_limit_paths(self, now):
		"""Return every Claude Code transcript (~/.claude/projects/*/*.jsonl; $CLAUDE_CONFIG_DIR overrides ~/.claude)."""
		home = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
		return glob.glob(os.path.join(home, "projects", "*", "*.jsonl"))

	def quota_error(self, record):
		"""Return the text of an "isApiErrorMessage" record, "" for an assistant message with usage, else the shared answer."""
		msg = record.get("message")
		if record.get("isApiErrorMessage") is True:
			return (json.dumps(msg) if isinstance(msg, (dict, list)) else str(msg or "")) or None
		if record.get("type") == "assistant" and isinstance(msg, dict) and msg.get("usage"):
			return ""
		return Provider.quota_error(self, record)

	def quota_offline(self, quota, now):
		"""Return the rate-limit records of the Claude Code transcripts (no CLI, no network). A long-running reader (within
		reuse.on) keeps the answer 30 s: finding the newest transcripts asks the file system for every one of them."""
		home = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
		return reuse.kept(("claude-native-quota", home), None, lambda: self._probe_claude_native(quota, now=now), max_age=30)

	def _map_claude_rate_limit_window(self, rl_type, text=""):
		"""Map a Claude rate-limit type or message to a window name (weekly, 5h, daily, monthly)."""
		rt = str(rl_type or "").strip().lower()
		if "seven_day" in rt or "week" in rt:
			return "weekly"
		if "five_hour" in rt or "5h" in rt:
			return "5h"
		if "one_day" in rt or "daily" in rt or "24h" in rt:
			return "daily"
		if "month" in rt or "thirty_day" in rt:
			return "monthly"
		tl = str(text or "").lower()
		if "weekly" in tl:
			return "weekly"
		if "5-hour" in tl or "5 hour" in tl:
			return "5h"
		if "daily" in tl:
			return "daily"
		return "limit"

	def _extract_claude_message_text(self, msg):
		"""Plain text of a Claude message: a string, or the joined text parts of a content list."""
		if isinstance(msg, str):
			return msg.strip()
		if not isinstance(msg, dict):
			return ""
		content = msg.get("content")
		if isinstance(content, str):
			return content.strip()
		if isinstance(content, list):
			parts = []
			for blk in content:
				if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
					parts.append(str(blk["text"]).strip())
				elif isinstance(blk, str) and blk.strip():
					parts.append(blk.strip())
			return " ".join(parts).strip()
		return ""

	def _probe_claude_native(self, quota, now=None, lookback_seconds=7 * 86400):
		"""Inspect recent Claude Code transcripts (up to 7d) for structured rate_limit_info and resetsAt."""
		now_ts = time.time() if now is None else float(now)
		claude_home = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
		candidates = glob.glob(os.path.join(claude_home, "projects", "*", "*.jsonl"))
		if not candidates:
			return None
		cut = now_ts - float(lookback_seconds)
		recent = []
		for fp in candidates:
			try:
				mt = once.stat(fp).st_mtime
				if mt >= cut:
					recent.append((mt, fp))
			except OSError:
				pass
		if not recent:
			return None
		recent.sort(reverse=True)

		latest_ok_ts = None
		latest_err = None
		for mt, fp in recent[:10]:
			try:
				size = os.path.getsize(fp)
				with open(fp, "rb") as f:
					if size > 131072:
						f.seek(size - 131072)
						f.readline()
					lines = f.read().decode("utf-8", errors="ignore").splitlines()
			except Exception:
				continue
			for line in lines:
				if not line or line[0] != "{":
					continue
				try:
					d = json.loads(line)
				except Exception:
					continue
				if not isinstance(d, dict):
					continue
				ts = quota._parse_iso_epoch(d.get("timestamp"))
				ts_known = ts is not None
				if ts is None:
					ts = mt	# ordering only: the file time is no proof of when the limit was hit
				msg = d.get("message") if isinstance(d.get("message"), dict) else {}
				api_params = d.get("apiErrorParams") if isinstance(d.get("apiErrorParams"), dict) else {}
				rli = api_params.get("rate_limit_info") if isinstance(api_params.get("rate_limit_info"), dict) else None

				is_rl_err = False
				if isinstance(rli, dict) and str(rli.get("status") or "").lower() == "rejected":
					is_rl_err = True
				elif d.get("error") == "rate_limit" or d.get("apiError") == "usage_limit_reached":
					is_rl_err = True
				elif d.get("isApiErrorMessage") is True or d.get("type") in ("error", "api_error", "rate_limit"):
					err_txt = self._extract_claude_message_text(msg) or json.dumps(d.get("error") or d.get("message") or "")
					if any(pat.search(err_txt) for pat in quota._RATE_LIMIT_PATTERNS):
						is_rl_err = True

				if is_rl_err:
					resets_ep = quota._parse_iso_epoch((rli or {}).get("resetsAt") or (rli or {}).get("resets_at"))
					rl_type = str((rli or {}).get("rateLimitType") or (rli or {}).get("rate_limit_type") or "").strip()
					plan_line = str(api_params.get("plan_limit_line") or "").strip()
					msg_txt = self._extract_claude_message_text(msg)
					detail = (plan_line or msg_txt or "Claude Code usage limit reached")[:180]
					win = self._map_claude_rate_limit_window(rl_type, detail)
					if latest_err is None or ts >= latest_err["ts"]:
						latest_err = {
							"ts": ts,
							"ts_known": ts_known,
							"resets_epoch": resets_ep,
							"rate_limit_type": rl_type,
							"window": win,
							"detail": detail,
						}
					continue

				# Genuine non-synthetic assistant completion marks quota recovery
				if d.get("type") == "assistant" and d.get("isApiErrorMessage") is not True and msg.get("model") != "<synthetic>":
					usage = msg.get("usage")
					if isinstance(usage, dict):
						try:
							tok_sum = (
								int(usage.get("input_tokens") or 0)
								+ int(usage.get("output_tokens") or 0)
								+ int(usage.get("cache_read_input_tokens") or 0)
								+ int(usage.get("cache_creation_input_tokens") or 0)
							)
						except (TypeError, ValueError, OverflowError):	# a damaged count proves nothing
							continue
						if tok_sum > 0 and (latest_ok_ts is None or ts > latest_ok_ts):
							latest_ok_ts = ts

		if latest_err is None:
			return None

		recovered = (latest_ok_ts is not None) and (latest_ok_ts > latest_err["ts"])
		resets_ep = latest_err["resets_epoch"]
		active = (not recovered) and (
			(resets_ep is not None and resets_ep > now_ts)
			or (resets_ep is None and latest_err["ts_known"] and (now_ts - latest_err["ts"]) <= 3600.0)
		)
		if active:
			resets_str = quota._fmt_epoch_iso(resets_ep) if resets_ep else ""
			win = latest_err["window"]
			return {
				"remaining_pct": 0.0,
				"window": win,
				"resets_at": resets_str,
				"source": "claude-telemetry",
				"plan": "",
				"windows": [{
					"slot": latest_err["rate_limit_type"] or win,
					"window": win,
					"used_pct": 100.0,
					"remaining_pct": 0.0,
					"resets_at": resets_str,
				}],
				"detail": latest_err["detail"],
			}
		if resets_ep is None and not latest_err["ts_known"]:
			return None	# neither a reset nor a hit time was recorded: no time to report
		ref_ep = resets_ep or latest_err["ts"]
		if (now_ts - latest_err["ts"]) <= 86400.0:
			ref_str = quota._fmt_epoch_iso(ref_ep)
			return {
				"recovered_note": f"Last limit reset {ref_str} (active)",
				"last_reset_at": ref_str,
			}
		return None

	_CLAUDE_USAGE_WINDOWS = (
		("five_hour", "5h"),
		("seven_day", "weekly"),
	)

	# one `/usage` line: "Current week (all models): 22% used · day 2 of 7 · resets Dec 21 at 2am (Europe/London)"
	_USAGE_LINE = re.compile(r"^Current (session|week \(all models\)):\s*(\d+(?:\.\d+)?)% used(?:.*?\bresets ([^\n]+))?", re.M)
	_USAGE_RESET = re.compile(r"(?:([A-Z][a-z]{2}) (\d{1,2})(?:,? at|,) )?(\d{1,2})(?::(\d\d))?\s*([ap]m)")
	_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

	def _usage_reset_epoch(self, text, now):
		"""Epoch of a `/usage` reset time (no year: "Dec 21 at 2am", "3:59pm"), the next one after NOW; 0.0 when not readable.

		The time is read in the zone the text names ("(Europe/London)"), else in local time; a named zone that cannot be loaded gives 0.0."""
		m = self._USAGE_RESET.search(text or "")
		if not m or (m.group(1) and m.group(1) not in self._MONTHS):
			return 0.0
		hour, minute = int(m.group(3)) % 12 + (12 if m.group(5) == "pm" else 0), int(m.group(4) or 0)
		zone = re.search(r"\(([^)\n]+)\)", text)
		if zone:
			try:
				import datetime
				from zoneinfo import ZoneInfo
				tz = ZoneInfo(zone.group(1).strip())
				today = datetime.datetime.fromtimestamp(now, tz)
				for step in (0, 1):
					if m.group(1):
						day = datetime.date(today.year + step, self._MONTHS.index(m.group(1)) + 1, int(m.group(2)))
					else:
						day = today.date() + datetime.timedelta(days=step)
					epoch = datetime.datetime.combine(day, datetime.time(hour, minute), tzinfo=tz).timestamp()
					if epoch > now:
						return epoch
			except Exception:	# zone data missing, unknown zone or impossible date: local time would give a wrong value
				pass
			return 0.0
		t = time.localtime(now)
		for step in (0, 1):
			if m.group(1):
				day = (t.tm_year + step, self._MONTHS.index(m.group(1)) + 1, int(m.group(2)))
			else:
				day = (t.tm_year, t.tm_mon, t.tm_mday + step)
			epoch = time.mktime(day + (hour, minute, 0, 0, 0, -1))
			if epoch > now:
				return epoch
		return 0.0

	def _parse_usage_text(self, text, now):
		"""Return the plan windows (same form as statusline.py saves) of the `/usage` text."""
		slots = {"session": "five_hour", "week (all models)": "seven_day"}
		return [{"slot": slots[name], "used_pct": float(used), "resets_at": self._usage_reset_epoch(reset, now)}
		        for name, used, reset in self._USAGE_LINE.findall(text or "")]

	def _refresh_claude_usage(self, quota, state_dir, config, now, force_refresh=False):
		"""Update claude-statusline.json from `claude -p /usage` (no model request) when it is missing or old.

		Claude Code draws no status line in headless mode (`claude -p`, IDE plugins), so statusline.py never runs there. At most one
		call per provider_quotas.claude_usage_ttl_seconds (default 300, also after a failed call); never in cache-only mode."""
		cli = shutil.which("claude")
		if not state_dir or not cli or quota.cache_only():
			return
		path = os.path.join(state_dir, "claude-statusline.json")
		try:
			with open(path, encoding="utf-8") as f:
				doc = json.load(f)
			last = max(float(doc.get("fetched_at") or 0.0), float(doc.get("checked_at") or 0.0))
		except Exception:
			doc, last = {}, 0.0
		pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
		try:
			ttl = float((pq_cfg or {}).get("claude_usage_ttl_seconds", 300))
		except (AttributeError, TypeError, ValueError):
			ttl = 300.0
		if not force_refresh and 0.0 <= now - last < ttl:
			return
		windows = []
		failure = None
		try:
			os.makedirs(state_dir, exist_ok=True)
			argv = [cli, "-p", "/usage", "--output-format", "json", "--no-session-persistence", "--safe-mode"]
			proc = quota.PC.run_shell_capture(argv, 60, cwd=state_dir)	# about 10 s of processor time: a busy machine needs far longer
			if quota._auth_error(getattr(proc, "stderr", ""), proc.stdout):
				failure = self.login_required("claude-usage")
				doc = {}
			else:
				windows = self._parse_usage_text(json.loads(proc.stdout).get("result"), now)
		except Exception:
			pass
		try:	# statusline.py may have saved a newer reading meanwhile
			with open(path, encoding="utf-8") as f:
				newer = json.load(f)
			if float(newer.get("fetched_at") or 0.0) > max(now, last):
				doc, windows = newer, []
		except Exception:
			pass
		if windows:
			doc = {"fetched_at": now, "source": "claude-usage", "windows": windows}
		else:
			doc = dict(doc if isinstance(doc, dict) else {}, checked_at=now)
		try:
			self.P.write_atomic(path, json.dumps(doc))
		except OSError:
			pass
		return failure

	def _probe_claude_usage(self, quota, state_dir=None, config=None, now=None, force_refresh=False):
		"""Read the Claude plan windows (5h/weekly used %, reset) from <state dir>/claude-statusline.json (statusline.py or _refresh_claude_usage).

		Windows whose reset time has passed are dropped; a file older than provider_quotas.claude_statusline_stale_hours (default 6)
		is marked stale in `detail`. Returns None when the file is missing, unreadable or has no live window."""
		if not state_dir:
			return None
		now_ts = time.time() if now is None else float(now)
		try:
			with open(os.path.join(state_dir, "claude-statusline.json"), encoding="utf-8") as f:
				doc = json.load(f)
		except Exception:
			return None
		if not isinstance(doc, dict) or not isinstance(doc.get("windows"), list):
			return None
		pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
		stale_h = 6.0
		if isinstance(pq_cfg, dict) and pq_cfg.get("claude_statusline_stale_hours") is not None:
			try:
				stale_h = max(0.0, float(pq_cfg["claude_statusline_stale_hours"]))
			except (TypeError, ValueError):
				stale_h = 6.0
		labels = dict(self._CLAUDE_USAGE_WINDOWS)
		windows = []
		for blk in doc["windows"]:
			if not isinstance(blk, dict) or blk.get("slot") not in labels:
				continue
			try:
				used = round(max(0.0, min(100.0, float(blk.get("used_pct")))), 1)
			except (TypeError, ValueError):
				continue
			try:
				reset_ep = float(blk.get("resets_at") or 0.0)
			except (TypeError, ValueError):
				reset_ep = 0.0
			if not 0.0 < reset_ep < 1e11:	# nan, inf, negative or absurd: no reset time known, none invented
				reset_ep = 0.0
			if reset_ep and reset_ep <= now_ts:
				continue
			windows.append({
				"slot": blk["slot"],
				"window": labels[blk["slot"]],
				"used_pct": used,
				"remaining_pct": round(100.0 - used, 1),
				"resets_at": quota._fmt_epoch_iso(reset_ep) if reset_ep else "",
			})
		if not windows:
			return None
		best = min(windows, key=lambda w: (w["remaining_pct"], 0 if w["window"] == "weekly" else 1))
		detail = "Claude plan · " + " · ".join(f"{w['window']}: {w['used_pct']:.0f}% used ({w['remaining_pct']:.0f}% left)" for w in windows)
		try:
			age = now_ts - float(doc.get("fetched_at") or 0.0)
		except (TypeError, ValueError):
			age = 0.0
		if stale_h and age > stale_h * 3600.0:
			detail += f" (stale: last update {age / 3600.0:.0f} h ago)"
		return {
			"remaining_pct": best["remaining_pct"],
			"window": best["window"],
			"resets_at": best["resets_at"],
			"source": str(doc.get("source") or "claude-statusline"),
			"plan": "",
			"windows": windows,
			"detail": detail,
		}

	# ---- transcripts (Claude JSONL; the format every other format falls back to) ----

	def _usage_real(self, r, u):
		"""False for Claude `<synthetic>` records (API error / interrupted turn) and all-zero usage: they are not a model request."""
		if ((r.get("message") or {}).get("model") or "") == "<synthetic>":
			return False
		return any(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))

	def sniff_record(self, r):
		"""Return "claude" when the transcript record R has a Claude type, else None."""
		if r.get("type") in ("assistant", "user", "system", "progress", "file-history-snapshot"):
			return "claude"
		return None

	def ctx_from_record(self, fmt, r, main_only):
		"""Last-request context tokens from the transcript record R: a 1-tuple, or None to look at the previous record."""
		metadata = self._compact_boundary(r)
		if metadata is not None:
			# a compaction after the last request: older usage records describe the dropped context
			post = metadata.get("postTokens")
			return (int(post) if isinstance(post, (int, float)) else 0,)
		if r.get("type") != "assistant":
			return None
		if main_only and r.get("isSidechain"):
			return None
		u = (r.get("message") or {}).get("usage")
		if u and isinstance(u, dict) and self._usage_real(r, u):	# skip <synthetic> / all-zero records
			return (int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0),)
		return None

	def _compact_boundary(self, record):
		"""Read metadata from a Claude compaction boundary, including older boundaries without metadata."""
		if record.get("type") == "system" and record.get("subtype") == "compact_boundary":
			metadata = record.get("compactMetadata")
			return metadata if isinstance(metadata, dict) else {}
		return None

	def _compaction_boundary_row(self, record):
		"""Extract a boundary's details, or whether its summary row was asked for by the session; no transcript text is retained.

		A boundary gives ("boundary", uuid, sidechain, detail). The summary is its child row and gives ("summary", parent uuid,
		from the plugin compact-on-request)."""
		metadata = self._compact_boundary(record)
		if metadata is not None:
			return "boundary", record.get("uuid"), bool(record.get("isSidechain")), self._compaction_detail(
				record.get("timestamp"), metadata.get("preTokens"), metadata.get("postTokens"),
				metadata.get("trigger"), metadata.get("durationMs"))
		if record.get("type") == "user" and record.get("isCompactSummary") and isinstance(record.get("parentUuid"), str):
			origin = record.get("origin")
			return "summary", record["parentUuid"], (isinstance(origin, dict) and origin.get("kind") == "plugin"
			                                         and origin.get("name") == "compact-on-request")
		return None

	def compaction_events(self, project_dir, session_id, path=None, log_path=None):
		"""List the Claude boundaries of this session, with completed kit hooks as a fallback."""
		folder = self.transcript_dir(project_dir)
		if path:
			path = os.path.join(folder, path)
		else:
			path = self.compaction_transcript((project_dir,), session_id)
		if path:
			rows = self._compaction_records(path, self._compaction_boundary_row)
			if rows is not None:
				is_agent = self.is_agent_transcript(path)
				asked = {row[1]: row[2] for row in rows if row[0] == "summary"}
				events = []
				for row in rows:
					if row[0] == "boundary" and (is_agent or not row[2]):
						event = dict(row[3])
						if event["trigger"] == "manual" and row[1] in asked:
							event["kind"] = "self" if asked[row[1]] else "manual"
						events.append(event)
				return self.mark_self_compactions(events, log_path, session_id)
		return super().compaction_events(project_dir, session_id, log_path=log_path)

	def compaction_transcript(self, project_dirs, session_id):
		"""Look the session up by name in the Claude transcript folder of each project; no transcript is opened but the one found."""
		if session_id and os.path.basename(session_id) == session_id:
			for project_dir in project_dirs:
				candidate = os.path.join(self.transcript_dir(project_dir), session_id + ".jsonl")
				if os.path.isfile(candidate) and self._own(candidate, project_dir):
					return candidate
		return None

	def mcp_context(self, project_dir, session_id, path=None):
		"""Estimate the MCP part of every request from the session transcript, read with the cached compaction reader.

		Counted: the deferred MCP tool names (`deferred_tools_delta`), the server instructions (`mcp_instructions_delta`) and the
		MCP tool schemas sent in full (the latest `prompt_snapshot.tools`). Schemas fetched later through tool search are not
		counted. A compaction boundary starts names and instructions again because Claude Code announces them anew after it.
		"""
		folder = self.transcript_dir(project_dir)
		if path:
			path = os.path.join(folder, path)
		elif session_id and os.path.basename(session_id) == session_id:
			candidate = os.path.join(folder, session_id + ".jsonl")
			path = candidate if self._own(candidate, project_dir) else None
		rows = self._compaction_records(path, self._mcp_context_row) if path else None
		if not rows:
			return None
		parts = {"names": {}, "instructions": {}, "schemas": {}}
		for kind, added, removed in rows:
			if kind == "reset":
				parts["names"].clear()
				parts["instructions"].clear()
				continue
			if kind == "schemas":
				parts["schemas"].clear()
			parts[kind].update(added)
			for name in removed:
				parts[kind].pop(name, None)
		servers = {}
		for kind, sizes in parts.items():
			for name, chars in sizes.items():
				row = servers.setdefault(name if kind == "instructions" else _mcp_server(name), {"chars": 0, "tools": set()})
				row["chars"] += chars
				if kind != "instructions":
					row["tools"].add(name)
		rows = sorted(({"name": name, "tokens": (row["chars"] + 3) // 4, "tools": len(row["tools"])} for name, row in servers.items()),
		              key=lambda row: (-row["tokens"], row["name"]))
		return {"tokens": sum(row["tokens"] for row in rows), "servers": rows, "estimate": True}

	def _mcp_context_row(self, record):
		"""Reduce a main-transcript record to (kind, {name: characters}, removed names) for mcp_context(), or None."""
		if record.get("isSidechain"):
			return None
		if self._compact_boundary(record) is not None:
			return "reset", {}, ()
		attachment = record.get("attachment") if record.get("type") == "attachment" else None
		kind = attachment.get("type") if isinstance(attachment, dict) else None
		if kind == "deferred_tools_delta":
			lines = [line for line in attachment.get("addedLines") or attachment.get("addedNames") or () if isinstance(line, str)]
			added = {line.split(":", 1)[0]: len(line) + 1 for line in lines if _mcp_server(line.split(":", 1)[0])}
			return "names", added, tuple(n for n in attachment.get("removedNames") or () if isinstance(n, str))
		if kind == "mcp_instructions_delta":
			pairs = zip(attachment.get("addedNames") or (), attachment.get("addedBlocks") or ())
			added = {name: len(block) for name, block in pairs if isinstance(name, str) and isinstance(block, str)}
			return "instructions", added, tuple(n for n in attachment.get("removedNames") or () if isinstance(n, str))
		if kind == "prompt_snapshot" and isinstance(attachment.get("tools"), list):
			tools = [tool for tool in attachment["tools"] if isinstance(tool, dict) and _mcp_server(tool.get("name"))]
			return "schemas", {tool["name"]: len(json.dumps(tool)) for tool in tools}, ()
		return None

	def model_from_record(self, fmt, r, main_only):
		"""Model id of the transcript record R: a 1-tuple, or None to look at the previous record."""
		if r.get("type") == "assistant" and not (main_only and r.get("isSidechain")):
			model = (r.get("message") or {}).get("model") or ""
			if model and model != "<synthetic>":
				return (str(model),)
		return None

	def ts_from_record(self, fmt, r, main_only):
		"""UTC epoch seconds of the model turn of the transcript record R: a 1-tuple, or None to look at the previous record."""
		if r.get("type") != "assistant":
			return None
		if main_only and r.get("isSidechain"):
			return None
		if (r.get("message") or {}).get("usage"):
			return (self.P._iso_to_epoch(r.get("timestamp")),)
		return None

	def text_from_record(self, fmt, r, main_only=False):
		"""Assistant text of the transcript record R: a 1-tuple, or None to look at the previous record."""
		if r.get("type") != "assistant":
			return None
		content = (r.get("message") or {}).get("content")
		if isinstance(content, str):
			return (content,)
		texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
		if any(t.strip() for t in texts):
			return ("\n".join(texts),)
		return None

	def usage_rows(self, fmt, lines):
		"""Yield (message id, timestamp, input, cache creation, output, cache read, model, 1-hour writes, price extra) for assistant usage in LINES.

		Lines without a "usage" key are not parsed; a streamed message repeats its id on every record.
		"""
		for raw in lines:
			if b'"usage"' not in raw:
				continue
			try:
				r = json.loads(raw.decode("utf-8", errors="replace"))
			except ValueError:
				continue
			if not isinstance(r, dict) or r.get("type") != "assistant":
				continue
			m = r.get("message") or {}
			u = m.get("usage") if isinstance(m, dict) else None
			if isinstance(u, dict) and u:
				yield (m.get("id"), r.get("timestamp"), u.get("input_tokens"), u.get("cache_creation_input_tokens"), u.get("output_tokens"),
				       u.get("cache_read_input_tokens"), *self._priced(u, m.get("model")))

	def _priced(self, usage, model):
		"""Return (model, 1-hour writes, price extra) of one request with USAGE.

		The price extra is None at list price, else the [input, cache read, cache write, output, 1-hour write] tokens times (factor - 1):
		priced at list price and added, they give the request's price. A fast request of a model without a fast price gets the model id
		"<model> [fast]", which has no price."""
		hour = self._writes_1h(usage)
		tokens = [usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")]
		name = str(model or "").lower().replace(".", "-")
		factor = 1.0
		if usage.get("speed") == "fast":
			if self._FAST_MODEL.search(name):
				factor *= self._FAST_FACTOR
			else:
				model = "%s [fast]" % model
		if usage.get("inference_geo") == "us":
			factor *= self._US_FACTOR
		if usage.get("service_tier") == "batch":
			factor *= self._BATCH_FACTOR
		if self._LONG_MODEL in name and sum(tokens[:3]) > self._LONG_PROMPT:
			factor *= self._LONG_FACTOR
		extra = [round(t * (factor - 1.0), 2) for t in tokens + [hour]] if factor != 1.0 else None
		return model, hour, extra

	def _writes_1h(self, usage):
		"""The part of cache_creation_input_tokens that USAGE names as 1-hour cache writes."""
		return (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0

	def record_items(self, r):
		"""Return the message parts of an assistant or user record; progress, system and snapshot records have none."""
		rtype = r.get("type")
		if rtype in ("assistant", "user") and isinstance(r.get("message"), dict):
			return self._content_items(rtype, r["message"].get("content"))
		return [] if rtype in ("progress", "system", "file-history-snapshot") else None

	def _result_len(self, content):
		"""Approximate size in characters of a tool result (text length; a fixed cost per image)."""
		if isinstance(content, str):
			return len(content)
		n = 0
		for c in content if isinstance(content, list) else ():
			if isinstance(c, dict):
				if c.get("type") == "text":
					n += len(c.get("text") or "")
				elif c.get("type") == "image":
					n += 6000	# ~1.5k tokens per screenshot, counted as chars*4
				else:
					n += len(json.dumps(c))
		return n

	def parse_events(self, fmt, path, include_timing=False, include_agents=False):
		"""Yield requests, tool calls, tool results and compaction boundaries from Claude JSONL (OSError when unreadable).

		A request counts once per message id. With INCLUDE_TIMING every record first gives a "record" event with its timestamp.
		Arguments that are no object are reported as "?" (also those of a result whose tool call is not in the file).
		"""
		seen, tools = set(), {}	# message ids counted; tool_use id -> (name, arguments, timestamp)
		with open(path, encoding="utf-8", errors="replace") as f:
			for line in f:
				try:
					r = json.loads(line)
				except ValueError:
					continue
				if not isinstance(r, dict):
					continue
				ts, rtype = r.get("timestamp"), r.get("type")
				if include_timing:
					yield {"kind": "record", "ts": ts}
				if self._compact_boundary(r) is not None:
					yield {"kind": "compaction", "ts": ts}
				m = r.get("message") or {}
				if rtype == "assistant":
					mid, u = m.get("id"), m.get("usage")
					if u and mid not in seen and m.get("model") != "<synthetic>":	# the client's own placeholder records are no requests
						seen.add(mid)
						model, hour, extra = self._priced(u, m.get("model") or "")
						yield {"kind": "request", "ts": ts, "model": model, "effort": m.get("effort") or m.get("reasoning_effort") or "",
						       **({"cache_creation_1h": hour} if hour else {}), **({"price_extra": extra} if extra else {}),
						       "input": u.get("input_tokens") or 0, "cache_read": u.get("cache_read_input_tokens") or 0,
						       "cache_creation": u.get("cache_creation_input_tokens") or 0, "output": u.get("output_tokens") or 0}
					for c in m.get("content") or []:
						if isinstance(c, dict) and c.get("type") == "tool_use":
							args = c.get("input") if isinstance(c.get("input"), dict) else "?"
							tools[c.get("id")] = (c.get("name"), args, ts)
							yield {"kind": "tool_use_only", "ts": ts, "tool": c.get("name"), "args": args}
				elif rtype == "user" and isinstance(m.get("content"), list):
					for c in m["content"]:
						if isinstance(c, dict) and c.get("type") == "tool_result":
							name, args, t_use = tools.get(c.get("tool_use_id"), ("?", "?", None))
							yield {"kind": "tool_result", "ts": ts, "t_use": t_use, "tool": name, "args": args, "chars": self._result_len(c.get("content"))}


	# ---- foreground agent jobs: `claude -p --output-format json --verbose`, the array of all messages on stdout ----
	_AGENT_ENV_IDENTITY = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_SESSION_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
	                       "CLAUDE_CODE_SSE_PORT", "AI_AGENT", "SESSION_MASTER_PID", "SESSION_MASTER_SESSION_ID",
	                       "SESSION_MASTER_FENCE_TOKEN", "SESSION_MASTER_PROVIDER")
	_AGENT_ENV_IDENTITY_PREFIXES = ("CLAUDE_CODE_SESSION_", "CLAUDE_CODE_CHILD_", "CLAUDE_CODE_MESSAGING_")
	_AGENT_ENV_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
	_AGENT_EXTRA = {"--add-dir", "--max-turns", "--max-budget-usd", "--append-system-prompt"}

	def agent_command(self, config, root, work, index, report, model=None, effort=None):
		"""Keep the project's settings, hooks and permissions: no permission mode or hook switch is passed. --verbose prints every
		message: without it json holds only the last result, which counts only the part after the session was last woken."""
		args = ["claude", "--output-format", "json", "--verbose", "--add-dir", work, index]
		if model:
			args += ["--model", model]
		return args + self.effort_args(model, effort)

	def agent_resume(self, args, session, effort):
		"""Resume the saved session by ID, independent of the latest session in the directory."""
		return args + ["--resume", session] + self.effort_args(None, effort)

	def agent_extra(self, args, extra):
		"""Allow only extra directories, a turn or budget cap and an appended system prompt; a flag takes the next argument as its value."""
		pending = False
		for arg in extra:
			if pending:
				pending = False
				continue
			flag, sep, value = arg.partition("=")
			if flag not in self._AGENT_EXTRA or (sep and not value):
				raise ValueError(f"unsupported Claude launch option {arg!r}")
			pending = not sep
		if pending:
			raise ValueError("missing Claude launch option value")
		return args + extra

	def _project_mcp(self, root):
		"""Return the mcpServers table of ROOT/.mcp.json ({} without the file)."""
		try:
			with open(os.path.join(root, ".mcp.json"), encoding="utf-8") as src:
				servers = json.load(src).get("mcpServers", {})
		except FileNotFoundError:
			return {}
		except (OSError, ValueError, AttributeError) as exc:
			raise ValueError(f"cannot read {os.path.join(root, '.mcp.json')}: {exc}") from None
		if not isinstance(servers, dict):
			raise ValueError(f"{os.path.join(root, '.mcp.json')}: mcpServers must be an object")
		return servers

	def _checked_servers(self, root, names):
		"""Return {name: definition} for NAMES from ROOT/.mcp.json; an unknown name is an error."""
		known = self._project_mcp(root) if names else {}
		missing = [name for name in names if name not in known]
		if missing:
			raise ValueError(f"MCP server {missing[0]!r} is not in {os.path.join(root, '.mcp.json')}"
			                 + (f" (known: {', '.join(sorted(known))})" if known else ""))
		return {name: known[name] for name in names}

	def agent_start(self, config, root, tools=(), servers=(), full=False):
		"""Start lean by default: no skills, no MCP servers and only the tools in AGENT_LEAN_TOOLS.

		agent_lean_start.claude false in CONFIG keeps the CLI's normal start; a list of tool names replaces AGENT_LEAN_TOOLS.
		TOOLS adds built-in tools and SERVERS adds MCP servers of ROOT/.mcp.json for this job; FULL keeps the normal start.
		"""
		setting = config.get("agent_lean_start", {}) if isinstance(config, dict) else {}
		if not isinstance(setting, dict):
			raise ValueError("agent_lean_start must map provider names to true, false or a list of tool names")
		setting = setting.get(self.NAME, True)
		if setting is True:
			base = list(self.AGENT_LEAN_TOOLS)
		elif setting is False:
			base = None
		elif isinstance(setting, list) and setting and all(isinstance(name, str) and self._TOOL_NAME.match(name) for name in setting):
			base = list(dict.fromkeys(setting))
		else:
			raise ValueError("agent_lean_start.claude must be true, false or a non-empty list of tool names")
		bad = [name for name in tools if not self._TOOL_NAME.match(name)]
		if bad:
			raise ValueError(f"invalid tool name {bad[0]!r}")
		self._checked_servers(root, servers)
		if full or base is None:
			return None
		return {"tools": list(dict.fromkeys(base + list(tools))), "mcp": list(dict.fromkeys(servers))}

	def agent_start_args(self, args, start, root, work):
		"""Add the lean start options of START: skills off, only the named MCP servers (written to claude-mcp.json in WORK) and tools."""
		if not start:
			return args
		servers = self._checked_servers(root, start.get("mcp") or [])
		mcp = '{"mcpServers":{}}'
		if servers:
			mcp = os.path.join(work, self.AGENT_OUTPUTS[1])
			self.P.write_atomic(mcp, json.dumps({"mcpServers": servers}, indent="\t").encode("utf-8"))
		return args + ["--disable-slash-commands", "--strict-mcp-config", "--mcp-config", mcp, "--tools", ",".join(start["tools"])]

	def agent_ground_rules(self):
		return ("- You run in a separate `claude -p` process, not as a native sub-agent: you cannot SendMessage the master. Report\n"
		        "  through the status file of the brief and your final message, which is saved as report.md in your work folder (as final.md when you wrote report.md yourself).\n")

	def agent_project_settings(self, args, root, work, home, rules, servers=()):
		"""Claude Code reads the settings of its start folder: pass the home's settings file instead (with the hooks of an
		earlier --settings of this run, and the permission for the MCP SERVERS of the job) and the project's RULES files."""
		source = os.path.join(home, ".claude", "settings.json")
		try:
			with open(source, encoding="utf-8-sig") as src:
				text = src.read()
		except FileNotFoundError:
			print(f"agent-run: {source} is missing: the job runs without the hooks and permissions of the home", file=sys.stderr)
			return args
		settings = json.loads(text.replace("$CLAUDE_PROJECT_DIR", self.P.PC.posix_path(str(home))))
		if not isinstance(settings, dict):
			raise ValueError(f"{source}: not an object")
		if "--settings" in args:	# one --settings per run: the message hooks move into this file
			at = args.index("--settings")
			with open(args[at + 1], encoding="utf-8") as src:
				for event, groups in json.load(src)["hooks"].items():
					hooks = settings.setdefault("hooks", {})
					hooks[event] = hooks.get(event, []) + groups
			args = args[:at] + args[at + 2:]
		if servers:
			permissions = settings.setdefault("permissions", {})
			permissions["allow"] = permissions.get("allow", []) + [f"mcp__{name}__*" for name in servers]
		path = os.path.join(work, self.AGENT_OUTPUTS[2])
		self.P.write_atomic(path, json.dumps(settings, indent="\t").encode("utf-8"))
		args = args + ["--setting-sources", "user", "--settings", path]
		texts = []
		for name in rules:	# without the project's settings the host does not load its instruction files
			try:
				with open(name, encoding="utf-8-sig", errors="replace") as src:
					texts.append(f"Contents of {name}:\n\n{src.read()}")
			except OSError:
				print(f"agent-run: rules file {name} cannot be read", file=sys.stderr)
		if texts:
			path = os.path.join(work, self.AGENT_OUTPUTS[3])
			self.P.write_atomic(path, "\n\n".join(texts).encode("utf-8"))
			args += ["--append-system-prompt-file", path]
		return args

	AGENT_FIXED_PROMPT = True

	def agent_first_request(self, log):
		"""-> {"written", "read"}: the cache tokens of the first request in the stream LOG of a run, else None."""
		try:
			with open(log, encoding="utf-8", errors="replace") as f:
				for line in f:
					try:
						doc = json.loads(line)
					except ValueError:
						continue
					for row in doc if isinstance(doc, list) else [doc]:	# --verbose: one array of all messages
						try:
							usage = row["message"]["usage"]
							if row.get("type") == "assistant" and not row.get("parent_tool_use_id"):
								return {"written": int(usage.get("cache_creation_input_tokens") or 0),
								        "read": int(usage.get("cache_read_input_tokens") or 0)}
						except (ValueError, KeyError, TypeError, AttributeError):
							continue
		except OSError:
			pass
		return None

	def agent_fixed_prompt(self, args, work, text, excludes):
		"""Put TEXT, the same for every job of a project and kind, into the system prompt, ahead of everything of the job; EXCLUDES:
		instruction files the host must not load (their content is in TEXT). They go into the settings file of the run."""
		path = os.path.join(work, self.AGENT_OUTPUTS[3])
		self.P.write_atomic(path, text.encode("utf-8"))
		args = list(args)
		if "--append-system-prompt-file" not in args:
			args += ["--append-system-prompt-file", path]
		if excludes:
			target = os.path.join(work, self.AGENT_OUTPUTS[2])
			settings = {}
			if "--settings" in args:
				at = args.index("--settings")
				with open(args[at + 1], encoding="utf-8") as src:
					settings = json.load(src)
				args = args[:at] + args[at + 2:]
			settings["claudeMdExcludes"] = settings.get("claudeMdExcludes", []) + excludes
			self.P.write_atomic(target, json.dumps(settings, indent="\t").encode("utf-8"))
			args += ["--settings", target]
		return args

	@staticmethod
	def _saved_line(work, name):
		"""Return the text of the file NAME in WORK ("" without one)."""
		try:
			return (work / name).read_text(encoding="utf-8").strip()
		except (OSError, ValueError):
			return ""

	def agent_recover_launch(self, work):
		"""Read claude-start.json and claude-context-limit of a job that another launcher started in WORK."""
		out = {}
		try:
			start = json.loads(self._saved_line(work, "claude-start.json"))
		except ValueError:
			start = None
		if isinstance(start, dict) and isinstance(start.get("tools"), list) and isinstance(start.get("mcp", []), list):
			out["start"] = start
		tokens = self._saved_line(work, "claude-context-limit")
		if tokens.isdecimal() and int(tokens) > 0:
			out["context_limit"] = int(tokens)
		return out

	def agent_environment(self, env, config):
		"""Return ENV for a child agent: no session identity of the parent, and no API key unless config agent_api_keys.claude is true.
		Command output is cut at BASH_MAX_OUTPUT_LENGTH characters (10000 unless a value is set)."""
		env = {k: v for k, v in env.items() if k not in self._AGENT_ENV_IDENTITY and not k.startswith(self._AGENT_ENV_IDENTITY_PREFIXES)}
		env.setdefault("BASH_MAX_OUTPUT_LENGTH", "10000")
		keys = config.get("agent_api_keys") if isinstance(config, dict) else None
		if not (isinstance(keys, dict) and keys.get(self.NAME) is True):
			env = {k: v for k, v in env.items() if k not in self._AGENT_ENV_KEYS}
		return env

	_CACHE_TTL = "CLAUDE_CODE_PROMPT_CACHE_TTL"
	_CACHE_TTL_OWN = "SMK_PROMPT_CACHE_TTL"	# names the value the kit set, so that a job started by this one does not take it for the user's
	_CACHE_CHOICES = (_CACHE_TTL, "ENABLE_PROMPT_CACHING_1H", "FORCE_PROMPT_CACHING_5M")

	def agent_cache_environment(self, env, length, root, args=()):
		"""A short job asks for the 5 minute prompt cache; a long one keeps the program's default. A lifetime the user chose, in the
		environment or in a settings file (promptCacheTtl or one of the variables under "env"), is never changed. The settings
		files are those the child of ARGS loads: its --settings file, and with --setting-sources user none of the folder ROOT."""
		env = dict(env)
		if env.pop(self._CACHE_TTL_OWN, None) == env.get(self._CACHE_TTL):
			env.pop(self._CACHE_TTL, None)
		if any(env.get(name) for name in self._CACHE_CHOICES) or any(map(self._chooses_cache, self._loaded_settings(args, root))):
			return env, "prompt cache lifetime as the user set it"
		if length != "short":
			return env, "prompt cache lifetime of the program"
		env[self._CACHE_TTL] = env[self._CACHE_TTL_OWN] = "5m"
		return env, "prompt cache 5 minutes"

	def _loaded_settings(self, args, root):
		"""The settings files of a child started with ARGS in ROOT."""
		files = self.settings_files(str(root))
		if "--setting-sources" in args:	# "user": the folder's own files are left out
			files = files[2:]
		return files + [value for flag, value in zip(args, args[1:]) if flag == "--settings"]

	def _chooses_cache(self, path):
		"""True when the settings file PATH chooses a prompt cache lifetime."""
		try:
			with open(path, encoding="utf-8-sig") as f:
				doc = json.load(f)
		except (OSError, ValueError):
			return False
		if not isinstance(doc, dict):
			return False
		env = doc.get("env")
		return "promptCacheTtl" in doc or isinstance(env, dict) and any(name in env for name in self._CACHE_CHOICES)

	@staticmethod
	def _agent_results(lines):
		"""Return the result objects of the log lines, oldest first: the last JSON document is one result or an array of messages
		(--verbose) with one result per part of the run; progress text before it is ignored."""
		text = "".join(lines).strip()
		decoder = json.JSONDecoder()
		doc = None
		for match in re.finditer(r"[\[{]", text):
			try:
				doc, end = decoder.raw_decode(text, match.start())
			except ValueError:
				continue
			if not text[end:].strip():
				break
			doc = None
		results = [m for m in (doc if isinstance(doc, list) else [doc]) if isinstance(m, dict) and m.get("type") == "result"]
		if not results:
			raise ValueError("missing result")
		return results

	@classmethod
	def _agent_result(cls, lines):
		"""Return the last result object of the log lines."""
		doc = cls._agent_results(lines)[-1]
		if doc.get("result") is not None and not isinstance(doc["result"], str):
			raise ValueError("invalid result")
		sid = doc.get("session_id")
		if sid is not None and not identity.normalize_session_id(sid):
			raise ValueError("invalid session ID")
		return doc

	def recover_session(self, work):
		"""Recover the saved session ID from claude-session-id (with claude-model) or from a previous result."""
		sid = self._saved_line(work, "claude-session-id")
		if identity.normalize_session_id(sid):
			return {"agent_id": sid, "observed_model": self._saved_line(work, "claude-model") or None}
		path = work / "claude.log"
		if not path.is_file():
			return {}
		with path.open(encoding="utf-8") as lines:
			doc = self._agent_result(lines)
		return {"agent_id": doc["session_id"]} if doc.get("session_id") else {}

	def agent_tokens(self, lines):
		"""Return input, cache and output tokens of all result objects (each counts only its part of the run), or None without one."""
		try:
			usages = [doc.get("usage") for doc in self._agent_results(lines)]
		except ValueError:
			return None
		usages = [usage for usage in usages if isinstance(usage, dict)]
		if not usages:
			return None
		keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
		return sum(usage[k] for usage in usages for k in keys if isinstance(usage.get(k), int) and usage[k] > 0)

	def run_agent(self, args, root, env, prompt, report, log, status, kind, session, record, deadline, check_quota, stop):
		"""Run one prompt under the shared worker deadline; the final answer goes to REPORT, the JSON result to LOG."""
		message = f"Read the instructions in {prompt} and carry them out."
		if status:
			message += f" The job status file is {status}."
			if not self.P.PC.path_under(self.P.PC.path_key(status), self.P.PC.path_key(str(root))):
				args += ["--add-dir", os.path.dirname(status)]
		# --add-dir takes several values, so the message goes first.
		args = [args[0], "-p", message] + args[1:]
		pc = self.P.PC
		with log.open("ab") as out, (log.parent / self.AGENT_OUTPUTS[0]).open("wb") as err:
			try:
				with pc.owned_process(args, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err) as proc:
					record(worker_pid=proc.pid)
					rc = pc.wait_worker(proc, deadline, stop)
			except subprocess.TimeoutExpired:
				print("claude: time limit reached, worker exited", file=sys.stderr)
				return 124, {}, {"status": "TIMEOUT"}
		try:
			with log.open(encoding="utf-8") as lines:
				doc = self._agent_result(lines)
			sid = doc.get("session_id")
			if session and sid and sid != session:
				raise ValueError("changed session ID")
		except ValueError:
			print("claude: invalid result JSON or session ID", file=sys.stderr)
			return rc or 1, {}, {"status": "BROKEN_JSON"}
		observed = {"agent_id": sid} if sid else {}
		models = doc.get("modelUsage")
		if isinstance(models, dict) and len(models) == 1:
			observed["observed_model"] = next(iter(models))
		if observed:
			record(**observed)
		answer = doc.get("result")
		if answer is not None:
			self.P.write_atomic(str(report), answer.encode("utf-8"))
		if doc.get("is_error") and not rc:
			rc = 1
		if rc == 0 and (not sid or not answer or not answer.strip()):
			print("claude: missing final reply or session ID", file=sys.stderr)
			return 1, observed, {"status": "BROKEN_JSON"}
		return rc, observed, {"status": "FAILED" if rc else "SUCCESS"}


PROVIDER = ClaudeProvider()

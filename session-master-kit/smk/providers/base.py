#!/usr/bin/env python3
"""The provider interface: every AI coding host the kit supports is one `Provider` subclass in smk/providers/<name>.py.

Python 3.8+ standard library only. `Provider` lists every public member a provider has, each with a neutral default, so a
provider file overrides only what differs. Callers never test for a member or a provider name: they ask the registry in
providers/__init__.py (`iter_providers()`, `get_provider(name)`, `canonical_provider(name)`, `protocol_owner(proto)`, ...) and call the
interface.

Adding a provider: write smk/providers/<name>.py with `class XProvider(Provider)` and `PROVIDER = XProvider()`, then add the name
to `PROVIDERS` in smk/providers/registry.py. See INSTRUCTIONS.md "How to add a provider".
"""
from collections import OrderedDict
from contextlib import closing
import datetime
import itertools
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import threading
import time


_COMPACTION_CACHE = OrderedDict()
_COMPACTION_LOCK = threading.Lock()
_USAGE_LOCK = threading.Lock()
_USAGE_SETTLE_NS = 100_000_000	# longer than one step of the file clock


class Provider(object):
	"""Base class of every provider: data members describe the host, methods answer for it; defaults mean "nothing special"."""

	# ---- identity and detection ----
	NAME = ""	# provider id (required): the name in providers.PROVIDERS and in every ledger/config entry
	LABEL = ""	# display name (empty: NAME)
	HOOKS_FILE = ""	# project-relative file the host reads hooks from
	BINS = ()	# executable names that show the host is installed
	BIN_DIRS = ("$PATH",)	# where BINS are looked up, in order (platform_compat.find_program: "$PATH", "$PACKAGES" or a folder)
	DIRS = ()	# home folders that show the host is installed
	ENVS = ()	# environment variables that show the host is installed or configured
	SIGN_IN_ENVS = ()	# secrets the CLI signs in with: its own agents and helper calls keep them
	SESSION_ENVS = ()	# variables only a running session of this host sets
	THREAD_ID_ENV = None	# variable holding the host thread id of a running session, when the host has one
	SESSION_ID_ENVS = ()	# variables that hold the session id
	PID_ENVS = ()	# variables that hold the session process id
	SERVICE_ENV_DROP = ()	# further per-session variables a long-running service must not keep (session_envs, thread id and pids are dropped too)
	SERVICE_ENV_PREFIXES = ()	# name prefixes of per-session variables (messaging sockets, tokens) a service must not keep
	RAG_DIR_ENVS = ()	# older host-specific names of SESSION_MASTER_RAG_DIR (the search index folder)
	PROJECT_DIR_ENVS = ()	# legacy aliases of SESSION_MASTER_PROJECT_DIR
	MASTER_DIR_ENVS = ()	# legacy aliases of SESSION_MASTER_DIR
	SUBAGENT_CLI = ""	# one-shot command that runs a sub-agent ("" = none)
	NATIVE_AGENT_LAUNCHES = {}	# supported launch mode -> (host tool, options)
	LOCAL = False	# a local model server: no account quota, models come from local_models()
	PROJECT_DIRS = ()	# project folders this host keeps (".x"): project markers; skills in <dir>/skills/*/SKILL.md load at start
	INSTRUCTION_FILES = ()	# project files the host loads into every session (counted by start-load)
	INSTRUCTION_IMPORTS = False	# the host also loads the files an instruction file imports with an `@path` line

	# ---- models and prices ----
	TIERS = {}	# tier name (top, mid, light, deep) -> model id
	LOCAL_MODELS = False	# True: the models run on this machine and cost nothing, with or without a PRICING row
	PRICING = {}	# model id substring -> USD per 1M tokens (input, cache_read, cache_creation, output)
	PRICING_1H_WRITE = {}	# the same keys -> USD per 1M tokens of 1-hour cache writes, where they cost more than cache_creation
	KNOWN_MODELS = ()	# model ids offered without a live listing
	EFFORT_LEVELS = ()	# CLI levels when model-specific metadata is unavailable
	EFFORT_FLAG = ""
	EFFORT_CLI = ""	# executable when effort belongs to a different CLI in this provider family
	MODEL_ID_CASE_SENSITIVE = True
	EXEMPT_AGENT_TYPES = ()	# sub-agent types the agent-brief hook lets through without a brief
	MODEL_KEYWORDS = ()	# words of a model id that belong to this provider (claims_model)
	CLAIM_PRIORITY = 50	# order in which providers are asked to claim a model id (lower first)
	PREMIUM_KEYWORDS = ()	# (word, tier) pairs: an unknown model id containing WORD is premium tier TIER
	MODEL_WINDOWS = {}	# model id substring -> context window in tokens
	MODEL_MAX_WINDOWS = {}	# model id substring -> largest window a single run can be given (empty: none above MODEL_WINDOWS)
	LONG_CONTEXT = ()	# (model id substring, input tokens) above which the whole request costs long-context rates
	COMPACT_COMMAND = ""	# command the user types to compact the context ("" = none)
	COMPACT_COMMANDS = {}	# optional protocol-specific overrides
	SELF_COMPACT = ""	# how a session compacts itself without the user: "mod" = a mod inside the host, "hook" = started by the Stop hook,
	# "plugin" / "extension" = a file the installer puts into the host; "" = not possible, see the reason
	SELF_COMPACT_REASON = "not possible yet: the kit has no call that starts a compaction"
	SELF_COMPACT_FILES = ()	# (folder of the kit, folder of the project, files) the installer copies for it
	MODEL_SWITCH_COMMAND = ""	# command the user types to choose a model ("" = generic guidance)
	COMPACT_SETTING = ""	# where the host's own auto-compaction threshold is set ("" = no setting known)
	CACHE_TTL_KEYS = {}	# role (master, agent) -> settings key of the prompt cache lifetime the kit can write
	CACHE_TTL_NOTE = "no setting known"	# how the cache lifetime is set, or why it cannot be
	CACHE_TTL_RECOMMENDED = None	# a fixed recommendation where nothing is measured
	CACHE_LIFETIME_MINUTES = None	# how long an idle session's prompt cache lives (None = not known)

	def prices_on(self, day):
		"""The PRICING rows valid on DAY (YYYY-MM-DD); a provider with dated price changes returns other rows for other days."""
		return self.PRICING

	def cache_lifetime_minutes(self, path=None):
		"""Return the prompt cache lifetime in minutes for the session of transcript PATH, or None when not known."""
		return self.CACHE_LIFETIME_MINUTES
	COMPACT_SETTINGS_FILE = ""	# project-relative settings file apply_master_window() writes by default ("" = the host has no such setting)
	MOVES_COMPACT_WINDOW = False	# True: a saved master limit also moves the window its settings file holds (held_compact_window)
	COMPACT_MARGIN = 0	# tokens below its configured window at which the host compacts on its own
	MIN_CONTEXT_LIMIT = 0	# smallest per-task context limit the host accepts (0 = limits.MIN_CONTEXT_LIMIT)

	# ---- dashboard ----
	CHART_LABEL = ""	# label of this provider's own series in the token chart ("" = counted only under "All providers")
	DEFAULT_RULE = {}	# default routing rule: {"complexity": very_low..very_high, "instructions": text, optional role limits}
	MODEL_LIST_NOTES = {}	# model discovery state ("empty", "unavailable") -> note shown next to the provider's models
	REVIEW_MODELS = ()	# model ids the host records for automatic reviews; such rows count as reviews, not sessions
	SYNTHETIC_MODELS = ()	# model ids the host records for turns that are no model request (API error, interrupted turn)

	# ---- installer ----
	SKILL_PATH = ""	# project-relative path of the handover skill file this host reads
	SKILL_LABEL = ""	# host name shown for that skill
	SKILL_NOTE = ""	# extra installer note about this host's skills
	HOOK_TEMPLATE_HOSTS = {}	# installer --provider host name -> this provider (templates/hooks.<host>.example.json)
	HOOK_EXAMPLE = ""	# installer hint with %(kit)s and %(target)s placeholders
	HOOK_HINT = ""	# installer note shown with the hook hints of all providers
	CONTEXT_CAP_EXAMPLE = ""	# kit file whose hooks add context-cap-hook.py for this host ("" = the host has no context-cap hook)

	# ---- helper LLM backends ----
	HELPER_CLI = {}	# one-shot CLI backend: {"bins", "model", "model_flag", "argv", optional "dirs" (as BIN_DIRS), "sub", "free_only"} ({} = none)
	ALIASES = ()	# other names users write for this provider (helper backends, plugin arguments); providers.canonical_provider()
	OLD_NAMES = {}	# retired name of a program or format -> the one read instead
	HELPER_PRIORITY = None	# position in the default backend order (None = not a default backend)
	HELPER_HTTP = False	# the helper's HTTP backend (local model server API) instead of a CLI
	EMBED_MODEL_SETTING = ""	# dashboard settings key for local search embeddings, if supported

	# ---- hooks ----
	PROTOCOLS = ()	# hook wire formats this provider owns (the first provider's first one is the default format)
	HOOK_DETECT_PRIORITY = 50	# order in which providers are asked to recognise a hook payload (lower first)
	PROTOCOL_FEATURES = {}	# protocol -> features: "agent_model_hints", "precompact", "queued_nudges"
	TOOL_ALIASES = {}	# host tool name -> canonical (Claude-style) tool name
	COMMAND_TOOLS = ()	# host tool names whose arguments hold a shell command
	FILE_TOOLS = ()	# host tool names whose arguments hold a file path

	# ---- transcripts ----
	TRANSCRIPT_FORMATS = ()	# transcript formats this provider writes
	DEFAULT_TRANSCRIPT = False	# the format a transcript with no recognised shape is read as
	SNIFF_PRIORITY = 50	# order in which providers are asked to recognise a transcript (lower first)
	EVENT_FORMATS = ()	# formats parse_events() turns into normalized events
	USAGE_LINE_FORMATS = ()	# formats usage_rows() reads line by line, so a growing transcript is read incrementally
	SESSION_KEY_PREFIX = ""	# transcript file names start with this and end in "-<session id>" ("" = the file name is the session id)
	TRANSCRIPT_DIR_ENVS = ()	# variables that override the transcript folder
	TRANSCRIPT_EXCLUSIVE_OVERRIDE = False	# with only this provider's override set, discovery looks at this provider alone

	# ---- quota ----
	LOGIN_COMMAND = ""	# interactive sign-in command for a rejected account probe
	QUOTA_SOURCE = ""	# source label of a quota answer that only carries a recovered note
	QUOTA_HINT = ""	# self-test advice where to find this host's remaining allowance ("" = the generic advice)
	QUOTA_UNKNOWN_LABEL = ""	# display label when the provider has no published percentage
	QUOTA_CACHE = ()	# local quota snapshot the live probe writes: (state file name, config TTL key prefix, default TTL s); () = none

	P = None	# live view of providers/__init__.py (shared helpers); set by bind()

	def bind(self, registry):
		"""Remember REGISTRY, the live view of providers/__init__.py that gives the shared helpers (file_lock, write_atomic, ...)."""
		self.P = registry

	# ---- detection ----
	def detect_cmd(self, exe, script_args, script_stem):
		"""Return True when a process with plain executable name EXE (platform_compat.exe_base: lower case, no .exe/.cmd suffix),
		running SCRIPT_ARGS (paths with "/" separators: platform_compat.posix_path) with script file stem SCRIPT_STEM, is this host."""
		return False

	def matches_process(self, cmd):
		"""Return True when the process command line CMD is a session of this host (default: detect_provider_cmd(CMD) is NAME)."""
		return self.P.detect_provider_cmd(cmd) == self.NAME

	def claims_model(self, model):
		"""Return True when the lower-case model id MODEL belongs to this provider (default: it contains a MODEL_KEYWORDS word)."""
		return any(k in model for k in self.MODEL_KEYWORDS)

	def host_detected(self, host):
		"""Return True when the host application HOST (a HOOK_TEMPLATE_HOSTS name) is installed on this machine."""
		return bool(self.P.detect_provider_available(self.NAME))

	def hook_file(self, host):
		"""Return the project-relative hook settings file of the host HOST (default: HOOKS_FILE)."""
		return self.HOOKS_FILE

	def settings_files(self, project_dir):
		"""Return the hook settings files of this host that apply to PROJECT_DIR (default: HOOKS_FILE in PROJECT_DIR)."""
		return [os.path.join(project_dir, self.HOOKS_FILE)] if self.HOOKS_FILE else []

	def hook_template(self, host):
		"""Return the template name part of the host HOST: the installer merges templates/hooks.<part>.example.json (default: HOST)."""
		return host

	def memory_index(self, project_dir):
		"""Return the path of the host's own memory index file it loads for PROJECT_DIR at start, or "" when it has none."""
		return ""

	def session_title(self, pid):
		"""Return the title the host shows for the session with process PID, or "" when the host exposes none."""
		return ""

	def session_activity(self, pid):
		"""Return "busy" or "idle" for the session with process PID, or None when the host exposes no activity."""
		return None

	def applySessionOptimizations(self, project_dir, master):
		"""Return a warning and a suggested inbox message, or None. Never change session settings."""
		return None

	def session_env_extra(self, ids, pid):
		"""Add host-specific session ids (messaging socket, ...) of the session with process PID to the dict IDS."""
		return None

	def fork_ids(self):
		"""Return (session id, thread id) from the environment for hosts whose forks share one session id, else (None, None)."""
		return None, None

	# ---- hook payloads ----
	def detect_protocol(self, data):
		"""Return the name of the hook wire format of the payload DATA when this provider recognises it, else None."""
		return None

	def normalize(self, protocol, data, norm):
		"""Fill the Claude-style keys of NORM from a payload DATA of PROTOCOL; return NORM, or None to use the shared mapping."""
		return None

	def normalize_tool(self, raw_tool, inp, raw_inp):
		"""Fill command/file_path of the tool arguments INP for the host tool RAW_TOOL; True when done (skip the shared mapping)."""
		return False

	def normalize_extra(self, data, norm):
		"""Copy host-specific fields of the payload DATA into the normalized payload NORM."""
		return None

	def repeat_invocation(self, protocol, data):
		"""Return True when the payload DATA of PROTOCOL is a repeated call within one turn that hooks should skip."""
		return False

	def shell_default(self, protocol, data, config):
		"""Return the decision for a shell tool call of PROTOCOL that no rule matched ("allow", "deny", ...), or None for no default."""
		return None

	# ---- hook replies (the default wire format: JSON on stdout, exit code 2 + stderr to deny) ----
	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Answer a PreToolUse hook (exit code 2 + stderr to deny); returns the exit code."""
		if denied_reason:
			sys.stderr.write(denied_reason.rstrip("\n") + "\n")
			return 2
		if allow_reason:
			print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
			                                         "permissionDecisionReason": allow_reason}}))
		return 0

	def emit_pre_tool_context(self, protocol, text):
		"""Answer a PreToolUse hook: allow the call and add TEXT to the context; returns the exit code 0."""
		print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "additionalContext": text}}))
		return 0

	def emit_post_tool_noop(self, protocol):
		"""Answer a PostToolUse hook that has nothing to say (the default format prints nothing); returns the exit code 0."""
		return 0

	# ---- messages between the master and running agents (smk.agents.mailbox, smk.session.listening) ----
	AGENT_MAIL = "mailbox"	# how a running agent gets a message: "hook" = injected by hooks, "mailbox" = it reads the file itself, "" = not
	AGENT_MAIL_EVENTS = ()	# hook events of a run that deliver ("hook" only)
	MASTER_WAKE = "inbox"	# how an idle master is woken: "background" = a background call ends, "queue" = wake_command, "inbox" = not

	def agent_mail_args(self, args, box, command):
		"""Return the agent argv ARGS with what delivery needs: COMMAND is the hook command of the mailbox BOX."""
		return args

	def wake_command(self, thread, message):
		"""Return the argv that puts MESSAGE into the idle session THREAD (MASTER_WAKE "queue"), else None."""
		return None

	def emit_context(self, protocol, event_name, text):
		"""Emit injected context for SessionStart / UserPromptSubmit / PostToolUse; returns the exit code 0."""
		if not text:
			return 0
		print(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}))
		return 0

	def live_chats(self, folders):
		"""Open chats of this provider in the project FOLDERS ({key: folder}) that no process or hook record names: dicts with
		sid, name, host, model, working (bool), last (epoch seconds), project_id and agents (its sub-agents: sid, name, model,
		working, last)."""
		return []

	def emit_stop(self, protocol, text, block=False):
		"""Emit a Stop-hook reminder TEXT (a blocking reply when BLOCK); returns the exit code 0."""
		if not text:
			return 0
		if block:
			print(json.dumps({"decision": "block", "reason": text, "systemMessage": text}))
			return 0
		print(json.dumps({"systemMessage": text}))
		return 0

	def queue_nudge(self, state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
		"""Queue the PostToolUse nudge MSG for the host's next turn (hosts that cannot inject text after a tool call)."""
		return None

	def pop_nudges(self, state_dir, session_id, ttl=None, now=None):
		"""Pop and return the queued nudges of SESSION_ID (list of strings)."""
		return []

	# ---- transcripts ----
	def discover(self, project_dir):
		"""Return the session records of PROJECT_DIR: [{provider, sid, main_path, mtime, files: [(path, kind)]}]."""
		return []

	def native_agent_jobs(self, project_dir, now=None):
		"""Recent native children as {provider, agent_id, parent, state, optional agent_path and finished_at epoch}, or None
		when unsupported or unavailable. UNKNOWN means identity alone is verified. Never return transcript contents."""
		return None

	def _native_entries(self, folder, directories=False):
		"""Bound directory work even in a large archive. Skip links and non-regular files."""
		try:
			with os.scandir(folder) as entries:
				for entry in itertools.islice(entries, 512):
					try:
						if directories and entry.is_dir(follow_symlinks=False):
							yield entry.path
						elif not directories and entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
							yield entry.stat(follow_symlinks=False).st_mtime, entry.path
					except OSError:
						continue
		except OSError:
			return

	def _native_activity(self, stamp, modified, now):
		"""Both the event and the file must have been active in the last five minutes."""
		return all(t and -5 <= now - t <= 300 for t in (self.P._iso_to_epoch(stamp), modified))

	log_kind = ""  # the kind of its sessions in log_sources
	log_text_kinds = ("text",)  # the types of the content blocks in them that hold visible text

	def log_line(self, reader, raw, line):
		"""Add the entries of one line of a session to READER (log search)."""

	def log_sources(self):
		"""Return [(path, format)] of every session file of this host on this machine, for the log search."""
		return []

	def log_session_info(self, path, kept=None):
		"""Return {folders, title, sub, scripted, known} of the session file PATH when the file itself does not say and this provider
		knows, else None. `known: False`: a session of this provider whose record is not there yet or is damaged; it is asked again
		later. KEPT, a dict of the caller, keeps what one run needs for many files."""
		return None

	def transcript_dir(self, project_dir):
		"""Return the folder where the host keeps the transcripts of PROJECT_DIR, or None."""
		return None

	def workflow_dir(self, session_dir):
		"""Return the folder of the workflow runs below the transcript folder SESSION_DIR, or None."""
		return None

	def workflow_usage(self, row):
		"""Return (message id, model, effort, fresh tokens) of a transcript record of a workflow agent, or None."""
		return None

	def session_alive(self, session_id):
		"""Return whether the process of SESSION_ID runs, or None when unknown."""
		return None

	def transcript_turn(self, path, thread, project):
		"""Return a verified turn ID and completion state, or no evidence for unsupported providers."""
		return None, False

	def request_transcript(self, project_dir, session_id):
		"""Return (main transcript path, format) for tail-only model lookup of SESSION_ID, or None if unavailable."""
		return None

	def sniff_path(self, path):
		"""Return the transcript format of the file PATH when its name or shape is this provider's, else None."""
		return None

	def sniff_record(self, record):
		"""Return the transcript format of the JSON-lines record RECORD when it is this provider's, else None."""
		return None

	def ctx_from_record(self, fmt, record, main_only):
		"""Return (context tokens of the last request,) read from RECORD, or None to look at the previous record."""
		return None

	CONTEXT_END_MARKS = ()	# texts of the host's error record when a request did not fit the context

	def review_overrun(self, project_dir, session_id, log_path, compaction_log, limit):
		"""Return (state, why) of an ended review from its session log: "compacted", "limit" (it ended at its context limit), "clean",
		or "unknown" when the log cannot tell; never "clean" then."""
		ended = self.context_error(log_path)
		if ended:
			return "limit", ended
		events = self.compaction_events(project_dir, session_id, log_path=compaction_log) if session_id else None
		if events is None:
			return "unknown", "no session log of %s shows whether it was compacted" % self.NAME
		if events:
			return "compacted", "compacted %d time(s)" % len(events)
		path = self.compaction_transcript((project_dir,), session_id)
		last = self.P.last_context_tokens(path) if path else 0
		if not last:
			return "unknown", "the session log of %s does not show the context size" % self.NAME
		if limit and last >= limit:
			return "limit", "ended at %s of %s tokens" % (format(last, ","), format(limit, ","))
		return "clean", ""

	def context_error(self, log_path):
		"""Why the worker LOG_PATH ended for lack of context, or "": only error records count, not text the agent read or wrote."""
		if not self.CONTEXT_END_MARKS or not log_path:
			return ""
		try:
			with open(log_path, encoding="utf-8", errors="replace") as f:
				text = f.read()
		except OSError:
			return ""
		rows = []
		for line in text.splitlines():
			if line.startswith(("{", "[")):
				try:
					value = json.loads(line)
				except (ValueError, RecursionError):
					continue
				rows += value if isinstance(value, list) else [value]
			elif line.lower().startswith(("error", "api error", "stream error")):
				rows.append({"type": "error", "message": line})
		for row in rows:
			if isinstance(row, dict) and (row.get("is_error") or str(row.get("type")) in ("error", "turn.failed")):
				said = json.dumps(row).lower()
				mark = next((m for m in self.CONTEXT_END_MARKS if m in said), None)
				if mark:
					return "the host ended it: %s" % mark
		return ""

	_SUMMARY_KEYS = ("timestamp", "pre_tokens", "post_tokens")

	def compaction_summary(self, project_dir, session_id, path=None, log_path=None):
		"""Return (count, latest detail) for a session, or None when there is no compaction source for it."""
		events = self.compaction_events(project_dir, session_id, path, log_path)
		if events is None:
			return None
		return len(events), ({k: events[-1][k] for k in self._SUMMARY_KEYS} if events else None)

	def mcp_context(self, project_dir, session_id, path=None):
		"""Return the MCP part the host sends with every request of a session, or None when its session files do not show it.

		The answer is {"tokens", "servers": [{"name", "tokens", "tools"}], "estimate": True}, largest server first: tool names,
		server instructions and tool schemas that are always loaded, estimated at four characters per token.
		"""
		return None

	def asks_compaction(self, answer):
		"""True when the last line of ANSWER is exactly the marker [[compact now]], so quoting it in a text does nothing."""
		return str(answer or "").rstrip().split("\n")[-1].strip() == "[[compact now]]"

	def self_compaction_problem(self):
		"""Return why a session of this host cannot compact itself here and now, "" when it can."""
		return "" if self.SELF_COMPACT else self.SELF_COMPACT_REASON

	def sent_stop(self, protocol, data):
		"""True when the Stop payload DATA, detected as PROTOCOL, is one of this host."""
		return protocol in self.PROTOCOLS

	def failure_mark(self, state, session_id):
		"""Return the file in STATE that says the last self-compaction of SESSION_ID failed."""
		return os.path.join(state, "self-compact-%s.failed" % "".join(c for c in str(session_id) if c.isalnum() or c in "-_"))

	def self_compact(self, session_id, nudge, min_tokens, still_wanted, done, ours):
		"""Compact SESSION_ID through the host's own call, call DONE(id of the compaction) and send NUDGE once; True when done.

		STILL_WANTED() is asked right before the call. OURS(folder) tells whether a session of that folder is this project's.
		Return a text when it is not to be done. A failure raises; nothing is repeated."""
		return False

	def _self_compaction_row(self, record):
		"""Read one row of a compaction the session asked for."""
		if record.get("event") in ("self", "safety-net") and record.get("provider") == self.NAME:
			start = self._log_time(record.get("ts"))
			if start is not None:
				return record.get("session_id"), start, self._log_time(record.get("end")) or start, record["event"]
		return None

	@staticmethod
	def _log_time(value):
		"""Return VALUE when it is a number of epoch seconds that has a date, else None."""
		try:
			if type(value) in (int, float):
				datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
				return value
		except (ValueError, OverflowError, OSError):
			pass
		return None

	def mark_self_compactions(self, events, log_path, session_id):
		"""Set kind "self" or "safety-net" (before the cache ran out) on the entries of EVENTS the session asked for (rows of LOG_PATH); one the host shows nowhere is added."""
		rows = self._compaction_records(log_path, self._self_compaction_row) if log_path and session_id else None
		claimed = set()	# one entry per request; a saved entry is already of kind "self"
		for sid, start, end, kind in rows or ():
			if sid != session_id:
				continue
			found = next((e for e in events or () if id(e) not in claimed
			              and start - 5 <= (self.P._iso_to_epoch(e["timestamp"]) or 0) <= end + 60), None)
			if not found:
				stamp = datetime.datetime.fromtimestamp(end, datetime.timezone.utc).isoformat()
				found = self._compaction_detail(stamp, trigger="manual")
				events = sorted(list(events or ()) + [found], key=lambda e: self.P._iso_to_epoch(e["timestamp"]) or 0)
			found["kind"] = kind
			claimed.add(id(found))
		return events

	def compaction_events(self, project_dir, session_id, path=None, log_path=None):
		"""Return the compactions of a session, oldest first, as detail dicts (see _compaction_detail), or None without a source.

		The base class reads the kit's own hook log: the entries saved from a transcript (compactions_to_save) and the hook pairs after
		them; a provider with a transcript source overrides this and falls back to it."""
		return self.logged_compactions(session_id, log_path)

	def compaction_transcript(self, project_dirs, session_id):
		"""Return the session's own transcript below one of PROJECT_DIRS that compaction_events() reads, or None."""
		return None

	def logged_compactions(self, session_id, log_path):
		"""Return the compactions the kit's log holds for a session of this provider, or None."""
		if not session_id or not log_path:
			return None
		events, before, trigger = [], None, None
		for sid, event, ts, tokens, how in self._compaction_records(log_path, self._compaction_hook_row) or ():
			if sid != session_id:
				continue
			if event == "pre":
				before, trigger = tokens, how
			else:
				events.append(self._compaction_detail(ts, before, trigger=how or trigger))
				before, trigger = None, None
		saved = self._saved_compactions(log_path, session_id)
		if saved:
			# the hook pair of a saved compaction ends shortly after its transcript time: not a second entry
			newest = self.P._iso_to_epoch(max(saved))
			events = [saved[t] for t in sorted(saved)] + [e for e in events if (self.P._iso_to_epoch(e["timestamp"]) or 0) > newest + 60]
		return self.mark_self_compactions(events, log_path, session_id) or None

	def _saved_compactions(self, log_path, session_id):
		"""Return {timestamp: detail} of the history entries of a session saved in the kit's log; the newest row of a time wins."""
		rows = self._compaction_records(log_path, self._compaction_saved_row) or ()
		return {detail["timestamp"]: dict(detail) for sid, detail in rows if sid == session_id}

	def _compaction_saved_row(self, record):
		"""Read one saved history entry of the kit's log; one whose time is no date is left out."""
		if (record.get("event") == "history" and record.get("provider") == self.NAME and record.get("session_id")
		        and self.P._iso_to_epoch(record.get("timestamp")) is not None):
			keys = self._compaction_detail(None)
			return record["session_id"], {k: record.get(k) for k in keys}
		return None

	def compactions_to_save(self, log_path, session_id, events):
		"""Return the log rows that keep EVENTS and their kind once the transcript is gone: entries not saved yet, or saved as unknown.

		Nothing is returned for a session without any known kind (the provider records none)."""
		if not log_path or not session_id or all(e["kind"] == "unknown" for e in events):
			return []
		saved = self._saved_compactions(log_path, session_id)
		return [dict(e, event="history", provider=self.NAME, session_id=session_id) for e in events
		        if self.P._iso_to_epoch(e["timestamp"]) is not None and (e["timestamp"] not in saved or saved[e["timestamp"]]["kind"] == "unknown" != e["kind"])]

	def _compaction_hook_row(self, record):
		"""Read the fields needed to pair a kit pre hook with a completed post hook."""
		event = record.get("event")
		if event in ("pre", "post") and record.get("session_id"):
			ts = record.get("ts")
			try:
				stamp = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat()
			except (TypeError, ValueError, OverflowError, OSError):
				stamp = None
			return record["session_id"], event, stamp, record.get("context") or None, record.get("trigger")
		return None

	def _compaction_detail(self, timestamp, before=None, after=None, trigger=None, duration_ms=None, approximate=False):
		"""Provide one compaction: time, known nonnegative token sizes, trigger and duration (unknown stays None).

		"kind" is "auto", "self" (asked for by the session), "safety-net" (before the cache ran out), "manual" (typed by the user) or "unknown". Only "auto" follows from the
		trigger; a provider that can tell the other two apart sets them itself."""
		def size(n):
			"""Return N when it is a non-negative int, otherwise None."""
			return n if type(n) is int and n >= 0 else None
		trigger = trigger.strip().lower() if isinstance(trigger, str) else ""
		return {"timestamp": timestamp if isinstance(timestamp, str) and timestamp else None,
		        "pre_tokens": size(before), "post_tokens": size(after),
		        "trigger": {"auto": "automatic", "manual": "manual"}.get(trigger),
		        "kind": "auto" if trigger == "auto" else "unknown",
		        "duration_ms": size(duration_ms), "approximate": bool(approximate)}

	def _compaction_records(self, path, extract):
		"""Cache extracted compaction records and scan only appended complete JSONL lines; a file that differs before them is read anew."""
		key = (path, extract)
		with _COMPACTION_LOCK:
			try:
				st = os.stat(path)
				identity, size = (st.st_dev, st.st_ino), st.st_size
				sig = (identity, size, st.st_mtime_ns, st.st_ctime_ns)
				old_sig, offset, records, tail = _COMPACTION_CACHE.get(key, (None, 0, (), b""))
				if sig == old_sig:
					_COMPACTION_CACHE.move_to_end(key)
					return records
				if old_sig and (identity != old_sig[0] or size <= old_sig[1]):
					offset, records, tail = 0, (), b""
				added = []
				with open(path, "rb") as stream:
					stream.seek(offset - len(tail))
					if stream.read(len(tail)) != tail:	# rewritten in place, not appended to
						offset, records, tail = 0, (), b""
						stream.seek(0)
					while offset < size:
						line = stream.readline(size - offset)
						if not line.endswith(b"\n"):
							break
						offset += len(line)
						tail = line[-256:]
						try:
							record = json.loads(line)
						except (ValueError, RecursionError):
							continue
						from smk.base import local_rows
						item = extract(local_rows.read("compactions.jsonl", record)) if isinstance(record, dict) else None
						if item is not None:
							added.append(item)
			except OSError:
				_COMPACTION_CACHE.pop(key, None)
				return None
			records += tuple(added)
			_COMPACTION_CACHE[key] = (sig, offset, records, tail)
			_COMPACTION_CACHE.move_to_end(key)
			if len(_COMPACTION_CACHE) > 128:
				_COMPACTION_CACHE.popitem(last=False)
			return records

	def model_from_record(self, fmt, record, main_only):
		"""Return (model id,) read from RECORD, or None to look at the previous record."""
		return None

	def ts_from_record(self, fmt, record, main_only):
		"""Return (UTC epoch seconds of the model turn,) read from RECORD, or None to look at the previous record."""
		return None

	def text_from_record(self, fmt, record, main_only=False):
		"""Return (assistant text,) read from RECORD, or None to look at the previous record."""
		return None

	def parse_events(self, fmt, path, include_timing=False, include_agents=False):
		"""Return the normalized events of the transcript PATH of an EVENT_FORMATS format FMT (an iterable; unreadable: empty or OSError)."""
		return []

	def usage_rows(self, fmt, lines):
		"""Yield (message id, ISO timestamp, input, cache creation, output, cache read tokens, model,
		1-hour part of cache creation, price extra or None) of the model requests in LINES.

		LINES are raw JSONL lines (bytes) of a USAGE_LINE_FORMATS format FMT; one message id can occur more than once.
		"""
		return ()

	def usage_events(self, since):
		"""Yield (id, epoch seconds, session id, directory, model, input, cache creation, output, cache read, USD).

		SINCE is inclusive. Input excludes both cache counters. A missing USD figure is None.
		"""
		return ()

	def _usage_db_rows(self, path, since, read, cache_rows=True):
		"""Read projected rows, optionally caching them until the database or its WAL changes.

		File times move in steps (some milliseconds on Linux and Windows), and a change can keep the size. Rows of a file written
		within the last _USAGE_SETTLE_NS are therefore not kept: a second write in the same step would leave the signature as it is."""
		def signature(file):
			"""Return the file identity and revision."""
			st = file.stat()
			return st.st_ino, st.st_size, st.st_mtime_ns

		def revision():
			"""Return the revisions of the database and the optional WAL."""
			return signature(path), signature(wal) if wal.exists() else None

		path = Path(path)
		wal, shm = Path(str(path) + "-wal"), Path(str(path) + "-shm")
		with _USAGE_LOCK:
			try:
				now = time.time_ns()
				sig = revision()
				cache = self.__dict__.setdefault("_usage_db_cache", {}) if cache_rows else {}
				cached = cache.get(read)
				if cached and cached[:2] == (path, sig) and cached[2] <= since:
					return cached[3]
				uri = self.P.sqlite_ro_uri(path) + "&readonly_shm=1"
				if not (sig[1] and shm.is_file()):
					with path.open("rb") as stream:
						header = stream.read(20)
					if header[18:20] == b"\x02\x02":
						if sig[1] or shm.exists():
							return ()
						# An idle, checkpointed WAL database needs no sidecars. Reject a concurrent change.
						uri += "&immutable=1"
				with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as conn:
					rows = tuple(read(conn, since))
				if revision() != sig:
					return ()
				if cache_rows and all(now - part[2] > _USAGE_SETTLE_NS for part in sig if part):
					cache[read] = (path, sig, since, rows)
				return rows
			except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
				return ()

	def record_items(self, record):
		"""Return the readable parts of the JSON-lines record RECORD as (kind, name, value) tuples, or None when it is not this provider's.

		Kinds: "text" (name = role, value = text), "tool" (name = tool, value = arguments) and "result" (value = text, None when empty).
		A record of this provider without readable parts gives an empty list.
		"""
		return None

	def _content_items(self, role, content):
		"""Return the record_items() tuples of a message CONTENT: a string or a list of text, tool_use and tool_result blocks."""
		if isinstance(content, str):
			return [("text", role, content)] if content.strip() else []
		out = []
		for blk in content if isinstance(content, list) else []:
			if not isinstance(blk, dict):
				continue
			btype = blk.get("type")
			if btype in ("text", "output_text", "input_text") and str(blk.get("text") or "").strip():
				out.append(("text", role, blk["text"]))
			elif btype == "tool_use":
				out.append(("tool", blk.get("name") or "tool", blk.get("input")))
			elif btype == "tool_result":
				res = blk.get("content")
				if isinstance(res, list):
					res = " ".join(str(b.get("text") or "") for b in res if isinstance(b, dict))
				res = str(res or "")
				out.append(("result", None, res if res.strip() else None))
		return out

	def session_files(self, project_dir, sid):
		"""Return [(path, kind)] of the session SID of PROJECT_DIR and its sub-agents ([] when there is none)."""
		return []

	def hook_calls_since(self, project_dir, sid, since):
		"""Return the ascending epochs of the calls of session SID after SINCE for which the host should have run the kit's prompt or post
		hook, read from its transcript; None when the host cannot tell (no transcript, no such hook configured)."""
		return None

	def is_agent_transcript(self, path, first=None):
		"""Return True when the transcript PATH (FIRST = its first record, when known) was written by a sub-agent, not a main session."""
		return False

	def agent_message_target(self, entry):
		"""Native (tool, recipient argument, address) when the registration identifies a host child."""
		return None

	def agent_transcript_path(self, main_path, session_id, agent_id):
		"""Return the existing transcript of the sub-agent AGENT_ID of the main transcript MAIN_PATH (session SESSION_ID), or ""."""
		return ""

	def transcript_agent_id(self, path):
		"""Return the sub-agent id the transcript file name PATH carries, or ""."""
		return ""

	def hook_agent_id(self, data):
		"""Return the sub-agent id a normalised hook payload DATA carries, or "" (the main session, or a host that sends none)."""
		return ""

	def transcript_read_paths(self, path, agent):
		"""Return the paths the read tools of the agent's own transcript named (PATH = the hook's transcript, AGENT = its sub-agent id or ""),
		or [] (a host without such a record). Raises when the record cannot be read."""
		return []

	# ---- native auto-compaction ----
	def apply_master_window(self, settings_path, hard, config, write_atomic, dry_run=False):
		"""Make the host compact after the master's HARD limit: write its setting to SETTINGS_PATH (not with DRY_RUN, which only previews).

		Returns the [(model or None, old, new)] changes; [] when nothing changes or the host has no such setting."""
		return []

	def held_compact_window(self, settings_path, model):
		"""Return the window the host settings file SETTINGS_PATH already holds for MODEL, or None (no file, no entry, no such setting)."""
		return None

	def held_setting(self, settings_path, key):
		"""Return the text value of the top-level KEY of the host settings file SETTINGS_PATH, or None."""
		return None

	def apply_setting(self, settings_path, key, value, write_atomic, dry_run=False):
		"""Set the top-level KEY = VALUE of the host settings file SETTINGS_PATH; return the [(None, old, new)] changes."""
		return []

	def apply_compact_window(self, settings_path, window, write_atomic, dry_run=False):
		"""Write the one compaction WINDOW of all models to the host settings file SETTINGS_PATH; return the [(None, old, new)] changes."""
		return []

	def read_only(self, settings_path):
		"""True when the settings file SETTINGS_PATH exists and its owner may not write it: the kit does not replace it then."""
		return os.path.exists(settings_path) and not os.stat(settings_path).st_mode & stat.S_IWUSR

	def compact_leftovers(self, settings_path):
		"""Return the per-model window keys still set in SETTINGS_PATH (the kit writes one window for all models)."""
		return []

	def model_window_limits(self, model):
		"""Return (default window, possible window) as the host lists them for MODEL, else (None, None): MODEL_WINDOWS decides and no job
		gets a wider window."""
		return None, None

	def compaction_ceiling(self, window):
		"""Return the latest point at which the host compacts in a WINDOW."""
		return window

	AGENT_COMPACT_FLAG = ()	# per-run argument that sets a sub-agent's compaction point: (flag, "template with {window}"); () = none

	def agent_compact_args(self, limit, model=None):
		"""Return the start arguments that make a sub-agent's host compact after its hard LIMIT ([] when the host has no per-run setting)."""
		if not self.AGENT_COMPACT_FLAG:
			return []
		window = self.P.host_window(self.NAME, limit, model)
		return [self.AGENT_COMPACT_FLAG[0], self.AGENT_COMPACT_FLAG[1].format(window=window)] if window else []

	# ---- recommended output style ----
	OUTPUT_STYLE_KEY = ""	# host settings key of the output style ("" = the host has no such setting)
	OUTPUT_STYLE = ""	# the style the kit recommends
	OUTPUT_STYLE_NOTE = ""	# when the host picks up a changed style

	def output_style_change(self, project_dir):
		"""Return (old, new) when PROJECT_DIR's host settings should get the recommended output style, else None."""
		return None

	def apply_output_style(self, project_dir, write_atomic, dry_run=False):
		"""Write the recommended output style into PROJECT_DIR's host settings; return the [(old, new)] changes."""
		return []

	# ---- built-in MCP servers recommended off ----
	BUILTIN_MCP_OFF = ()	# ((server name, host setting that switches it off), ...); () = the host has none
	BUILTIN_MCP_NOTE = ""	# when the host picks up the change

	def builtin_mcp_changes(self, project_dir, servers=None):
		"""Return [(server, setting)] for the built-in MCP servers (of SERVERS when given) PROJECT_DIR's host settings should switch off."""
		return []

	def apply_builtin_mcp(self, project_dir, write_atomic, servers=None, dry_run=False):
		"""Switch off the recommended built-in MCP servers in PROJECT_DIR's host settings; return the [(server, setting)] changes."""
		return []

	# Foreground execution. Header providers stream launch metadata, response providers start at exec.
	AGENT_STARTUP = None
	AGENT_DEFAULT = False
	AGENT_OPT_IN = False	# requires explicit inclusion in the delegation list
	AGENT_RELATIVE_PATHS = False	# use project-relative paths in kit-generated coordination text
	AGENT_SESSION_KEY = None
	AGENT_OUTPUTS = ()
	AGENT_LEAN_TOOLS = ()	# tools of a lean agent start; () = the host has no lean start
	AGENT_REQUIRES_STATUS = False
	AGENT_DEFAULT_MINUTES = 60	# runtime limit of a job without --limit; None = no limit (and --no-runtime-limit is allowed)
	AGENT_FIXED_PROMPT = False	# the launcher gives this provider rules and project files as a fixed part
	AGENT_KEEPS_LOGS = False	# the worker log of an earlier run is renamed, not overwritten, and its path checked for writing
	QUOTA_ALWAYS_REFRESH = False	# probe the quota anew for every launch

	def agent_writable_files(self, text, root, work, job, default):
		"""Return the files granted by the assignment, using the launcher's parser by default."""
		return default(text, root, work, job)

	def agent_ground_rules(self):
		"""Return the lines this host adds to the kit's default ground rules ("" = none)."""
		return ""

	def agent_project_settings(self, args, root, work, home, rules, servers=()):
		"""Return ARGS for a job that starts in ROOT, the folder of an added project, so that the hooks and permissions of the HOME
		folder apply and the RULES files are loaded (default: unchanged, the host has no per-run setting)."""
		return args

	def agent_recover_launch(self, work):
		"""Return {"start": options, "context_limit": tokens} that an earlier launcher left in WORK and the registry may lack."""
		return {}

	def agent_quota_advisory(self, source, *, saved=False):
		"""Whether this source may describe another account than the worker's."""
		return False

	def worker_quota(self, quota):
		"""Keep unrelated balances available for display only, outside worker selection and ranking."""
		if self.agent_quota_advisory(quota.get("source")):
			return dict(quota, status="unknown", remaining_pct=None, windows=[], plan="", window="",
			            resets_at="", resets_epoch=None, detail=self.QUOTA_HINT)
		return quota

	def agent_quota_refusal(self, quota):
		"""Return why QUOTA is too low to start a job, beyond the general weekly check ("" = no reason)."""
		return ""

	def agent_plan_args(self, args, quota):
		"""Adapt a launch to the account plan just checked, without changing the saved model tiers."""
		return args

	def managed_usage(self, work, since):
		"""Native usage events stored in the job folder instead of the user's account store."""
		return ()

	def hook_call_id(self, data):
		"""The id of the tool call of the hook data DATA, "" without one."""
		return data.get("tool_use_id", "")

	def rejected_tool_calls(self, project):
		"""(time, tool, tool input) of the calls of the project folder PROJECT that the user rejected; none where the host keeps no record."""
		return iter(())

	def agent_prompt(self, work):
		"""Select the prompt file before checking output collisions."""
		return work / "prompt.md"

	def agent_sandbox(self, config, workspace):
		"""Return the permission mode to persist and reapply on resume."""
		if workspace:
			raise ValueError(f"{self.NAME}: workspace sandbox not supported")
		return "default"

	def agent_executable(self, program):
		"""Resolve the worker program before changing job outputs."""
		return self.P.PC.find_program(program)

	def agent_environment(self, env, config):
		"""Return the environment of a child agent (default: unchanged)."""
		return env

	def agent_cache_environment(self, env, length, root, args=()):
		"""Return (environment of a job of LENGTH working in ROOT, what was chosen for the prompt cache or "")."""
		return env, ""

	def service_environment(self, env):
		"""Return ENV without the variables that belong to one running session of this host: a service outlives that session."""
		drop = set(self.SESSION_ENVS) | set(self.SESSION_ID_ENVS) | set(self.PID_ENVS) | set(self.SERVICE_ENV_DROP)
		if self.THREAD_ID_ENV:
			drop.add(self.THREAD_ID_ENV)
		prefixes = tuple(self.SERVICE_ENV_PREFIXES)
		return {k: v for k, v in env.items() if k not in drop and not (prefixes and k.startswith(prefixes))}

	def agent_resume(self, args, session, effort):
		"""Address a saved conversation, preserving its effort."""
		raise ValueError(f"{self.NAME}: resume not supported")

	def agent_extra(self, args, extra):
		"""Validate additional launch arguments."""
		raise ValueError(f"{self.NAME}: extra arguments not supported")

	def agent_start(self, config, root, tools=(), servers=(), full=False):
		"""Return the start options to persist and reapply on resume; None is the CLI's normal start."""
		if tools or servers:
			raise ValueError("--with-tools and --with-mcp are only supported for Claude")
		return None

	def agent_start_args(self, args, start, root, work):
		"""Apply the saved start options to ARGS (none for this provider)."""
		return args

	def recover_session(self, work):
		"""Read legacy provider metadata from an explicit work directory."""
		return {}

	def agent_startup(self, lines):
		"""Read the startup header up to the first prompt."""
		return {}

	def agent_calls(self, lines):
		"""Return command and search invocations from the worker log."""
		return ()

	def agent_metrics(self, lines):
		"""Return additional per-run counters."""
		return {}

	def agent_quota(self, stats, quota, when):
		"""Attach provider-specific window balances to run statistics."""

	def run_agent(self, args, root, env, prompt, report, log, status, kind, session, record, deadline, check_quota, stop):
		"""Run a response-based provider under the launcher's monotonic deadline; omit tokens from stats to count from the log."""
		raise ValueError(f"{self.NAME}: response jobs not supported")

	def agent_command(self, config, root, work, index, report, model=None, effort=None):
		"""Build the foreground agent argv for a brief on stdin, with the final answer written to REPORT."""
		raise ValueError(f"{self.NAME}: agent jobs not supported")

	def agent_tokens(self, lines):
		"""Return the token count from the agent log lines when available."""
		return None

	# ---- helper LLM over HTTP (HELPER_HTTP providers) ----
	# REQUEST(method, path, payload=None) sends one JSON request and returns the decoded answer; it raises an error whose text starts
	# with the HTTP status code, and it keeps the deadline.
	def helper_models(self, request):
		"""Return the model names the server lists."""
		return []

	def helper_chat(self, request, cfg, prompt, system, model):
		"""Return the answer text of MODEL for PROMPT (None when the answer has no text); CFG holds options, keep_alive and think."""
		return None

	def helper_missing_model(self, body):
		"""Return True when BODY, the bytes of a 404 answer, says that the model is missing and not the endpoint."""
		return False

	def helper_embed(self, request, texts, model, keep_alive=None):
		"""Return one embedding vector per text of TEXTS (None when the answer has none)."""
		return None

	# ---- models ----
	def model_effort_levels(self):
		"""Return locally known effort levels by model ID, including empty lists for models without a setting."""
		return {}

	def effort_levels(self, model):
		"""Return the levels for MODEL, or the CLI's general levels when the model is unknown."""
		return self.model_effort_levels().get(model, self.EFFORT_LEVELS)

	def agent_first_request(self, log):
		"""Return {"written", "read"}, the cache tokens of the first request in the LOG of a run, else None."""
		return None

	def agent_fixed_prompt(self, args, work, text, excludes):
		"""Return the command ARGS with the fixed part TEXT in the system prompt (only with AGENT_FIXED_PROMPT)."""
		return args

	def effort_args(self, model, effort):
		"""Return the CLI arguments for an explicit effort. Auto produces no arguments."""
		return [self.EFFORT_FLAG, effort] if self.EFFORT_FLAG and effort else []

	def offered_models(self):
		"""Return model IDs from an offline list. An empty list means availability is unknown."""
		return []

	def local_models(self, timeout=None):
		"""Return (status, models) of a local model server: status "available", "empty" or "unavailable" (TIMEOUT None = default)."""
		return ("unavailable", [])

	def model_installed(self, model, installed):
		"""Return True when the model id MODEL is one of the INSTALLED model names."""
		return str(model) in [str(m) for m in installed or ()]

	def is_free_model(self, model):
		"""Return True when MODEL is a free model (default: an id ending ":free"); HELPER_CLI "free_only" backends need one."""
		m = (model or "").strip()
		return bool(m) and m.endswith(":free")

	def live_models(self, quota):
		"""Return (status, models) from a live listing of the host (QUOTA = the provider_quota module), or None when there is none."""
		return None

	def selected_model(self):
		"""Return the model the user last chose in the host application, or ""."""
		return ""

	# ---- quota (QUOTA = the provider_quota module, which holds the shared quota helpers) ----
	def login_required(self, source):
		"""Return a quota warning without copying any of the provider's error output."""
		command = self.LOGIN_COMMAND or (self.BINS[0] if self.BINS else self.NAME)
		return {"status": "login_required", "remaining_pct": None, "window": "", "resets_at": "", "source": source,
		        "detail": f"Login expired or missing. Run `{command}` to sign in."}

	def quota_live(self, quota, state_dir, config, now, force_refresh=False):
		"""Return a live account quota answer that comes before manual overrides, or None."""
		return None

	def quota_extra(self, quota, state_dir, config, now):
		"""Return a display-only detail independent of provider availability and ranking."""
		return ""

	def quota_native(self, quota, state_dir, config, now, force_refresh=False):
		"""Return (quota answer or None, recovered note) from the host's own signals (default: recent rate-limit errors)."""
		return quota._probe_recent_rate_limit_errors(self.NAME, now=now), ""

	def rate_limit_paths(self, now):
		"""Return the transcript files scanned for recent rate-limit errors of this host."""
		return []

	def quota_error(self, record):
		"""Return the error text of the transcript record RECORD, "" for a successful model answer, or None when it is neither."""
		if record.get("role") == "assistant" and not record.get("error") and record.get("usage"):
			return ""
		if record.get("type") in ("error", "api_error", "rate_limit"):
			return json.dumps(record.get("error") or record.get("message") or "")
		return json.dumps(record["error"]) if isinstance(record.get("error"), dict) else None

	def quota_offline(self, quota, now):
		"""Return a quota answer from local signals only, never a CLI or a network call (default: the recent rate-limit error scan)."""
		return quota._probe_recent_rate_limit_errors(self.NAME, now=now)

	def quota_snapshot(self, state_dir, config, now):
		"""Return (exists, fresh, remaining percent) of the local quota snapshot QUOTA_CACHE in STATE_DIR.

		EXISTS is False without a snapshot file. FRESH is False when the snapshot holds an error, is older than min(TTL, 300 s)
		(TTL = config provider_quotas.<prefix>_cache_ttl_seconds, else the default) or a window reset since (quota_resets_ok).
		Errors of a broken file (OSError, ValueError, KeyError, TypeError) reach the caller.
		"""
		if not self.QUOTA_CACHE or not os.path.isfile(os.path.join(state_dir, self.QUOTA_CACHE[0])):
			return False, False, None
		filename, key, default = self.QUOTA_CACHE
		with open(os.path.join(state_dir, filename), encoding="utf-8") as f:
			data = json.load(f)
		ttl = ((config or {}).get("provider_quotas") or {}).get(key + "_cache_ttl_seconds", default)
		try:
			ttl = float(ttl)
		except (TypeError, ValueError):	# a bad config value falls back to the default
			ttl = default
		if data.get("error") or not 0 <= now - data["fetched_at"] < min(ttl, 300) or not self.quota_resets_ok(data, now):
			return True, False, None
		return True, True, data["probe"]["remaining_pct"]

	def quota_resets_ok(self, data, now):
		"""Return True when no quota window of the snapshot DATA ("reset_epochs") has reset by NOW (a reset makes it stale)."""
		return not any(epoch <= now for epoch in data.get("reset_epochs", []))

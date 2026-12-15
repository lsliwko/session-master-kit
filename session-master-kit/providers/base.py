#!/usr/bin/env python3
"""The provider interface: every AI coding host the kit supports is one `Provider` subclass in providers/<name>.py.

Python 3.8+ standard library only. `Provider` lists every public member a provider has, each with a neutral default, so a
provider file overrides only what differs. Callers never test for a member or a provider name: they ask the registry in
providers/__init__.py (`iter_providers()`, `get_provider(name)`, `canonical_provider(name)`, `protocol_owner(proto)`, ...) and call the
interface.

Adding a provider: write providers/<name>.py with `class XProvider(Provider)` and `PROVIDER = XProvider()`, then add the name
to `PROVIDERS` in providers/__init__.py. See INSTRUCTIONS.md "How to add a provider".
"""
import json
import os
import sys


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
	SESSION_ENVS = ()	# variables only a running session of this host sets
	SESSION_ID_ENVS = ()	# variables that hold the session id
	PID_ENVS = ()	# variables that hold the session process id
	RAG_DIR_ENVS = ()	# older host-specific names of SESSION_MASTER_RAG_DIR (the search index folder)
	PROJECT_DIR_ENVS = ()	# legacy aliases of SESSION_MASTER_PROJECT_DIR
	MASTER_DIR_ENVS = ()	# legacy aliases of SESSION_MASTER_DIR
	SUBAGENT_CLI = ""	# one-shot command that runs a sub-agent ("" = none)
	LOCAL = False	# a local model server: no account quota, models come from local_models()
	PROJECT_DIRS = ()	# project folders this host keeps (".x"): project markers; skills in <dir>/skills/*/SKILL.md load at start
	INSTRUCTION_FILES = ()	# project files the host loads into every session (counted by start-load)

	# ---- models and prices ----
	TIERS = {}	# tier name (top, mid, light, deep) -> model id
	PRICING = {}	# model id substring -> USD per 1M tokens (input, cache_read, cache_creation, output)
	KNOWN_MODELS = ()	# model ids offered without a live listing
	EXEMPT_AGENT_TYPES = ()	# sub-agent types the agent-brief hook lets through without a brief
	MODEL_KEYWORDS = ()	# words of a model id that belong to this provider (claims_model)
	CLAIM_PRIORITY = 50	# order in which providers are asked to claim a model id (lower first)
	PREMIUM_KEYWORDS = ()	# (word, tier) pairs: an unknown model id containing WORD is premium tier TIER
	MODEL_WINDOWS = {}	# model id substring -> context window in tokens
	COMPACT_COMMAND = ""	# command the user types to compact the context ("" = none)
	COMPACT_SETTING = ""	# where the host's own auto-compaction threshold is set ("" = no setting known)
	COMPACT_SETTINGS_FILE = ""	# project-relative settings file apply_compact_windows() writes by default ("" = the host has no such setting)
	COMPACT_MARGIN = 0	# tokens below its configured window at which the host compacts on its own

	# ---- dashboard ----
	CHART_LABEL = ""	# label of this provider's own series in the token chart ("" = counted only under "All providers")
	DEFAULT_RULE = {}	# default routing rule: {"complexity": very_low..very_high, "instructions": text}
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
	HELPER_PRIORITY = None	# position in the default backend order (None = not a default backend)
	HELPER_HTTP = False	# the helper's HTTP backend (local model server API) instead of a CLI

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
	DOC_FORMATS = ()	# formats stored as one JSON document (read with doc_messages) instead of JSON lines
	EVENT_FORMATS = ()	# formats parse_events() turns into normalized events
	USAGE_LINE_FORMATS = ()	# formats usage_rows() reads line by line, so a growing transcript is read incrementally
	SESSION_KEY_PREFIX = ""	# transcript file names start with this and end in "-<session id>" ("" = the file name is the session id)
	TRANSCRIPT_DIR_ENVS = ()	# variables that override the transcript folder
	TRANSCRIPT_EXCLUSIVE_OVERRIDE = False	# with only this provider's override set, discovery looks at this provider alone

	# ---- quota ----
	QUOTA_SOURCE = ""	# source label of a quota answer that only carries a recovered note
	QUOTA_HINT = ""	# self-test advice where to find this host's remaining allowance ("" = the generic advice)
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

	def emit_context(self, protocol, event_name, text):
		"""Emit injected context for SessionStart / UserPromptSubmit / PostToolUse; returns the exit code 0."""
		if not text:
			return 0
		print(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}))
		return 0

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

	def transcript_dir(self, project_dir):
		"""Return the folder where the host keeps the transcripts of PROJECT_DIR, or None."""
		return None

	def sniff_path(self, path):
		"""Return the transcript format of the file PATH when its name or shape is this provider's, else None."""
		return None

	def sniff_record(self, record):
		"""Return the transcript format of the JSON-lines record RECORD when it is this provider's, else None."""
		return None

	def doc_messages(self, path):
		"""Return the messages of a one-document transcript PATH (a DOC_FORMATS format), newest first."""
		return []

	def ctx_from_record(self, fmt, record, main_only):
		"""Return (context tokens of the last request,) read from RECORD, or None to look at the previous record."""
		return None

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
		"""Yield (message id, ISO timestamp, input, cache creation, output, cache read tokens) of the model requests in LINES.

		LINES are raw JSONL lines (bytes) of a USAGE_LINE_FORMATS format FMT; one message id can occur more than once.
		"""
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

	def agent_transcript_path(self, main_path, session_id, agent_id):
		"""Return the existing transcript of the sub-agent AGENT_ID of the main transcript MAIN_PATH (session SESSION_ID), or ""."""
		return ""

	def transcript_agent_id(self, path):
		"""Return the sub-agent id the transcript file name PATH carries, or ""."""
		return ""

	def hook_agent_id(self, data):
		"""Return the sub-agent id a normalised hook payload DATA carries, or "" (the main session, or a host that sends none)."""
		return ""

	# ---- native auto-compaction ----
	def compact_window(self, hard, agent_cap, native_margin=None):
		"""Return the window that makes the host's own compaction come after the master's HARD limit, or None without such a setting.

		AGENT_CAP is the sub-agent context cap, NATIVE_MARGIN the extra distance kept when the kit asks for the compaction itself.
		"""
		return None

	def apply_compact_windows(self, settings_path, windows, write_atomic, dry_run=False):
		"""Write {model: window} WINDOWS to the host settings file SETTINGS_PATH; return the [(model, old, new)] changes."""
		return []

	def held_compact_window(self, settings_path, model):
		"""Return the window the host settings file SETTINGS_PATH already holds for MODEL, or None (no file, no entry, no such setting)."""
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

	def helper_embed(self, request, texts, model):
		"""Return one embedding vector per text of TEXTS (None when the answer has none)."""
		return None

	# ---- models ----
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
	def quota_live(self, quota, state_dir, config, now, force_refresh=False):
		"""Return a live account quota answer that comes before manual overrides, or None."""
		return None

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

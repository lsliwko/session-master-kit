#!/usr/bin/env python3
"""GitHub Copilot CLI: every Copilot-specific constant and function of the kit (interface and defaults: Provider in smk/providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import datetime
import json
import math
import os
import pathlib
import re
import subprocess

from .base import Provider


class CopilotProvider(Provider):
	"""The GitHub Copilot CLI provider."""

	NAME = "copilot"
	LABEL = "GitHub Copilot CLI"
	CHART_LABEL = "GitHub Copilot CLI"
	HOOKS_FILE = ".github/hooks/session-master.json"
	BINS = ("copilot",)
	LOGIN_COMMAND = "gh auth login"
	DIRS = ("~/.copilot", "~/.config/gh-copilot")
	ENVS = ("COPILOT_AGENT_SESSION_ID", "COPILOT_SESSION_ID", "GITHUB_COPILOT_SESSION_ID")
	SIGN_IN_ENVS = ("COPILOT_GITHUB_TOKEN",)
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	SUBAGENT_CLI = "copilot -p"
	EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
	EFFORT_FLAG = "--reasoning-effort"
	TIERS = {"top": "auto", "mid": "auto", "light": "auto", "deep": "auto"}	# the free plan offers automatic selection only; a saved tier replaces each default
	SKILL_PATH = ".github/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "GitHub Copilot CLI"
	COMPACT_COMMAND = "/compact"
	SELF_COMPACT = "extension"
	SELF_COMPACT_REASON = ""
	SELF_COMPACT_FILES = (("templates/smk-self-compact/copilot", ".github/extensions/smk-self-compact", ("extension.mjs",)),)
	CACHE_TTL_NOTE = "no setting documented"
	COMPACT_SETTING = "no setting: Copilot CLI compacts at about 80-95 % of the window"
	HELPER_CLI = {"bins": ("copilot",), "model": "", "model_flag": ["--model"],
	              "argv": ["-p", "{prompt}", "-s", "--no-ask-user", "--no-custom-instructions", "--deny-tool=shell", "--deny-tool=write"]}
	HELPER_PRIORITY = 5
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Quick code completions, repo search, and doc lookups."}
	HOOK_TEMPLATE_HOSTS = {"copilot": "copilot"}	# installer --provider names -> this provider
	HOOK_DETECT_PRIORITY = 40
	PROTOCOLS = ("copilot",)
	TOOL_ALIASES = {"bash": "Bash", "powershell": "Bash", "edit": "Edit", "create": "Write", "view": "Read"}
	COMMAND_TOOLS = ("bash", "powershell")	# tool names whose arguments hold the shell command
	FILE_TOOLS = ("edit", "create", "view")	# tool names whose arguments hold a file path
	TRANSCRIPT_FORMATS = ("copilot",)
	log_kind = "copilot"
	QUOTA_CACHE = ("copilot-quota-cache.json", "copilot", 300)

	def _copilot_home(self):
		home = os.environ.get("COPILOT_HOME")
		return pathlib.Path(home).expanduser() if home else pathlib.Path.home() / ".copilot"

	def self_compaction_problem(self):
		"""Check the CLI settings that can prevent extension startup."""
		try:
			with open(str(self._copilot_home() / "settings.json"), encoding="utf-8") as f:
				settings = json.load(f)
			extensions = settings.get("extensions")
			if isinstance(extensions, dict) and extensions.get("enabled") is False:
				return "Copilot extensions are disabled (/extensions mode)"
			if settings.get("experimental") is True:
				return ""
		except (OSError, ValueError, AttributeError, RuntimeError):
			pass
		return "not possible: Copilot's experimental features are off (`/settings experimental on`), so the extension does not run"

	def _usage_db_path(self):
		"""Return the CLI's local session store."""
		return self._copilot_home() / "session-store.db"

	def usage_events(self, since):
		"""Return calls from the local store with cache tokens counted separately."""
		try:
			path = self._usage_db_path()
		except RuntimeError:
			return ()  # the process has no resolvable home directory
		return (row for row in self._usage_db_rows(path, since, self._read_usage) if row[1] >= since)

	def _read_usage(self, conn, since):
		"""Join usage counts to session directories, without loading transcripts."""
		# The text cutoff includes the previous date for timestamps written with an offset.
		day = (datetime.datetime.fromtimestamp(since, datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
		columns = {c[1] for c in conn.execute("PRAGMA table_info(assistant_usage_events)")}
		cost = "e.total_nano_aiu" if "total_nano_aiu" in columns else "NULL"
		rows = conn.execute(
			"SELECT COALESCE(e.event_id, e.rowid), e.created_at, e.session_id, s.cwd, e.model, "
			f"e.input_tokens, e.cache_write_tokens, e.output_tokens, e.cache_read_tokens, {cost} "
			"FROM assistant_usage_events e JOIN sessions s ON s.id = e.session_id WHERE e.created_at >= ?", (day,))
		for event, created, sid, cwd, model, inp, write, out, read, nano in rows:
			try:
				stamp = datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
				if stamp.tzinfo is None:
					stamp = stamp.replace(tzinfo=datetime.timezone.utc)
				stamp = stamp.timestamp()
				inp, write, out, read = (max(0, int(n or 0)) for n in (inp, write, out, read))
			except (AttributeError, ValueError, TypeError, OverflowError, OSError):
				continue
			if stamp >= since:
				usd = nano / 100_000_000_000 if type(nano) is int and nano >= 0 else None	# one AI credit = $0.01
				yield event, stamp, sid, cwd, model, max(0, inp - read - write), write, out, read, usd

	def _session_path(self, session_id):
		if isinstance(session_id, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", session_id):
			try:
				return str(self._copilot_home() / "session-state" / session_id / "events.jsonl")
			except RuntimeError:
				pass
		return ""

	def sniff_path(self, path):
		path = pathlib.Path(path)
		if path.name == "events.jsonl" and path.parent.parent.name == "session-state":
			return "copilot"

	def sniff_record(self, record):
		data = record.get("data")
		if record.get("type") == "session.start" and isinstance(data, dict) and "copilotVersion" in data:
			return "copilot"

	def _main_assistant(self, record, data):
		return (record.get("type") == "assistant.message" and not record.get("agentId")
		        and not data.get("parentToolCallId") and data.get("phase") != "commentary")

	def text_from_record(self, fmt, record, main_only):
		data = record.get("data") or {}
		if self._main_assistant(record, data) and isinstance(data.get("content"), str) and data["content"]:
			return (data["content"],)

	def ctx_from_record(self, fmt, record, main_only):
		data = record.get("data") or {}
		if record.get("agentId"):
			return None
		if record.get("type") == "session.compaction_complete" and data.get("success") is True:
			return (0,)  # the previous request belongs to a compacted context
		if record.get("type") == "session.usage_record":
			tokens = (data.get("usage") or {}).get("inputTokens")
			if type(tokens) is int and tokens > 0:
				return (tokens,)

	def ts_from_record(self, fmt, record, main_only):
		if record.get("type") == "session.usage_record" and not record.get("agentId"):
			return (self.P._iso_to_epoch(record.get("timestamp")),)

	def model_from_record(self, fmt, record, main_only):
		data = record.get("data") or {}
		if self._main_assistant(record, data) and isinstance(data.get("model"), str):
			return (data["model"],)

	def log_sources(self):
		try:
			return [(str(path), self.log_kind) for path in self._copilot_home().glob("session-state/*/events.jsonl")]
		except RuntimeError:
			return []

	def log_line(self, reader, raw, line):
		"""Index the original prompt and final visible answer in the shared log filters."""
		h = reader.helpers
		record = h.load(raw)
		kind, ts, data = record.get("type"), record.get("timestamp"), record.get("data")
		if not isinstance(data, dict):
			return
		if kind == "session.start" or kind == "session.resume":
			context = data.get("context") or {}
			if context.get("cwd"):
				reader.enter([context["cwd"]])
			return
		if kind == "session.context_changed" and data.get("cwd"):
			reader.enter([data["cwd"]])
			return
		cwd = reader.state.get("cwd")
		if not cwd:
			return
		if kind == "tool.execution_start" and data.get("toolName") in self.COMMAND_TOOLS:
			call = data.get("toolCallId")
			command = (data.get("arguments") or {}).get("command")
			if isinstance(call, str) and isinstance(command, str):
				pending = reader.state.setdefault("pending", {})
				pending[call] = reader.command(command, cwd, call)
				if len(pending) > 100:
					del pending[next(iter(pending))]
			return
		if kind == "tool.execution_complete":
			call = data.get("toolCallId")
			pending = reader.state.get("pending") or {}
			if isinstance(call, str) and call in pending:
				command = pending.pop(call)
				code = (data.get("shellExecution") or {}).get("exitCode")
				output = (data.get("result") or {}).get("content") or (data.get("error") or {}).get("message")
				output = output if isinstance(output, str) else ""
				if (data.get("success") is False or code not in (None, 0)
				    or (command and h.TESTCMD.search(command) and h.TESTBAD.search(output[:200000]))):
					reader.failed(ts, command, output, cwd, line, code)
			return
		if record.get("agentId") or data.get("parentToolCallId"):
			return
		text = data.get("content")
		if kind == "user.message" and not data.get("source") and isinstance(text, str):
			if data.get("delivery") == "queued" and not data.get("clientTurnId"):
				return  # the host queues Stop-hook corrections without a client turn
			match = h.BRIEF.search(text[:3000])
			if match:
				reader.take_job(match.group(1), cwd)
			elif not reader.state.get("job"):
				reader.add("author", ts, h.author_text(text), cwd, line)
		elif self._main_assistant(record, data) and isinstance(text, str):
			reader.add("agent" if reader.state.get("job") else "master", ts, text, cwd, line)

	def _cached_quota(self, path, quota, now, ttl):
		"""Return whether an attempt is recent and its still-valid normalized snapshot."""
		data = self.P.PC.state_files().read_json(path, default={}, kind=dict)
		try:
			age = now - data["fetched_at"]
			probe = data.get("probe")
			if not (0 <= age < quota._cache_limit(ttl) and isinstance(probe, dict) and self.quota_resets_ok(data, now)):
				probe = None
			return -ttl < age < ttl, probe
		except (KeyError, TypeError, ValueError):
			return False, None

	def quota_live(self, quota, state_dir, config, now, force_refresh=False):
		"""Cache only the CLI display. Worker readings are live and never shared across tokens."""
		if not state_dir:
			return None
		if os.environ.get("COPILOT_GITHUB_TOKEN"):
			if quota.cache_only():
				return None
			cli = self.P.PC.find_program("gh", ("$PATH",))
			probe, resets = self._request_quota(cli, quota) if cli else (None, [])
			if probe and self.quota_resets_ok({"reset_epochs": resets}, now):
				return dict(probe, source="github-cli-worker")
			return None
		name, _, ttl = self.QUOTA_CACHE
		path = os.path.join(state_dir, name)
		recent, probe = self._cached_quota(path, quota, now, ttl)
		if quota.cache_only():
			return probe
		cli = self.P.PC.find_program("gh", ("$PATH",))
		if not cli:
			return None
		if recent and not force_refresh:
			return probe
		try:
			with self.P.PC.state_files().locked(path, wait=0.05):
				recent, probe = self._cached_quota(path, quota, now, ttl)
				if recent and not force_refresh:
					return probe
				probe, resets = self._request_quota(cli, quota)
				entry = {"fetched_at": now, "probe": probe, "reset_epochs": resets, "error": probe is None}
				self.P.write_atomic(path, json.dumps(entry))
				return probe if self.quota_resets_ok(entry, now) else None
		except OSError:
			return None

	def _request_quota(self, cli, quota):
		"""Read only plan and allowance fields from the authenticated GitHub CLI."""
		projection = ("{copilot_plan,access_type_sku,quota_reset_date,quota_reset_date_utc,quota_snapshots:"
		              "(.quota_snapshots | if type == \"object\" then with_entries("
		              "select(.key == \"chat\" or .key == \"completions\" or .key == \"premium_interactions\") | "
		              "select(.value | type == \"object\")) | "
		              "map_values({entitlement,remaining,percent_remaining,unlimited,overage_permitted}) else null end)}")
		env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
		if env.get("COPILOT_GITHUB_TOKEN"):
			env["GH_TOKEN"] = env["COPILOT_GITHUB_TOKEN"]
		try:
			result = subprocess.run([cli, "api", "--hostname", "github.com", "/copilot_internal/user", "--jq", projection],
			                        capture_output=True, encoding="utf-8", timeout=3, env=env)
			if quota._auth_error(result.stderr, result.stdout):
				return self.login_required("github-cli"), []
			return self._parse_quota(json.loads(result.stdout)) if result.returncode == 0 else (None, [])
		except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
			return None, []

	def _parse_quota(self, data):
		"""Normalize only fields present in the undocumented allowance response."""
		if not isinstance(data, dict):
			return None, []
		plan = data.get("copilot_plan")
		plan = plan if isinstance(plan, str) and re.fullmatch(r"[\w-]{1,60}", plan) else ""
		free = data.get("access_type_sku") == "free_limited_copilot" or plan.lower() == "free"
		plan = "Free" if free else plan
		reset_date, reset_epoch = "", None
		for key in ("quota_reset_date_utc", "quota_reset_date"):
			value = data.get(key)
			if not isinstance(value, str):
				continue
			try:
				stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
				if stamp.tzinfo is None:
					stamp = stamp.replace(tzinfo=datetime.timezone.utc)
				reset_date, reset_epoch = stamp.date().isoformat(), stamp.timestamp()
				break
			except (ValueError, OSError, OverflowError):
				continue
		windows = {}
		snapshots = data.get("quota_snapshots")
		if isinstance(snapshots, dict):
			for key, label in (("chat", "Chat"), ("completions", "Completions"), ("premium_interactions", "Premium requests")):
				window = self._quota_window(snapshots.get(key), label)
				if window:
					windows[key] = window
		if not (plan or reset_date or windows):
			return None, []
		free_chat = free and not windows.get("premium_interactions", {}).get("entitlement")
		order = ("chat", "premium_interactions") if free_chat else ("premium_interactions", "chat")
		rem = next((windows[key]["remaining_pct"] for key in order if key in windows and windows[key]["remaining_pct"] is not None), None)
		parts = ([plan] if plan else []) + [w["detail"] for w in windows.values()]
		if reset_date:
			parts.append("Resets " + reset_date)
		return {"remaining_pct": rem, "window": "monthly", "resets_at": reset_date, "source": "github-cli",
		        "plan": plan, "windows": list(windows.values()), "detail": " · ".join(parts)}, [reset_epoch] if reset_epoch is not None else []

	def _quota_window(self, values, label):
		"""Describe one allowance, leaving excluded and unlimited snapshots without percentages."""
		if not isinstance(values, dict):
			return None
		ent, left, pct = (values.get(k) for k in ("entitlement", "remaining", "percent_remaining"))
		ent = ent if type(ent) is int and ent >= 0 else None
		left = left if type(left) is int and left >= 0 else None
		pct = round(pct, 1) if type(pct) in (int, float) and 0 <= pct <= 100 and math.isfinite(pct) else None
		unlimited, overage = (values.get(k) for k in ("unlimited", "overage_permitted"))
		if unlimited is True:
			text, pct = "Unlimited", None
		elif ent == 0 and left in (0, None):
			text, pct = "Not included", None
		elif left is not None:
			text = "{:,} / {:,} remaining".format(left, ent) if ent is not None else "{:,} remaining".format(left)
			if pct is None and ent:
				pct = round(min(1, left / ent) * 100, 1)
		elif pct is not None:
			text = "{:g}% remaining".format(pct)
		elif ent is not None:
			text = "{:,} included".format(ent)
		elif type(overage) is bool:
			text = ""
		else:
			return None
		if type(overage) is bool:
			text += (" · " if text else "") + ("Overage on" if overage else "Overage off")
		return {"window": label, "remaining_pct": pct, "remaining": left, "entitlement": ent,
		        "unlimited": unlimited is True, "overage_permitted": overage if type(overage) is bool else None,
		        "detail": label + ": " + text}

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL) is the Copilot CLI."""
		if n == "copilot":
			return True
		if n == "gh" and tail and tail[0] == "copilot":
			return True
		return n in ("node", "bun") and any(re.search(r"/(@github/)?copilot([/.]|$)", t) for t in tail)

	def detect_protocol(self, data):
		"""Return "copilot" when the hook payload DATA has the Copilot shape, else None."""
		if "copilot_version" in data or data.get("hook_event_name") in (
			"preToolUse", "postToolUse", "sessionStart", "userPromptSubmitted",
			"agentStop", "preCompact", "subagentStart", "subagentStop"):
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
		if "toolResult" in data and "tool_response" not in data:
			norm["tool_response"] = data.get("toolResult")
		if data.get("initialPrompt") and not data.get("prompt"):
			norm["prompt"] = data.get("initialPrompt")

		if isinstance(data.get("transcriptPath"), str) and data["transcriptPath"]:
			norm.setdefault("transcript_path", data["transcriptPath"])
		elif any(k in data for k in ("prompt", "initialPrompt", "source", "stopReason")):
			path = self._session_path(norm.get("session_id"))
			if path:
				norm.setdefault("transcript_path", path)
		if not data.get("hook_event_name"):
			if "source" in data or "initialPrompt" in data:
				norm["hook_event_name"] = "SessionStart"
			elif "trigger" in data:
				norm["hook_event_name"] = "PreCompact"
			elif "agentName" in data:
				norm["hook_event_name"] = "SubagentStop" if "response" in data else "SubagentStart"
		for event, canonical in (("sessionStart", "SessionStart"), ("subagentStart", "SubagentStart"),
		                         ("subagentStop", "SubagentStop"), ("preCompact", "PreCompact")):
			if norm.get("hook_event_name") == event:
				norm["hook_event_name"] = canonical

	def hook_agent_id(self, data):
		agent = data.get("agent_id") or data.get("agentId")
		return agent if isinstance(agent, str) else ""

	def emit_context(self, protocol, event_name, text):
		"""Native context replies use top-level additionalContext."""
		if event_name not in ("SessionStart", "SubagentStart", "UserPromptSubmit", "userPromptSubmitted", "PostToolUse", "postToolUse"):
			return super().emit_context(protocol, event_name, text)
		if text:
			print(json.dumps({"additionalContext": text}))
		return 0

	@staticmethod
	def _require_approval(answer, guard):
		if answer.get("permissionDecision") != "allow":
			raise ValueError(answer.get("permissionDecisionReason") or "no approval from " + guard)

	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Answer a PreToolUse hook in the Copilot format; returns the exit code (0)."""
		if denied_reason:
			print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason": denied_reason}))
		else:
			print(json.dumps({"permissionDecision": "allow"}))
		return 0


	AGENT_STARTUP = "response"
	AGENT_OPT_IN = True
	AGENT_RELATIVE_PATHS = True
	AGENT_SESSION_KEY = "SESSION"
	AGENT_REQUIRES_STATUS = True
	AGENT_KEEPS_LOGS = True
	AGENT_MAIL = "hook"
	AGENT_MAIL_EVENTS = ("postToolUse",)
	AGENT_OUTPUTS = ("copilot.stderr.log",)
	QUOTA_ALWAYS_REFRESH = True
	QUOTA_HINT = "The GitHub CLI account may differ from the worker's. Allowance is advisory. Using Auto."
	_WORK_HOME = "copilot-home"

	def agent_writable_files(self, text, root, work, job, default):
		"""Native grants require a whole WRITE line with one project-relative file."""
		base = pathlib.Path(root).resolve()
		files = []
		for line in text.splitlines():
			match = re.fullmatch(r"WRITE: ([\w.@+#-]+(?:/[\w.@+#-]+)*)", line)
			if match and ".." not in match[1].split("/"):
				path = base / match[1]
				if path.parent.is_dir() and not path.is_dir() and path.resolve() == path:
					files.append(str(path))
		return files

	def agent_executable(self, program):
		return self.P.PC.find_program(program, ("$PATH", "$PACKAGES", "~/.local/bin", "~/AppData/Roaming/npm"))

	def agent_quota_advisory(self, source, *, saved=False):
		"""Only a live probe using the current worker token identifies the worker's GitHub account."""
		if source == "github-cli" or saved and source == "github-cli-worker":
			return True
		return source in ("github-cli-worker", "local-stats", None) and not os.environ.get("COPILOT_GITHUB_TOKEN")

	def quota_extra(self, quota, state_dir, config, now):
		return "GitHub CLI account" if self.agent_quota_advisory(None) else ""

	def agent_quota_refusal(self, quota):
		"""Completions cannot fund an agent. Free accounts can have no premium entitlement."""
		if self.agent_quota_advisory(quota.get("source")):
			return ""
		windows = {w.get("window"): w for w in quota.get("windows", [])}
		premium = windows.get("Premium requests", {})
		w = windows.get("Chat", {}) if quota.get("plan") == "Free" and not premium.get("entitlement") else premium
		if w.get("unlimited"):
			return ""
		left = w.get("remaining_pct")
		if w.get("remaining") == 0 or quota.get("remaining_pct") == 0 or left is not None and left <= 2:
			why = "exhausted" if not left or w.get("remaining") == 0 else "at %g%%, launch refused" % left
			return "Copilot %s %s. Reset: %s" % (w.get("window", "allowance"), why, quota.get("resets_at") or "unknown")
		if "source" in quota and (quota["source"] != "github-cli-worker" or w.get("remaining") is None and w.get("remaining_pct") is None):
			return "Copilot allowance unknown. Check the GitHub CLI sign-in and monthly allowance."
		return ""

	def agent_command(self, config, root, work, index, report, model=None, effort=None):
		args = ["copilot", "--output-format", "json", "--no-ask-user", "--no-auto-update", "--sync-session=off",
		        "--no-custom-instructions", "--disable-builtin-mcps", "--disallow-temp-dir",
		        "--available-tools", "view", "glob", "grep", "rg", "create", "edit", "apply_patch",
		        "powershell" if self.P.PC.is_windows() else "bash"]
		if model and model != "auto":
			if not re.fullmatch(r"[a-zA-Z0-9][\w.-]*", model):
				raise ValueError("Copilot requires a GitHub model ID")
			args += ["--model", model]
		return args + self.effort_args(model, effort)

	def agent_resume(self, args, session, effort):
		import uuid
		if str(uuid.UUID(session)) != session:
			raise ValueError("invalid Copilot session ID")
		return args + ["--resume", session] + self.effort_args(None, effort)

	def agent_plan_args(self, args, quota):
		"""Free uses automatic selection, including after a plan change."""
		if self.agent_quota_advisory(quota.get("source")) or quota.get("plan") in ("Free", "", None):
			args = list(args)
			for flag in ("--model", self.EFFORT_FLAG):
				if flag in args:
					i = args.index(flag)
					del args[i:i + 2]
		return args

	def agent_environment(self, env, config):
		"""Use only GitHub account routing, without inherited custom providers or permission flags."""
		env = {k: v for k, v in env.items() if not k.upper().startswith(("COPILOT_", "GITHUB_COPILOT_"))
		       or k in ("COPILOT_GITHUB_TOKEN", "COPILOT_CACHE_HOME")}
		env.update(COPILOT_HOME=os.path.join(env["SMK_AGENT_WORK"], self._WORK_HOME), COPILOT_AUTO_UPDATE="false",
		           COPILOT_DISABLE_LOGIN_SHELL_ENV="1", COPILOT_PLUGIN_DIR_ONLY="true", COPILOT_TELEMETRY_DISABLED="true")
		return env

	@staticmethod
	def _permissions(root, work, home, env):
		"""Scope native grants independently of the kit checks, including when a host times out a hook."""
		def pattern(path):
			value = pathlib.Path(path).absolute().as_posix()
			if any(c in value for c in "*?[],()\r\n"):
				raise ValueError("Copilot cannot scope write permissions to this path: " + value)
			return value
		args = ["--deny-tool=write(%s/**)" % pattern(home), "--allow-tool=write(%s/**)" % pattern(work)]
		dirs = {str(work)}
		for name in env["SESSION_MASTER_MAY_WRITE"].split(os.pathsep):
			if name:
				args.append("--allow-tool=write(%s)" % pattern(name))
				dirs.add(os.path.dirname(name))
		for directory in sorted(dirs):
			if not pathlib.Path(directory).resolve().is_relative_to(pathlib.Path(root).resolve()):
				args += ["--add-dir", directory]
		return args

	def _prepare_worker(self, root, env, prompt, status, session, proof):
		import sys
		script = pathlib.Path(__file__).resolve().parents[1] / "hooks" / "copilot_worker.py"
		home = pathlib.Path(env["COPILOT_HOME"])
		hooks = home / "hooks"
		if session and not (home / "session-state" / session / "events.jsonl").is_file():
			raise ValueError("saved Copilot session is missing from this job")
		if any(os.path.lexists(home / n) for n in ("providers.json", "settings.json", "permissions-config.json", "mcp-config.json")):
			raise ValueError("unexpected provider or permission settings in Copilot job home")
		hooks.mkdir(exist_ok=True)
		path = hooks / "session-master.json"
		if hooks.is_symlink() or any(p != path for p in hooks.glob("*.json")):
			raise ValueError("unexpected hooks in Copilot job home")
		entries = {}
		for event in ("sessionStart", "preToolUse", "postToolUse"):
			argv = ["-I", str(script), event, str(root), str(proof), str(prompt), str(status), session or "-"]
			entries[event] = [dict(type="command", exec=sys.executable, args=argv, timeoutSec=60)]
		self.P.write_atomic(str(path), json.dumps(dict(version=1, hooks=entries)))
		return [sys.executable, "-I", str(script), "probe", *argv[3:]]

	@staticmethod
	def _diagnostic(text):
		"""Only fixed categories may leave memory, even for an unfamiliar account or token format."""
		from smk.project.masking import mask
		text = mask(text)
		if re.search(r"rate.?limit|HTTP 429|session limit reached", text, re.I):
			return "rate limit"
		if re.search(r"quota|premium requests|credits? (?:limit|exhausted)|usage limit", text, re.I):
			return "quota exhausted"
		if re.search(r"login|sign.in|authenticat|HTTP 40[13]", text, re.I):
			return "authentication failed"
		return "CLI diagnostic" if text.strip() else ""

	def _response(self, log, output=None):
		"""Read only the CLI's own terminal result and final main-agent message."""
		import io
		answer, model, error, result = "", "", "", {}
		with log.open(encoding="utf-8", errors="replace") if output is None else io.StringIO(output.decode("utf-8", "replace")) as lines:
			for line in lines:
				if line.startswith("session-master: variables left out"):
					continue
				row = json.loads(line)
				event, data = row["type"], row.get("data") or {}
				if event == "result":
					if result:
						raise ValueError("duplicate Copilot result")
					result = row
				elif event == "session.error":
					error = self._diagnostic(" ".join(str(data[k]) for k in ("errorType", "message") if data.get(k)))
				elif self._main_assistant(row, data) and not data.get("agentId"):
					answer, model = data.get("content"), data.get("model")
		if output is not None and result:
			sid = result.get("sessionId")
			if isinstance(sid, str) and re.fullmatch("[0-9a-f-]{36}", sid):
				with log.open("a", encoding="utf-8") as out:
					if isinstance(model, str) and re.fullmatch(r"[\w.-]+", model):
						print(json.dumps(dict(type="assistant.message", data=dict(model=model))), file=out)
					print(json.dumps(dict(type="result", sessionId=sid, exitCode=result.get("exitCode") if type(result.get("exitCode")) is int else 1)), file=out)
		return result, model, answer, error

	def recover_session(self, work):
		try:
			result, model, _, _ = self._response(work / "copilot.log")
			return dict(agent_id=result["sessionId"], observed_model=model)
		except (OSError, ValueError, KeyError, TypeError, AttributeError):
			return {}

	def _worker_usage(self, home, sid):
		"""Each database event is one API request. CLI summaries include all earlier turns on resume."""
		return {row[0]: row for row in self.managed_usage(home.parent, 0) if row[2] == sid}

	def managed_usage(self, work, since):
		path = pathlib.Path(work) / self._WORK_HOME / "session-store.db"
		return (row for row in self._usage_db_rows(path, since, self._read_usage, cache_rows=False) if row[1] >= since)

	def review_overrun(self, project_dir, session_id, log_path, compaction_log, limit):
		"""An absent transcript or token count is never evidence of a clean review."""
		home = pathlib.Path(log_path).parent / self._WORK_HOME
		if session_id and re.fullmatch("[0-9a-f-]{36}", session_id):
			try:
				with (home / "session-state" / session_id / "events.jsonl").open(encoding="utf-8") as lines:
					started = pending = False
					for line in lines:
						row = json.loads(line)
						if row.get("agentId"):
							continue
						event = row["type"]
						started |= event == "session.start"
						if event == "session.compaction_start":
							pending = True
						elif event == "session.compaction_complete" and row["data"]["success"] is False:
							pending = False
						elif event.startswith("session.compaction"):
							return "compacted", "Copilot session compaction"
					if pending:
						return "unknown", "Copilot compaction outcome unavailable"
				rows = self._worker_usage(home, session_id)
				if started and rows:
					last = max(rows.values(), key=lambda r: r[1])
					size = last[5] + last[6] + last[8]
					if limit and size >= limit:
						return "limit", "ended at %d of %d tokens" % (size, limit)
					if size:
						return "clean", ""
			except (OSError, ValueError, TypeError, KeyError, AttributeError):
				pass
		return "unknown", "Copilot session or context size unavailable"

	def run_agent(self, args, root, env, prompt, report, log, status, kind, session, record, deadline, check_quota, stop):
		"""Start a guarded prompt, or resume one exact session under the same job and deadline."""
		import shutil
		import sys
		import time
		pc = self.P.PC
		stats = dict(tokens=None, status="FAILED")
		home = pathlib.Path(env["COPILOT_HOME"])
		if home.is_symlink() or home.resolve().parent != log.parent.resolve():
			raise ValueError("invalid Copilot job home")
		home.mkdir(mode=0o700, exist_ok=True)
		before = self._worker_usage(home, session) if session else {}
		args = args + self._permissions(root, log.parent, home, env)
		err = log.parent / self.AGENT_OUTPUTS[0]
		old = pathlib.Path(status).read_bytes() if os.path.isfile(status) else b""
		proof = pathlib.Path(self.P.temp_folder(root, "proof", dir=home))
		try:
			key = proof.name.rsplit("-", 1)[-1]	# only the random suffix, never the project name
			args += ["-p", "Follow Verified kit assignment %s from session start. If missing, use no tools and reply only GUARD_MISSING." % key]
			try:
				probe = self._prepare_worker(root, env, prompt, status, session, proof)
				with pc.owned_process(probe, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
					reply, _ = pc.wait_worker(proc, deadline, stop, capture=True)
					if proc.returncode or reply.strip() != b"ready":
						raise ValueError("kit guards did not confirm readiness")
			except subprocess.TimeoutExpired:
				return 124, {}, dict(stats, status="TIMEOUT")
			except (OSError, ValueError, subprocess.SubprocessError) as exc:
				print("copilot: guard preflight failed:", exc, file=sys.stderr)
				return 1, {}, stats
			seen = None

			def observe():
				nonlocal seen
				stop()
				if not seen:
					for marker in proof.iterdir():
						if marker.is_dir() and re.fullmatch("[0-9a-f-]{36}", marker.name):
							seen = marker.name
							record(agent_id=seen)
							break

			stop()
			try:
				if time.monotonic() >= deadline:
					raise subprocess.TimeoutExpired(args, 0)
				with pc.owned_process(args, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
					record(worker_pid=proc.pid)
					output, errors = pc.wait_worker(proc, deadline, observe, capture=True)
					rc = pc.exit_code(proc.returncode)
			except subprocess.TimeoutExpired:
				print("copilot: time limit reached", file=sys.stderr)
				return 124, {}, dict(stats, status="TIMEOUT")
			diagnostic = self._diagnostic(errors.decode("utf-8", "replace"))
			self.P.write_atomic(str(pc.checked_write_path(err)), diagnostic.encode())
			try:
				result, model, answer, error = self._response(log, output)
			except (ValueError, TypeError, AttributeError, KeyError):
				if diagnostic not in ("rate limit", "quota exhausted"):
					print("copilot: malformed JSON response", file=sys.stderr)
					return rc or 1, {}, dict(stats, status="BROKEN_JSON")
				result, error = {}, diagnostic
			sid = result.get("sessionId")
			quota_stop = False
			if rc or result.get("exitCode") != 0:
				error = diagnostic if diagnostic in ("rate limit", "quota exhausted") else error or diagnostic
				if error in ("rate limit", "quota exhausted"):
					reset = ""
					if error == "quota exhausted" and os.environ.get("COPILOT_GITHUB_TOKEN"):
						try:
							reset = check_quota(self.NAME).get("resets_at")
						except ValueError as exc:
							date = re.search(r"\b\d{4}-\d\d-\d\d\b", str(exc))
							reset = date[0] if date else ""
					print("copilot: quota stop: %s. Reset: %s" % (error, reset or "unknown"), file=sys.stderr)
					quota_stop = True
			if not isinstance(sid, str) or not re.fullmatch("[0-9a-f-]{36}", sid) or (session or seen) and sid != (session or seen) or not (proof / sid).is_dir():
				if quota_stop:
					return 3, {}, dict(stats, status="QUOTA")
				if error:
					print("copilot: " + error, file=sys.stderr)
				print("copilot: no verified kit hook for this session; check the CLI and job log", file=sys.stderr)
				return rc or 1, {}, stats
		finally:
			shutil.rmtree(proof)
		observed = dict(agent_id=sid)
		if isinstance(model, str) and model:
			observed["observed_model"] = model
		record(**observed)
		usage = self._worker_usage(home, sid)
		rows = [r for key, r in usage.items() if key not in before]
		if rows:
			inp, write, out, read = (sum(r[i] for r in rows) for i in (5, 6, 7, 8))
			stats.update(tokens=inp + write + out, input_tokens=inp, cache_write_tokens=write, output_tokens=out, cache_read_tokens=read)
			print("copilot: %d model requests this run" % len(rows), file=sys.stderr)
			if all(r[9] is not None for r in rows):
				print("copilot: %.6f AI credits this run" % (100 * sum(r[9] for r in rows)), file=sys.stderr)
		premium = result["usage"].get("premiumRequests") if isinstance(result.get("usage"), dict) else None
		if type(premium) in (int, float):
			print("copilot: %g nominal premium requests reported for the session" % premium, file=sys.stderr)
		if quota_stop:
			return 3, observed, dict(stats, status="QUOTA")
		if rc or result.get("exitCode") != 0:
			print("copilot: " + (error or "CLI failed"), file=sys.stderr)
			return rc or 1, observed, stats
		if isinstance(answer, str) and answer.strip():
			self.P.write_atomic(str(report), answer.encode())
		new = pathlib.Path(status).read_bytes() if os.path.isfile(status) else b""
		end = new.rstrip().splitlines()[-1:] if new != old else []
		if not isinstance(answer, str) or not answer.strip() or end != [b"STATUS: DONE"]:
			print("copilot: missing final answer or fresh STATUS: DONE", file=sys.stderr)
			reason = re.fullmatch(rb"STATUS: (BLOCKED|FAILED|HANDOFF|STOPPED|PARTIAL|CANCELLED|PAUSED|WAITING)", end[0]) if end else None
			return 3, observed, dict(stats, status=reason[1].decode() if reason else "UNFINISHED")
		return 0, observed, dict(stats, status="SUCCESS")


PROVIDER = CopilotProvider()

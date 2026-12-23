#!/usr/bin/env python3
"""GitHub Copilot CLI: every Copilot-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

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

from provider_base import Provider


class CopilotProvider(Provider):
	"""The GitHub Copilot CLI provider."""

	NAME = "copilot"
	LABEL = "GitHub Copilot CLI"
	CHART_LABEL = "GitHub Copilot CLI"
	HOOKS_FILE = ".github/hooks/session-master.json"
	BINS = ("copilot",)
	LOGIN_COMMAND = "gh auth login"
	DIRS = ("~/.copilot", "~/.config/gh-copilot")
	ENVS = ("COPILOT_SESSION_ID", "GITHUB_COPILOT_SESSION_ID")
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
	TOOL_ALIASES = {"bash": "Bash", "edit": "Edit", "create": "Write", "view": "Read"}
	COMMAND_TOOLS = ("bash",)	# tool names whose arguments hold the shell command
	FILE_TOOLS = ("edit", "create", "view")	# tool names whose arguments hold a file path
	QUOTA_CACHE = ("copilot-quota-cache.json", "copilot", 300)

	def self_compaction_problem(self):
		"""Extensions run only with the experimental features of the user's Copilot settings."""
		folder = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
		try:
			with open(os.path.join(folder, "settings.json"), encoding="utf-8") as f:
				if json.load(f).get("experimental") is True:
					return ""
		except (OSError, ValueError, AttributeError):
			pass
		return "not possible: Copilot's experimental features are off (`/settings experimental on`), so the extension does not run"

	def _usage_db_path(self):
		"""Return the CLI's local session store."""
		return pathlib.Path.home() / ".copilot" / "session-store.db"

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
		rows = conn.execute(
			"SELECT COALESCE(e.event_id, e.rowid), e.created_at, e.session_id, s.cwd, e.model, "
			"e.input_tokens, e.cache_write_tokens, e.output_tokens, e.cache_read_tokens "
			"FROM assistant_usage_events e JOIN sessions s ON s.id = e.session_id WHERE e.created_at >= ?", (day,))
		for event, created, sid, cwd, model, inp, write, out, read in rows:
			try:
				stamp = datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
				if stamp.tzinfo is None:
					stamp = stamp.replace(tzinfo=datetime.timezone.utc)
				stamp = stamp.timestamp()
				inp, write, out, read = (max(0, int(n or 0)) for n in (inp, write, out, read))
			except (AttributeError, ValueError, TypeError, OverflowError, OSError):
				continue
			if stamp >= since:
				yield event, stamp, sid, cwd, model, max(0, inp - read - write), write, out, read, None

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
		"""Read the Copilot allowance, refreshing at most once per five minutes for this state folder."""
		if not state_dir:
			return None
		name, _, ttl = self.QUOTA_CACHE
		path = os.path.join(state_dir, name)
		recent, probe = self._cached_quota(path, quota, now, ttl)
		if quota.cache_only():
			return probe
		cli = self.P.PC.find_program("gh", ("$PATH",))
		if not cli:
			return None
		if recent:
			return probe
		try:
			with self.P.PC.state_files().locked(path, wait=0.05):
				recent, probe = self._cached_quota(path, quota, now, ttl)
				if recent:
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
		order = ("chat", "completions", "premium_interactions") if free else ("premium_interactions", "chat", "completions")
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
		if "toolResult" in data and "tool_response" not in data:
			norm["tool_response"] = data.get("toolResult")
		if data.get("initialPrompt") and not data.get("prompt"):
			norm["prompt"] = data.get("initialPrompt")

	def emit_context(self, protocol, event_name, text):
		"""A sessionStart answer is read from the top-level `additionalContext` only; other events use the default format. Returns 0."""
		if event_name != "SessionStart":
			return super().emit_context(protocol, event_name, text)
		if text:
			print(json.dumps({"additionalContext": text}))
		return 0

	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Answer a PreToolUse hook in the Copilot format; returns the exit code (0)."""
		if denied_reason:
			print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason": denied_reason}))
		else:
			print(json.dumps({"permissionDecision": "allow"}))
		return 0


PROVIDER = CopilotProvider()

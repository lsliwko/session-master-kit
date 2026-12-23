#!/usr/bin/env python3
"""OpenCode: every OpenCode-specific constant and function of the kit (interface and defaults: Provider in providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import base64
import json
import math
import os
import pathlib
import re
import socket
import sqlite3
import time
import urllib.parse

from provider_base import Provider


class OpencodeProvider(Provider):
	"""The OpenCode provider."""

	NAME = "opencode"
	LABEL = "OpenCode"
	CHART_LABEL = "OpenCode"
	HOOKS_FILE = ".opencode/opencode.json"
	BINS = ("opencode",)
	BIN_DIRS = ("$PATH", "$PACKAGES", "~/.opencode/bin")
	DIRS = ("~/.local/share/opencode", "~/.config/opencode")
	ENVS = ("OPENCODE_SESSION_ID",)
	SESSION_ENVS = ENVS
	SESSION_ID_ENVS = ENVS
	SUBAGENT_CLI = "opencode run"
	EFFORT_LEVELS = ("low", "medium", "high", "max")
	TIERS = {"top": "opencode/deepseek-v4.1-flash-free", "mid": "opencode/hy4-flash-free", "light": "opencode/muse-ember-1.1-free",
	         "deep": "opencode/deepseek-v4.1-flash-free"}	# free models only; a saved tier replaces each default
	SKILL_PATH = ".opencode/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "OpenCode"
	COMPACT_COMMAND = "/compact"
	SELF_COMPACT = "plugin"
	SELF_COMPACT_REASON = ""
	SELF_COMPACT_FILES = (("templates/smk-self-compact/opencode", ".opencode/plugins/smk-self-compact", ("index.js",)),)
	CACHE_TTL_NOTE = "not written by the kit: providers.<id>.settings.cache.ttl in opencode.jsonc sets one lifetime for master and sub-agents"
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
	QUOTA_UNKNOWN_LABEL = "No published limit"

	def _service_file(self):
		"""Return the file in which the OpenCode background service names its address."""
		state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
		return os.path.join(state, "opencode", "service.json")

	def self_compaction_problem(self):
		"""The call goes to the background service; a session of a stand-alone server cannot be reached."""
		try:
			with open(self._service_file(), encoding="utf-8") as f:
				url = urllib.parse.urlsplit(json.load(f)["url"])
			socket.create_connection((url.hostname, url.port), 1).close()
			return ""
		except (OSError, ValueError, KeyError, TypeError, AttributeError):
			return "not possible: no OpenCode background service is running (service.json)"

	def self_compact(self, session_id, nudge, min_tokens, still_wanted, done, ours):
		"""Compact SESSION_ID on the background service when its newest answer ends with the marker, then prompt NUDGE once."""
		import urllib.request	# here: no other command pays for the network modules

		direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))	# the service is local: never through a proxy

		def api(path, body=None, timeout=30):
			"""GET PATH, or POST BODY to it; return the answer's "data"."""
			request = urllib.request.Request(service["url"].rstrip("/") + path, None if body is None else json.dumps(body).encode(), head)
			with direct.open(request, timeout=timeout) as response:
				raw = response.read()
			return json.loads(raw).get("data") if raw else None

		base = "/api/session/" + urllib.parse.quote(str(session_id), safe="")
		try:
			with open(self._service_file(), encoding="utf-8") as f:
				service = json.load(f)
			head = {"Content-Type": "application/json"}
			if service.get("password"):
				head["Authorization"] = "Basic " + base64.b64encode(("opencode:%s" % service["password"]).encode()).decode()
			session = api(base)
			if session.get("parentID") or not ours(session["location"]["directory"]):
				return False	# a sub-agent's session, or one of another project
			newest = next((m for m in api(base + "/message?order=desc&limit=20") if m.get("type") in ("user", "assistant", "compaction")), {})
			text = "".join(c.get("text", "") for c in newest.get("content") or () if c.get("type") == "text")
			if newest.get("type") != "assistant" or not self.asks_compaction(text):
				return False
		except Exception:	# whether this answer asked is not known: no line for it
			return False
		used = newest.get("tokens") or {}
		cache = used.get("cache") or {}
		if sum(n or 0 for n in (used.get("input"), cache.get("read"), cache.get("write"))) < min_tokens:
			return "the context is still small"
		if not still_wanted():
			return False
		# an id of our own, ordered by time as the server's are, marks the compaction as asked for by the session
		link = "msg_%012xsmkself%s" % ((int(time.time() * 1000) * 0x1000) & 0xffffffffffff, os.urandom(4).hex())
		api(base + "/compact", {"id": link})
		api("/api/experimental/session/%s/wait" % urllib.parse.quote(str(session_id), safe=""), {}, timeout=600)
		status = api(base + "/message/" + link).get("status")
		if status != "completed":
			raise RuntimeError("the compaction ended %s" % status)
		done(link)
		api(base + "/prompt", {"text": nudge})
		return True

	def effort_args(self, model, effort):
		"""Select reasoning effort as the model variant for this run."""
		return ["--model", model.partition("#")[0] + "#" + effort] if effort else []

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL) is OpenCode."""
		if n in ("opencode", "opencode-cli"):
			return True
		return n in ("node", "bun") and any(re.search(r"/opencode(?:-ai)?([/.]|$)", t) for t in tail)

	def is_free_model(self, model):
		"""Return True when MODEL is an OpenCode free model: "opencode/<name>-free" or any name ending ":free"."""
		m = (model or "").strip()
		return bool(m) and ((m.startswith("opencode/") and m.endswith("-free")) or Provider.is_free_model(self, m))

	def _usage_db_path(self):
		"""Return the OpenCode database under the host's XDG data folder."""
		return pathlib.Path(self.P.PC.user_data_dir()) / "opencode" / "opencode.db"

	def usage_events(self, since):
		"""Return per-message usage from the available SQLite schemas."""
		return (row for stamp, _code, row in self._usage_db_rows(self._usage_db_path(), since, self._read_usage)
		        if stamp >= since and row is not None)

	def quota_offline(self, quota, now):
		"""Report a recent HTTP 429 until a later successful message or the end of the lookback."""
		cut = now - 3600
		rows = self._usage_db_rows(self._usage_db_path(), cut, self._read_usage)
		latest = max(((stamp, code == 429) for stamp, code, row in rows
		              if cut <= stamp <= now and (code == 429 or (code is None and row is not None))), default=None)
		if latest and latest[1]:
			return {"remaining_pct": None, "status": "exhausted", "unknown_label": "Rate limited", "window": "limit",
			        "resets_at": "", "source": "opencode-sqlite-error", "detail": "Recent HTTP 429 recorded by OpenCode"}
		return None

	def quota_native(self, quota, state_dir, config, now, force_refresh=False):
		"""Use the recorded rate-limit signal when available."""
		return self.quota_offline(quota, now), ""

	def _openrouter_key(self):
		"""Read the active API key without retaining credential rows in the usage cache."""
		def read(conn, since):
			"""Restrict the query to active OpenRouter credentials."""
			return conn.execute("SELECT value FROM credential WHERE integration_id='openrouter' AND active=1")

		path = self._usage_db_path()
		for (value,) in self._usage_db_rows(path, 0, read, cache_rows=False):
			try:
				entry = json.loads(value)
			except (TypeError, ValueError, RecursionError):
				continue
			if isinstance(entry, dict) and entry.get("type") == "key" and isinstance(entry.get("key"), str) and entry["key"]:
				return entry["key"]
		auth = self.P.PC.state_files().read_json(path.with_name("auth.json"), {}, dict)
		entry = auth.get("openrouter")
		if isinstance(entry, dict) and entry.get("type") in ("api", "key") and isinstance(entry.get("key"), str):
			return entry["key"]
		return ""

	def _openrouter_counts(self, data):
		"""Select only valid integer request counts from an API response or cache entry."""
		if isinstance(data, dict):
			left, limit = data.get("remaining"), data.get("limit")
			if type(left) is int and type(limit) is int and 0 <= left <= limit:
				return {"remaining": left, "limit": limit}
		return {}

	def _openrouter_request(self, key):
		"""Fetch the UTC daily allowance. Discard all response metadata and transport diagnostics."""
		try:
			with self.P.PC.urlopen_https("https://openrouter.ai/api/v1/key", timeout=3,
			                             headers={"Authorization": "Bearer " + key}) as response:
				data = json.loads(response.read(65536))
			return self._openrouter_counts(data["data"]["free_model_daily_requests"])
		except Exception:
			# Transport exceptions may contain request headers.
			return {}

	def quota_extra(self, quota, state_dir, config, now):
		"""Show the OpenRouter daily allowance independently of OpenCode's own quota."""
		settings = (config or {}).get("provider_quotas")
		if not state_dir or (isinstance(settings, dict) and settings.get("openrouter_free_requests") is False):
			return ""
		path = str(pathlib.Path(state_dir) / "openrouter-free-requests.json")
		files = self.P.PC.state_files()
		try:
			with files.locked(path, wait=0.05):
				entry = files.read_json(path, {}, dict)
				stamp = entry.get("fetched_at")
				if type(stamp) in (int, float) and -600 < now - stamp < 600:
					# Never display yesterday's allowance or bypass the cooldown at UTC midnight.
					counts = self._openrouter_counts(entry) if stamp <= now and stamp // 86400 == now // 86400 else {}
				else:
					if quota.cache_only():
						return ""
					key = self._openrouter_key()
					if not key or not re.fullmatch(r"[!-~]+", key):
						return ""
					# Reserve the interval before sending, including failed and interrupted requests.
					self.P.write_atomic(path, json.dumps({"fetched_at": now}))
					counts = self._openrouter_request(key)
					if counts:
						self.P.write_atomic(path, json.dumps(dict(counts, fetched_at=now)))
		except (OSError, ValueError, OverflowError, RecursionError):
			return ""
		if not counts:
			return ""
		return "OpenRouter free requests: {remaining} of {limit} left today".format(**counts)

	def _json_extract(self, raw, *keys):
		"""Fallback for SQLite builds without JSON functions, projecting only the requested keys."""
		try:
			data = json.loads(raw)
		except (TypeError, ValueError, RecursionError):
			data = {}
		values = []
		for key in keys:
			value = data
			for part in key[2:].split("."):
				value = value.get(part) if isinstance(value, dict) else None
			values.append(value if type(value) in (int, float, str) else None)
		return values[0] if len(values) == 1 else json.dumps(values)

	def _setup_json(self, conn):
		"""Register the projection fallback when SQLite was built without JSON support."""
		try:
			conn.execute("SELECT json_extract('{}', '$.id')").fetchone()
			return "CASE WHEN json_valid({0}) THEN {0} END"
		except sqlite3.OperationalError as exc:
			if "no such function" not in str(exc).lower():
				raise
			conn.create_function("json_extract", -1, self._json_extract)
			return "{0}"

	def _read_usage(self, conn, since):
		"""Project assistant metadata only. Prefer the current record when a message exists in both layouts."""
		tables = {row[0] for row in conn.execute(
			"SELECT name FROM sqlite_master WHERE type='table' AND name IN ('session_v2','session_message','session','message')")}
		data = self._setup_json(conn).format("m.data")
		seen = set()
		for session, message, provider_key, model_key, role, modern in (
			("session_v2", "session_message", "$.model.providerID", "$.model.id", "m.type", True),
			("session", "message", "$.providerID", "$.modelID", "json_extract({}, '$.role')".format(data), False),
		):
			if not {session, message}.issubset(tables):
				continue
			rows = conn.execute(
				f"SELECT m.id, m.time_created, m.session_id, s.directory, json_extract({data}, ?, ?, "
				"'$.tokens.input', '$.tokens.cache.write', '$.tokens.output', '$.tokens.cache.read', '$.tokens.reasoning', '$.cost', "
				"'$.error.status', '$.error.data.statusCode') "
				f"FROM {message} m JOIN {session} s ON s.id = m.session_id WHERE m.time_created >= ? AND {role} = 'assistant'",
				(provider_key, model_key, int(since * 1000)))
			for mid, millis, sid, cwd, payload in rows:
				if payload is None or (sid, mid) in seen:
					continue
				if not isinstance(millis, (int, float)) or not math.isfinite(millis):
					continue
				pid, model, inp, write, out, read, reasoning, cost, status, legacy_status = json.loads(payload)
				code = status if status is not None else legacy_status
				code = 429 if code in (429, "429") else (0 if code is not None else None)
				stamp = millis / 1000
				if all(value is None for value in (inp, write, out, read, reasoning, cost)):
					if code == 429:
						seen.add((sid, mid))
						yield stamp, 429, None
					continue
				model = self._model_id(pid, model)
				inp, write, out, read, reasoning = (max(0, n) if type(n) is int else 0 for n in (inp, write, out, read, reasoning))
				# The current schema records visible output separately from reasoning. Legacy output may already include it.
				cost = float(cost) if type(cost) in (int, float) and 0 <= cost and math.isfinite(cost) else None
				if cost is None and self.is_free_model(model):
					cost = 0.0
				seen.add((sid, mid))
				yield stamp, code, (
					mid, stamp, sid, cwd, model, inp, write, out + (reasoning if modern else 0), read, cost)

	def _model_id(self, provider, model):
		"""Return a validated provider/model id, or an empty string."""
		if all(isinstance(v, str) and re.fullmatch(r"[\w./:@+_-]{1,160}", v) for v in (provider, model)):
			return provider + "/" + model
		return ""

	def _read_selected_model(self, conn, since):
		"""Project the most recent unarchived model selection."""
		data = self._setup_json(conn).format("model")
		return conn.execute(f"SELECT time_updated, json_extract({data}, '$.providerID', '$.id') "
		                    "FROM session_v2 WHERE time_archived IS NULL AND model IS NOT NULL "
		                    "AND time_updated >= ? ORDER BY time_updated DESC LIMIT 1", (int(since * 1000),))

	def selected_model(self):
		"""Return recent model metadata without attributing its session or tokens to a project."""
		since = time.time() - 30 * 86400
		rows = self._usage_db_rows(self._usage_db_path(), int(since), self._read_selected_model)
		try:
			stamp, data = rows[0]
			return self._model_id(*json.loads(data)) if data and stamp >= since * 1000 else ""
		except (IndexError, ValueError, TypeError):
			return ""


PROVIDER = OpencodeProvider()

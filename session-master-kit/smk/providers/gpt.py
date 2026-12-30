#!/usr/bin/env python3
"""OpenAI Codex / GPT: every Codex-specific constant and function of the kit (interface and defaults: Provider in smk/providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import base64
import glob
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

from .base import Provider
from smk.base import once
from smk.base import timefmt


_IDLE_SECONDS = 60	# self-compaction: how long the call waits for the answer's turn to end
_COMPACT_SECONDS = 600	# ... and for the compaction itself


def _overtaken(event, thread):
	"""True when the app server's EVENT of THREAD cancels a waiting compaction request."""
	params = event.get("params") or {}
	if params.get("threadId") != thread:
		return False
	return ((params.get("turn") or {}).get("status") == "interrupted" or event.get("method") == "thread/compacted"
	        or (params.get("item") or {}).get("type") == "contextCompaction")


def _connect(address, timeout):
	"""Return a socket to the app server at ADDRESS: ws://HOST:PORT or the path of its socket."""
	if address.startswith("ws://"):
		host, _, port = address[5:].rstrip("/").rpartition(":")
		return socket.create_connection((host, int(port)), timeout=timeout)
	sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	try:
		sock.settimeout(timeout)
		sock.connect(address)
	except OSError:
		sock.close()
		raise
	return sock


class _AppServer:
	"""JSON-RPC over a websocket to a running Codex app server: ADDRESS is ws://HOST:PORT or the path of its socket."""

	def __init__(self, address, timeout):
		"""Connect to the app server, upgrade to a WebSocket and initialize the protocol within the time limit."""
		self.sock = _connect(address, timeout)
		self.deadline, self.count, self.events = time.time() + timeout, 0, []
		self.stream = self.sock.makefile("rb")
		key = base64.b64encode(os.urandom(16)).decode()
		self.sock.sendall(("GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
		                   "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % key).encode())
		if b" 101 " not in self.stream.readline():
			raise RuntimeError("the app server refused the connection")
		while self.stream.readline() not in (b"\r\n", b""):
			pass
		self.call("initialize", {"clientInfo": {"name": "smk-self-compact", "version": "1"}})
		self._send({"method": "initialized"})

	def close(self):
		"""Close the stream and the socket."""
		self.stream.close()
		self.sock.close()

	def _frame(self, op, data):
		"""Send one masked WebSocket frame."""
		size = len(data)	# what this client sends stays far below 64 KiB
		head = bytes([0x80 | op, 0x80 | size]) if size < 126 else bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", size)
		mask = os.urandom(4)
		self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

	def _send(self, message):
		"""Send a message as a JSON text frame."""
		self._frame(1, json.dumps(message).encode())

	def _read(self, size):
		"""Read exactly this many bytes, or fail if the server closed the connection."""
		data = self.stream.read(size)
		if len(data) != size:
			raise RuntimeError("the app server closed the connection")
		return data

	def _receive(self):
		"""Return the next message; pings are answered."""
		while True:
			if time.time() > self.deadline:
				raise RuntimeError("the app server did not answer in time")
			first, second = self._read(2)
			size = second & 127
			if size > 125:
				size = int.from_bytes(self._read(2 if size == 126 else 8), "big")
			data = self._read(size)
			if first & 15 == 9:
				self._frame(10, data)
				continue
			if first & 15 == 8:
				raise RuntimeError("the app server closed the connection")
			return json.loads(data)

	def call(self, method, params):
		"""Send a request and return its result; notifications that arrive before it are kept for wait()."""
		self.count += 1
		self._send({"id": self.count, "method": method, "params": params})
		while True:
			message = self._receive()
			if "method" in message:
				self.events.append(message)
			elif message.get("id") == self.count:
				if "error" in message:
					raise RuntimeError("%s: %s" % (method, message["error"].get("message")))
				return message.get("result") or {}

	def wait(self, method, thread):
		"""Return the parameters of the next notification METHOD of THREAD."""
		while True:
			message = self.events.pop(0) if self.events else self._receive()
			params = message.get("params") or {}
			if message.get("method") == method and params.get("threadId") == thread:
				return params


class GptProvider(Provider):
	"""The OpenAI Codex / GPT provider."""

	CONTEXT_END_MARKS = ("context_length_exceeded", "ran out of room", "exceeds the context window")
	NAME = "gpt"
	LABEL = "OpenAI / Codex (GPT)"
	HOOKS_FILE = ".codex/hooks.json"
	BINS = ("codex", "codex-cli")
	LOGIN_COMMAND = "codex login"
	DIRS = ("~/.codex",)
	ENVS = ("CODEX_SESSION_ID", "OPENAI_SESSION_ID", "OPENAI_API_KEY")
	SIGN_IN_ENVS = ("OPENAI_API_KEY",)
	SESSION_ENVS = ("CODEX_SESSION_ID", "OPENAI_SESSION_ID", "CODEX_SESSION_PID")
	SESSION_ID_ENVS = ("CODEX_SESSION_ID", "OPENAI_SESSION_ID")
	THREAD_ID_ENV = "CODEX_THREAD_ID"
	PID_ENVS = ("CODEX_SESSION_PID", "OPENAI_SESSION_PID")
	PROJECT_DIR_ENVS = ("CODEX_PROJECT_DIR",)
	MASTER_DIR_ENVS = ("CODEX_MASTER_DIR",)
	SUBAGENT_CLI = "codex exec"
	# "mailbox": Codex runs no hook it does not trust, and `codex queue` to a running `codex exec` starts a turn after its end only.
	AGENT_MAIL = "mailbox"
	MASTER_WAKE = "queue"

	def wake_command(self, thread, message):
		return ["codex", "queue", "--thread", thread, "--message", message]

	NATIVE_AGENT_LAUNCHES = {
		"native_fresh": ("spawn_agent", {"fork_turns": "none"}),
		"native_inherited": ("spawn_agent", {"fork_turns": "all"}),
	}
	EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
	TIERS = {"top": "gpt-6.3-astra", "mid": "gpt-6.2-sol", "light": "gpt-6-luna", "deep": "gpt-6.3-astra"}
	PRICING = {
		"gpt-6.3-astra": (8.0, 0.40, 10.0, 40.0),
		"gpt-6.2-sol": (2.0, 0.10, 2.50, 10.0),
		"gpt-6.1-terra": (1.0, 0.05, 1.25, 5.0),
		"gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
		"gpt-6": (1.25, 0.125, 1.25, 10.0),
		"gpt-5-mini": (0.25, 0.025, 0.25, 2.0),
		"gpt-5-nano": (0.05, 0.005, 0.05, 0.4),
		"gpt-5": (1.25, 0.125, 1.25, 10.0),
		"gpt-4o": (2.5, 1.25, 2.5, 10.0),
		"codex": (1.25, 0.125, 1.25, 10.0),
		"gpt": (1.25, 0.125, 1.25, 10.0),
		"o3": (2.0, 0.5, 2.0, 8.0),
	}
	EXEMPT_AGENT_TYPES = ("explorer", "read-only")
	SKILL_PATH = ".agents/skills/handover-session-master/SKILL.md"
	PROJECT_DIRS = (".codex",)
	INSTRUCTION_FILES = ("AGENTS.md",)
	SKILL_LABEL = "OpenAI Codex"
	COMPACT_COMMAND = "/compact"
	SELF_COMPACT = "hook"
	SELF_COMPACT_REASON = ""
	MODEL_SWITCH_COMMAND = "/model"
	CACHE_TTL_NOTE = "no setting: Codex asks for no lifetime, the server keeps the cache at least 30 minutes"
	CACHE_LIFETIME_MINUTES = 30
	COMPACT_SETTING = "model_auto_compact_token_limit = <hard + 34000> in the Codex config.toml (sub-agents: `codex -c` per run)"
	AGENT_COMPACT_FLAG = ("-c", "model_auto_compact_token_limit={window}")
	MODEL_WINDOWS = {"gpt-6": 272000, "gpt-6.2-sol": 500000, "gpt-6.1-sol": 500000, "gpt-6.1-terra": 500000,
	                 "gpt-5": 400000, "codex": 400000, "o3": 200000}
	MODEL_MAX_WINDOWS = {"gpt-6": 872000, "gpt-5.6": 872000}	# reserve for the possible windows of the models file
	LONG_CONTEXT = ("gpt-6", 272000)	# above this many input tokens the whole request of these models costs long-context rates
	HELPER_CLI = {"bins": ("codex", "codex-cli"), "model": "", "model_flag": ["-m"],
	              "argv": ["exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-"], "sub": 1}
	ALIASES = ("codex", "codex-cli", "openai")
	HELPER_PRIORITY = 4
	CHART_LABEL = "OpenAI / GPT"
	DEFAULT_RULE = {
		"complexity": "high",
		"instructions": "Very suitable for reviews, especially joint reviews. Most suitable for terminal tasks, GitHub PRs, focused coding, graphics creation, session master with native fresh agents.",
		"master_context": 272000,
		"agent_context": 120000,
	}
	MODEL_LIST_NOTES = {"empty": "no models listed by Codex", "unavailable": "Codex model probe unavailable"}
	REVIEW_MODELS = ("codex-auto-review",)
	QUOTA_CACHE = ("codex-rate-limits-cache.json", "codex", 60)	# written by _probe_codex_app_server
	HOOK_TEMPLATE_HOSTS = {"codex": "gpt"}	# installer --provider names -> this provider
	PROTOCOLS = ("codex",)
	TRANSCRIPT_FORMATS = ("codex",)
	EVENT_FORMATS = ("codex",)
	SESSION_KEY_PREFIX = "rollout-"	# rollout-<time>-<thread id>.jsonl
	SNIFF_PRIORITY = 20
	HOOK_DETECT_PRIORITY = 50	# asked last: a payload with provider "gpt" or a turn_id also matches the other shapes
	TRANSCRIPT_DIR_ENVS = ("CODEX_TRANSCRIPTS_DIR",)
	HOOK_EXAMPLE = "Codex example: merge %(kit)s/templates/hooks.codex.example.json into %(target)s/.codex/hooks.json; trust the project and review with /hooks"
	HOOK_HINT = "Codex: hooks.codex.example.json -> .codex/hooks.json"

	TOOL_ALIASES = {
		"shell": "Bash",
		"local_shell": "Bash",
		"exec_command": "Bash",
		"shell_command": "Bash",
		"apply_patch": "Edit",
		"spawn_agent": "Agent",
		"collaborationspawn_agent": "Agent",	# the name hooks get from Codex 0.177
	}
	COMMAND_TOOLS = ("shell", "local_shell", "exec_command", "shell_command")	# tool names whose arguments hold the shell command
	FILE_TOOLS = ("apply_patch",)	# tool names whose arguments hold a file path

	_listed = (None, ())	# (path, time, size) of the models file read last, and its rows

	def _listed_windows(self, model):
		"""Return (context_window, max_context_window) of MODEL in the Codex models file, None for each value it does not give."""
		home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
		path = os.path.join(home, "models_cache.json")
		try:
			stat = os.stat(path)
			version = (path, stat.st_mtime_ns, stat.st_size)
			if self._listed[0] != version:	# one parse serves every agent of a refresh
				with open(path, encoding="utf-8") as f:
					self._listed = (version, json.load(f)["models"])
			rows = self._listed[1]
			row = next(r for r in rows if isinstance(r, dict) and r.get("slug") == model)
		except (OSError, ValueError, LookupError, TypeError, StopIteration):
			return None, None
		return tuple(row.get(key) if type(row.get(key)) is int and row[key] > 0 else None
		             for key in ("context_window", "max_context_window"))

	def model_window_limits(self, model):
		"""The models file of Codex gives both windows of MODEL; the kit's tables are the reserve."""
		name = str(model or "").lower()
		return tuple(listed or next((table[key] for key in sorted(table, key=len, reverse=True) if key in name), None)
		             for listed, table in zip(self._listed_windows(model), (self.MODEL_WINDOWS, self.MODEL_MAX_WINDOWS)))

	def compaction_ceiling(self, window):
		"""Codex compacts at 90 % of the window at the latest."""
		return window * 9 // 10

	def agent_compact_args(self, limit, model=None):
		"""Above the default window of MODEL, pass the possible window for this run with the compaction point; else as ever."""
		default, possible = self.model_window_limits(model)
		if not default or not possible or possible <= default or limit <= default:
			return super().agent_compact_args(limit, model)
		at = min(limit + self.P.HOST_MARGIN, self.compaction_ceiling(possible))
		return ["-c", "model_context_window=%d" % possible, self.AGENT_COMPACT_FLAG[0], self.AGENT_COMPACT_FLAG[1].format(window=at)]

	def _long_context_extra(self, model, fresh, cached, cwrite, output):
		"""Return the price extra of one request of MODEL: 2x input and cache, 1.5x output above the long-context threshold."""
		family, threshold = self.LONG_CONTEXT
		if family not in str(model).lower() or fresh + cached <= threshold:
			return {}
		return {"price_extra": [fresh - cwrite, cached, cwrite, output / 2, 0]}

	def agent_message_target(self, entry):
		"""Only an explicit native agent path identifies a child addressable by the parent."""
		match = re.search(r"(?:^|\s)agent_path=(/root/[\w./-]+)(?:\s|$)", entry.get("what") or "")
		if match:
			return "send_message", "target", match[1]

	AGENT_DEFAULT = True
	AGENT_STARTUP = "header"
	AGENT_DEFAULT_MINUTES = None
	AGENT_KEEPS_LOGS = True
	AGENT_SESSION_KEY = "SESSION"

	def agent_sandbox(self, config, workspace):
		"""Disable the Codex sandbox only for explicit agent_sandbox.gpt = off."""
		if workspace:
			return "workspace"
		settings = config.get("agent_sandbox", {})
		mode = settings.get(self.NAME, "workspace") if isinstance(settings, dict) else None
		if mode == "off":
			return mode
		if mode != "workspace":
			print("agent-run: invalid agent_sandbox.gpt (expected workspace or off), using workspace", file=sys.stderr)
		return "workspace"

	def _agent_sandbox_args(self, config, work, index):
		"""Grant the two extra directories only in workspace mode."""
		if self.agent_sandbox(config, False) == "off":
			return ["--sandbox", "danger-full-access"]
		return ["--sandbox", "workspace-write", "--add-dir", work, "--add-dir", index]

	def _app_server_address(self):
		"""Return $CODEX_APP_SERVER (ws://HOST:PORT, the server of `codex --remote`), else the socket of the shared daemon."""
		home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
		return os.environ.get("CODEX_APP_SERVER") or os.path.join(home, "app-server-control", "app-server-control.sock")

	def self_compaction_problem(self):
		"""Only a session of a running app server can be reached: the shared daemon, or the one named in CODEX_APP_SERVER."""
		try:
			_connect(self._app_server_address(), 1).close()
			return ""
		except (OSError, ValueError, AttributeError):	# AttributeError: no unix sockets on this system
			pass
		return ("not possible: Codex does not run through its shared daemon (`codex app-server daemon start` before the session, "
		        "or CODEX_APP_SERVER=ws://HOST:PORT for `codex --remote`)")

	def self_compact(self, session_id, nudge, min_tokens, still_wanted, done, ours):
		"""thread/compact/start on the app server that holds the thread SESSION_ID, then one turn with NUDGE."""
		server = _AppServer(self._app_server_address(), _COMPACT_SECONDS)
		try:
			thread = {"threadId": session_id}
			if session_id not in server.call("thread/loaded/list", {}).get("data", []):
				raise RuntimeError("the session is not loaded in this app server: it was not started through it")
			server.call("thread/resume", thread)	# subscribes this connection to the thread's events
			deadline = time.time() + _IDLE_SECONDS
			while server.call("thread/read", thread)["thread"]["status"]["type"] != "idle":
				if time.time() > deadline:
					raise RuntimeError("the session stayed busy")
				time.sleep(0.5)
			# while the call waited: a turn the user stopped, or a compaction this request did not start
			if not still_wanted() or any(_overtaken(e, session_id) for e in server.events):
				return False
			server.events.clear()	# the answer's own "turn/completed" must not pass for the compaction's
			server.call("thread/compact/start", thread)
			turn = server.wait("turn/completed", session_id)["turn"]
			if turn.get("status") != "completed":
				raise RuntimeError("the compaction ended %s" % turn.get("status"))
			done(turn.get("id"))
			server.call("turn/start", dict(thread, input=[{"type": "text", "text": nudge}]))
			return True
		finally:
			server.close()

	def effort_args(self, model, effort):
		"""Format the Codex configuration override as a single TOML argument."""
		return ["-c", "model_reasoning_effort=" + json.dumps(effort)] if effort else []

	def agent_command(self, config, root, work, index, report, model=None, effort=None):
		"""Run a full job in ROOT, including copies without .git. A login shell would reorder PATH ahead of the git guard."""
		args = ["codex", "exec", "-c", "allow_login_shell=false", "-C", root, "--skip-git-repo-check"]
		args += self._agent_sandbox_args(config, work, index)
		if model:
			args += ["-m", model]
		return args + self.effort_args(model, effort) + ["--color", "never", "-o", report, "-"]

	def agent_resume(self, args, session, effort):
		"""Resume an exact session using its observed reasoning effort and the original launch options."""
		override = ["-c", "model_reasoning_effort=" + json.dumps(effort)] if effort else []
		return args[:-1] + override + ["resume", session, args[-1]]

	def agent_extra(self, args, extra):
		"""Keep the sandbox, login shell, output files and session under launcher control."""
		for arg in extra:
			if (arg.split("=", 1)[0] in ("--", "resume", "review", "--model", "--sandbox", "--cd", "--config",
			                              "--output-last-message", "--json", "--full-auto", "--yolo", "--profile",
			                              "--dangerously-bypass-approvals-and-sandbox")
			        or arg.startswith(("-c", "-C", "-s", "-o", "-m", "-p"))):
				raise ValueError(f"unsupported Codex launch option {arg!r}")
		return args[:-1] + extra + args[-1:]

	def recover_session(self, work):
		"""Recover metadata from the startup header of an interrupted text-mode run."""
		path = work / "codex.log"
		if not path.is_file():
			return {}
		with path.open(encoding="utf-8", errors="replace") as log:
			return self.agent_startup(log)

	def agent_startup(self, lines):
		"""Read Codex's startup metadata before the prompt or any tool output enters the log."""
		fields = {"model": "observed_model", "reasoning effort": "observed_effort", "session id": "agent_id", "workdir": "root"}
		observed = {}
		for line in lines:
			line = line.rstrip("\r\n")
			if line in ("user", "exec", "codex"):
				break
			key, _, value = line.partition(": ")
			if key in fields and value:
				if key == "session id" and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", value):
					continue
				observed[fields[key]] = value
				if key == "session id":
					break
		return observed

	def agent_metrics(self, lines):
		"""Count nonzero command exits in a text-mode run."""
		return dict(failed=sum(bool(re.match(r"^ exited [1-9]", line)) for line in lines))

	def agent_calls(self, lines):
		"""Yield shell and MCP invocations from one exec log, before Codex prints their results."""
		command = None
		for line in lines:
			line = line.rstrip("\r\n")
			if line == "exec":
				command = []
			elif command is not None:
				match = re.fullmatch(r"(.*) in (?:/|[a-zA-Z]:[/\\]|\\\\).*", line)
				if match:
					yield "Bash", {"command": "\n".join([*command, match[1]])}
					command = None
				else:
					command.append(line)
			elif line.startswith("mcp: ") and line.endswith(" started"):
				yield line[len("mcp: "):-len(" started")], {}

	def agent_tokens(self, lines):
		"""Read the last Codex tokens used count, on the header line or the following line."""
		count = None
		pending = False
		for line in lines:
			line = line.strip()
			header = re.match(r"tokens used\b[: ]*", line, re.I)
			value = line[header.end():] if header else line
			if (header or pending) and re.fullmatch(r"[0-9][0-9,]*", value):
				count = int(value.replace(",", ""))
			pending = bool(header and not value)
		return count

	def _configured_model(self):
		"""Read the root model only, ignoring profile and tool sections even on Python without tomllib."""
		home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
		try:
			with open(os.path.join(home, "config.toml"), encoding="utf-8-sig") as f:
				for line in f:
					if line.lstrip().startswith("["):
						break
					match = re.fullmatch(r"""\s*model\s*=\s*(['"])([a-zA-Z0-9_./:-]+)\1\s*(?:#.*)?""", line.strip())
					if match:
						return match.group(2)
		except (OSError, UnicodeError):
			pass
		return ""

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL, script file stem STEM) is the Codex CLI."""
		if n in ("codex", "codex-cli"):
			return True
		if n in ("node", "bun") and any(re.search(r"/(@openai/)?codex([/.]|$)", t) for t in tail):
			return True
		return n in ("python", "python3") and stem in ("codex", "codex-cli")

	def claims_model(self, name):
		"""True when the model id NAME (lower case) is an OpenAI model."""
		bare = name.rsplit("/", 1)[-1]
		return "gpt" in name or "codex" in name or bare.startswith(("o1", "o3", "o4"))

	def fork_ids(self):
		"""Return ($CODEX_SESSION_ID, $CODEX_THREAD_ID): Codex forks share a root session id, the thread id tells them apart."""
		return os.environ.get("CODEX_SESSION_ID") or None, os.environ.get(self.THREAD_ID_ENV) or None

	# ---- models and quota ----

	def _cached_models(self):
		"""Read model metadata from the Codex cache without starting the CLI."""
		home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
		try:
			with open(os.path.join(home, "models_cache.json"), encoding="utf-8-sig") as f:
				doc = json.load(f)
			models = doc.get("models") if isinstance(doc, dict) else None
			return {m["slug"]: m for m in models if isinstance(m, dict) and isinstance(m.get("slug"), str) and m["slug"]} if isinstance(models, list) else {}
		except (OSError, ValueError):
			return {}

	def model_effort_levels(self):
		"""Use the cache's levels for known models, including models hidden from the picker."""
		out = {}
		for slug, model in self._cached_models().items():
			levels = model.get("supported_reasoning_levels")
			if isinstance(levels, list):
				out[slug] = list(dict.fromkeys(row["effort"] for row in levels if isinstance(row, dict)
				                              and isinstance(row.get("effort"), str) and re.fullmatch(r"[a-z][a-z0-9_-]*", row["effort"])
				                              and row["effort"] != "auto"))
		return out

	def offered_models(self):
		"""Return the picker models from the local cache."""
		return [slug for slug, row in self._cached_models().items() if row.get("visibility", "list") == "list"]

	def live_models(self, quota):
		"""Return (status, models) from the Codex app server's model list (cached); status "unavailable" without it or without QUOTA."""
		visible = self._probe_codex_models() if quota is not None else None
		if not isinstance(visible, list):
			return ("unavailable", [])
		return ("available" if visible else "empty", list(visible))

	def quota_live(self, quota, state_dir, config, now, force_refresh=False):
		"""Return the authenticated Codex account snapshot (app server), which comes before manual overrides, or None."""
		return self._probe_codex_app_server(quota, state_dir=state_dir, config=config, now=now, force_refresh=force_refresh)

	def quota_native(self, quota, state_dir, config, now, force_refresh=False):
		"""Return (answer, ""): the rate-limit snapshot of the newest Codex rollout, else the recent rate-limit error scan."""
		probe = self._probe_codex_native(quota, now=now)
		if probe is None:
			return Provider.quota_native(self, quota, state_dir, config, now, force_refresh)
		return probe, ""

	def _codex_visible_models(self, send, receive, timeout):
		"""Return the complete picker list, or None on a failed or incomplete read."""
		deadline = time.monotonic() + min(timeout, 2.0)
		params = {"includeHidden": False, "limit": 100, "modelProvider": "openai"}
		models = []
		for request_id in range(3, 13):
			send({"jsonrpc": "2.0", "id": request_id, "method": "model/list", "params": dict(params)})
			message = receive(request_id, deadline)
			page = message.get("result") if isinstance(message, dict) else None
			if not isinstance(page, dict) or not isinstance(page.get("data"), list):
				return None
			for entry in page["data"]:
				if not isinstance(entry, dict):
					return None
				if entry.get("hidden", False) is not False:
					continue
				name = entry.get("model") or entry.get("id")
				if not isinstance(name, str) or not name.strip():
					return None
				if name.strip() not in models:
					models.append(name.strip())
			cursor = page.get("nextCursor")
			if cursor is None:
				return models
			if not isinstance(cursor, str) or not cursor or cursor == params.get("cursor"):
				return None
			params["cursor"] = cursor
		return None

	def _with_codex_app_server(self, codex_bin, request, timeout, include_errors=False):
		"""Run one metadata request through Codex app-server without handling auth tokens."""
		proc = None
		lines = queue.Queue()
		try:
			proc = subprocess.Popen(
				[codex_bin, "app-server", "--listen", "stdio://"],
				stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
				bufsize=1, **self.P.PC.text_kwargs(),
			)
			def _read_stdout():
				"""Reader thread: push the app-server's output lines into a queue; None marks the end."""
				try:
					with proc.stdout as stdout:
						for line in stdout:
							lines.put(line)
				except (OSError, ValueError):
					pass
				finally:
					lines.put(None)
			threading.Thread(target=_read_stdout, daemon=True).start()

			def _send(message):
				"""Write one JSON-RPC message to the app-server's stdin."""
				proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
				proc.stdin.flush()

			def _receive(request_id, deadline=None):
				"""Return the response with REQUEST_ID, skipping other messages; None on timeout or end of output."""
				if deadline is None:
					deadline = time.monotonic() + timeout
				while time.monotonic() < deadline:
					try:
						line = lines.get(timeout=max(0.01, deadline - time.monotonic()))
					except queue.Empty:
						return None
					if line is None:
						return None
					try:
						message = json.loads(line)
					except (TypeError, ValueError):
						continue
					if isinstance(message, dict) and message.get("id") == request_id:
						return message if include_errors or "error" not in message else None
				return None

			_send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
				"clientInfo": {"name": "session-master-provider-quota", "title": "Session Master provider quota", "version": "1.0.0"},
				"capabilities": {},
			}})
			initialized = _receive(1)
			if initialized is None or "error" in initialized:
				return initialized
			_send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
			return request(_send, _receive, timeout)
		except Exception:
			return None
		finally:
			if proc is not None:
				try:
					proc.stdin.close()
				except Exception:
					pass
				try:
					proc.wait(timeout=1)
				except Exception:
					try:
						proc.terminate()
						proc.wait(timeout=1)
					except Exception:
						try:
							proc.kill()
						except Exception:
							pass

	_CODEX_MODELS_CACHE = None	# (key, expiry, models) of the last _probe_codex_models

	def _probe_codex_models(self):
		"""Dashboard-only metadata probe. Keep quota-only checks independent."""
		codex_bin = self.P.PC.find_program("codex", ("$PATH", "$PACKAGES"))
		if not codex_bin:
			return None
		key = (codex_bin, os.environ.get("CODEX_HOME"))
		if self._CODEX_MODELS_CACHE is not None:
			saved_key, expires, models = self._CODEX_MODELS_CACHE
			if saved_key == key and time.monotonic() < expires:
				return models
		models = self._with_codex_app_server(codex_bin, self._codex_visible_models, 2.0)
		self._CODEX_MODELS_CACHE = (key, time.monotonic() + (60 if models is not None else 15), models)
		return models

	def _request_codex_rate_limits(self, codex_bin, timeout=10):
		"""Return the account limits, a JSON-RPC error or None if the server is unavailable."""
		def _read(send, receive, _timeout):
			"""Send the rate-limit request and return its result object, else None."""
			send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}})
			response = receive(2)
			if isinstance(response, dict) and "error" in response:
				return {"error": response["error"]}
			return response.get("result") if isinstance(response, dict) and isinstance(response.get("result"), dict) else None
		return self._with_codex_app_server(codex_bin, _read, timeout, include_errors=True)

	def _parse_codex_rate_limits_response(self, quota, response, now=None):
		"""Normalize the authenticated app-server account/rateLimits/read response."""
		if not isinstance(response, dict):
			return None
		if "error" in response:
			return self.login_required("codex-app-server") if quota._auth_error(response["error"]) else None
		now_ts = time.time() if now is None else float(now)
		by_limit = response.get("rateLimitsByLimitId") or response.get("rate_limits_by_limit_id") or {}
		limits = (by_limit.get("codex") if isinstance(by_limit, dict) else None) or response.get("rateLimits") or response.get("rate_limits") or {}
		if not isinstance(limits, dict):
			return None
		windows = []
		used_candidates = []
		reset_epochs = []
		for slot in ("primary", "secondary"):
			block = limits.get(slot) or limits.get(slot + "Window") or limits.get(slot + "_window")
			if not isinstance(block, dict):
				continue
			used = block.get("usedPercent", block.get("used_percent"))
			if used is None:
				continue
			try:
				used = max(0.0, min(100.0, float(used)))
				duration = block.get("windowDurationMins", block.get("window_duration_mins", block.get("window_minutes")))
				if duration is None and block.get("limit_window_seconds") is not None:
					duration = float(block["limit_window_seconds"]) / 60.0
				window_name = quota._format_window_minutes(duration) if duration else slot
				resets_at = block.get("resetsAt", block.get("resets_at", block.get("reset_at")))
				reset_epoch = quota._parse_iso_epoch(resets_at)
				if reset_epoch and reset_epoch <= now_ts:
					continue
				remaining = round(100.0 - used, 1)
				windows.append({"slot": slot, "window": window_name, "used_pct": round(used, 1),
				                "remaining_pct": remaining, "resets_at": quota._fmt_epoch_iso(reset_epoch)})
				used_candidates.append((used, window_name, reset_epoch))
				if reset_epoch:
					reset_epochs.append(reset_epoch)
			except (TypeError, ValueError, OverflowError):
				continue
		if not used_candidates:
			if response.get("ordinaryUsageAllowed") is not False and response.get("ordinary_usage_allowed") is not False:
				return None
			used_pct, best_window, reset_epoch = 100.0, "limit", None
		else:
			used_pct, best_window, reset_epoch = max(used_candidates, key=lambda row: row[0])
		plan = str(limits.get("planType") or limits.get("plan_type") or "").strip()
		limit_reached = limits.get("rateLimitReachedType") or limits.get("rate_limit_reached_type") or limits.get("spendControlReached") or limits.get("spend_control_reached")
		if response.get("ordinaryUsageAllowed") is False or response.get("ordinary_usage_allowed") is False or limit_reached:
			used_pct = 100.0
		rem = round(max(0.0, min(100.0, 100.0 - used_pct)), 1)
		parts = [f"{w['window']}: {w['used_pct']:.0f}% used" for w in windows]
		detail = "OpenAI Codex" + (f" (plan: {plan})" if plan else "")
		if parts:
			detail += " · " + " · ".join(parts)
		elif limit_reached:
			detail += " · rate limit reached"
		credits = limits.get("credits") if isinstance(limits.get("credits"), dict) else {}
		if credits.get("hasCredits", credits.get("has_credits")) and credits.get("balance") is not None:
			detail += f" · credits: {credits['balance']}"
		return {
			"remaining_pct": rem, "window": best_window, "resets_at": quota._fmt_epoch_iso(reset_epoch),
			"source": "codex-app-server", "plan": plan, "windows": windows, "detail": detail,
			"_reset_epochs": reset_epochs,
		}

	def _probe_codex_app_server(self, quota, state_dir=None, config=None, now=None, force_refresh=False):
		"""Fetch current Codex quota from OpenAI via the signed-in Codex app-server."""
		codex_bin = self.P.PC.find_program("codex", ("$PATH", "$PACKAGES"))
		if not codex_bin:
			return None
		now_ts = time.time() if now is None else float(now)
		pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
		ttl = 60.0
		if isinstance(pq_cfg, dict) and pq_cfg.get("codex_cache_ttl_seconds") is not None:
			try:
				ttl = max(0.0, min(300.0, float(pq_cfg["codex_cache_ttl_seconds"])))
			except (TypeError, ValueError):
				ttl = 60.0
		err_ttl = min(20.0, ttl) if ttl > 0 else 0.0
		cache_path = os.path.join(state_dir, "codex-rate-limits-cache.json") if state_dir else None
		if cache_path and not force_refresh and (ttl > 0 or quota.cache_only()):
			try:
				with open(cache_path, encoding="utf-8") as f:
					cached = json.load(f)
				if isinstance(cached, dict) and cached.get("codex_bin") == codex_bin:
					age = now_ts - float(cached.get("fetched_at") or 0.0)
					if cached.get("error") and 0.0 <= age < err_ttl:
						return None
					if isinstance(cached.get("probe"), dict) and 0.0 <= age < quota._cache_limit(ttl):
						if not any(float(ep) <= now_ts for ep in cached.get("reset_epochs") or [] if ep):
							return dict(cached["probe"])
			except Exception:
				pass
		if quota.cache_only():	# 10.8.1: hooks never start the Codex app-server (10 s + 10 s waits); dashboard/CLI refresh the cache
			return None
		if quota.BACKGROUND[0] and cache_path and not force_refresh:
			return self._read_codex_limits_behind(quota, codex_bin, state_dir, cache_path, now_ts)
		return self._read_codex_limits(quota, codex_bin, state_dir, cache_path, now_ts)

	_CODEX_READING = set()	# cache files a background read is under way for
	_CODEX_READING_LOCK = threading.Lock()

	def _read_codex_limits_behind(self, quota, codex_bin, state_dir, cache_path, now_ts):
		"""The last saved value (None without one) at once; the next one is read by a thread into the cache."""
		last = None
		try:
			with open(cache_path, encoding="utf-8") as f:
				cached = json.load(f)
			if cached.get("codex_bin") == codex_bin and not any(float(ep) <= now_ts for ep in cached.get("reset_epochs") or [] if ep):
				last = dict(cached["probe"])
		except Exception:
			pass
		with self._CODEX_READING_LOCK:
			if cache_path in self._CODEX_READING:
				return last
			self._CODEX_READING.add(cache_path)

		def read():
			try:
				self._read_codex_limits(quota, codex_bin, state_dir, cache_path, time.time())
			finally:
				self._CODEX_READING.discard(cache_path)

		threading.Thread(target=read, daemon=True).start()
		return last

	def _read_codex_limits(self, quota, codex_bin, state_dir, cache_path, now_ts):
		"""Ask the Codex app-server and save the answer, or that there was none."""
		parsed = self._parse_codex_rate_limits_response(quota, self._request_codex_rate_limits(codex_bin), now=now_ts)
		if cache_path:
			try:
				os.makedirs(state_dir, exist_ok=True)
				if parsed is not None:
					entry = {"fetched_at": now_ts, "codex_bin": codex_bin, "reset_epochs": parsed.pop("_reset_epochs", []), "probe": dict(parsed)}
				else:
					entry = {"fetched_at": now_ts, "codex_bin": codex_bin, "error": True}
				self.P.write_atomic(cache_path, json.dumps(entry))	# 10.8.1: unique tmp + fsync + replace_retry
			except Exception:
				if parsed is not None:
					parsed.pop("_reset_epochs", None)
		elif parsed is not None:
				parsed.pop("_reset_epochs", None)
		return parsed

	def _probe_codex_native(self, quota, now=None):
		"""Read latest Codex rollout JSONL rate_limits telemetry (local, zero network)."""
		now_ts = time.time() if now is None else float(now)
		codex_home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
		files = glob.glob(os.path.join(codex_home, "sessions", "*", "*", "*", "rollout-*.jsonl"))
		files += glob.glob(os.path.join(codex_home, "sessions", "*", "rollout-*.jsonl"))
		files = list(dict.fromkeys(files))
		if not files:
			return None
		files.sort(key=self.P.PC.safe_mtime, reverse=True)
		for fp in files[:10]:
			try:
				size = os.path.getsize(fp)
				with open(fp, "rb") as f:
					if size > 131072:
						f.seek(size - 131072)
						f.readline()
					lines = f.read().decode("utf-8", errors="ignore").splitlines()
				for line in reversed(lines):
					if "rate_limits" not in line:
						continue
					d = json.loads(line)
					rl = (d.get("payload") or {}).get("rate_limits")
					if not isinstance(rl, dict):
						continue
					plan = str(rl.get("plan_type") or "").strip()
					windows = []
					used_candidates = []
					best_resets = None
					for slot in ("primary", "secondary"):
						blk = rl.get(slot)
						if not isinstance(blk, dict):
							continue
						resets_at = blk.get("resets_at")
						# Skip expired windows
						if resets_at and float(resets_at) <= now_ts:
							continue
						up = blk.get("used_percent")
						if up is not None:
							u_val = max(0.0, min(100.0, float(up)))
							r_val = round(100.0 - u_val, 1)
							w_lbl = quota._format_window_minutes(blk.get("window_minutes"))
							windows.append({
								"slot": slot,
								"window": w_lbl,
								"used_pct": round(u_val, 1),
								"remaining_pct": r_val,
								"resets_at": quota._fmt_epoch_iso(resets_at),
							})
							used_candidates.append((u_val, w_lbl, resets_at))
							if best_resets is None and resets_at:
								best_resets = resets_at
					if not windows and any(isinstance(rl.get(s), dict) and rl[s].get("resets_at") for s in ("primary", "secondary")):
						continue
					if rl.get("rate_limit_reached_type") or rl.get("spend_control_reached"):
						reason = rl.get("rate_limit_reached_type") or "spend_control"
						return {
							"remaining_pct": 0.0,
							"window": windows[0]["window"] if windows else "limit",
							"resets_at": quota._fmt_epoch_iso(best_resets),
							"source": "codex-telemetry",
							"plan": plan,
							"windows": windows,
							"detail": f"OpenAI Codex rate limit reached ({reason})" + (f" · plan: {plan}" if plan else ""),
						}
					if not used_candidates:
						continue
					used_pct, best_window, resets_at = max(used_candidates, key=lambda x: x[0])
					rem_pct = round(max(0.0, min(100.0, 100.0 - used_pct)), 1)
					win_parts = [f"{w['window']}: {w['used_pct']:.0f}% used" for w in windows]
					credits = rl.get("credits") if isinstance(rl.get("credits"), dict) else {}
					cred_bit = ""
					if credits.get("has_credits") and credits.get("balance") is not None:
						cred_bit = f" · credits: {credits.get('balance')}"
					plan_bit = f" (plan: {plan})" if plan else ""
					detail = f"OpenAI Codex{plan_bit} · " + " · ".join(win_parts) + cred_bit
					return {
						"remaining_pct": rem_pct,
						"window": best_window,
						"resets_at": quota._fmt_epoch_iso(resets_at),
						"source": "codex-telemetry",
						"plan": plan,
						"windows": windows,
						"detail": detail,
					}
			except Exception:
				continue
		return None

	# ---- session discovery ----

	def _sessions_dir(self):
		"""Return the transcript override or the sessions folder under the Codex home, if present."""
		env = os.environ.get("CODEX_TRANSCRIPTS_DIR")
		if env:
			return os.path.expanduser(env)
		d = os.path.join(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex"), "sessions")
		return d if os.path.isdir(d) else None

	log_kind = "codex"
	log_text_kinds = ("text", "input_text", "output_text")

	def log_line(self, reader, raw, line):
		"""Entries of one line of a session of this provider (log search)."""
		h = reader.helpers
		if not any(kind in raw for kind in (b'"session_meta"', b'"turn_context"', b'"item_completed"', b'"task_complete"')):
			return
		o = h.load(raw)
		p, ts, st = o.get("payload") or {}, o.get("timestamp"), reader.state
		if o.get("type") == "session_meta":
			if "cwd" not in st:
				src = p.get("originator") or ""
				st.update(skip=p.get("thread_source") == "guardian_review" or "trial" in src,
						  agent=src == "codex_exec" or p.get("thread_source") == "subagent")
			roots = p.get("runtime_workspace_roots") or []
			if not st.get("skip"):
				reader.enter([p.get("cwd"), *(roots if isinstance(roots, list) else [None])])
			return
		if st.get("skip"):
			return
		if o.get("type") == "turn_context":  # a turn can work in another folder
			if p.get("cwd") and p["cwd"] not in st.get("cwd", "").split("\0"):
				reader.enter([p["cwd"]])
			return
		cwd, agent = st.get("cwd", ""), st.get("agent")
		if p.get("type") == "task_complete":
			if agent and p.get("last_agent_message"):
				reader.add("agent", ts, p["last_agent_message"], cwd, line)
			return
		it = p.get("item") or {}
		kind = it.get("type")
		if kind == "UserMessage":
			text = h.text_of(it.get("content"))
			m = h.BRIEF.search(text[:3000])
			if m:
				reader.take_job(m.group(1), cwd)
			elif not agent and not text.startswith("# AGENTS.md"):
				reader.add("author", ts, h.author_text(text), cwd, line)
		elif kind == "AgentMessage" and not agent and it.get("phase") != "commentary":
			reader.add("master", ts, h.text_of(it.get("content")), cwd, line)
		elif kind == "CommandExecution":
			cmd = it.get("command")
			cmd = str(cmd[-1] if isinstance(cmd, list) and cmd else cmd or "")
			out, code = str(it.get("aggregated_output") or ""), it.get("exit_code")
			if code not in (0, None) or (h.TESTCMD.search(cmd) and h.TESTBAD.search(out[:200000])):
				reader.failed(ts, reader.command(cmd, cwd), out, cwd, line, code)

	def log_sources(self):
		"""The session files, the archived ones too ($CODEX_TRANSCRIPTS_DIR, else the Codex home)."""
		given = os.environ.get("CODEX_TRANSCRIPTS_DIR")
		home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
		roots = [os.path.expanduser(given)] if given else [os.path.join(home, d) for d in ("sessions", "archived_sessions")]
		return [(p, "codex") for d in roots for p in glob.glob(os.path.join(glob.escape(d), "**", "*.jsonl"), recursive=True)]

	def _optimization_config(self, folder):
		"""Read only root approval_policy and the native worker limit from one config layer."""
		path = os.path.join(folder, "config.toml")
		if not os.path.lexists(path):
			return {}
		unknown = {"policy": None, "workers": None}
		if os.path.islink(folder) or os.path.islink(path) or not os.path.isfile(path):
			return unknown
		try:
			with open(path, "rb") as f:
				data = f.read(262145)
			if len(data) > 262144:
				return unknown
			text = data.decode("utf-8-sig")
			import tomllib
			config = tomllib.loads(text)
			result = {}
			if "approval_policy" in config:
				result["policy"] = config["approval_policy"]
			agents = config.get("agents", {})
			for key in ("max_concurrent_threads_per_session", "max_threads"):
				if key in agents:
					result["workers"] = agents[key] if type(agents[key]) is int else None
					break
			return result
		except (OSError, TypeError, ValueError, RecursionError):
			return unknown

	def _master_approval_policy(self, project_dir, master):
		"""Read the most recent turn context of this master, without walking the session archive."""
		thread = master.get("thread_id") or master.get("session_id")
		root = self._sessions_dir()
		if not root or not isinstance(thread, str) or not re.fullmatch(r"[\w-]{1,128}", thread):
			return None
		root = os.path.realpath(root)
		try:
			created = self._native_id_time(thread) or time.time()
			folders = {root}
			for clock in (time.localtime, time.gmtime):
				folder = os.path.normpath(os.path.join(root, time.strftime("%Y/%m/%d", clock(created))))
				if os.path.realpath(folder) == folder:
					folders.add(folder)
			path = next((p for folder in folders for _, p in self._native_entries(folder)
			             if self.P.is_session_key(os.path.basename(p)[:-6], thread)), None)
			if not path:
				return None
			with open(path, "rb") as f:
				header = json.loads(f.readline(262144))
				meta = header["payload"]
				if header.get("type") != "session_meta" or meta.get("id") != thread or meta.get("cwd") != os.fspath(project_dir):
					return None
				start = max(0, f.seek(0, 2) - 262144)
				f.seek(start)
				lines = f.read(262144).splitlines()
			for line in reversed(lines[1:] if start else lines):
				if b'"turn_context"' in line[:256]:
					row = json.loads(line)
					if row.get("type") == "turn_context":
						return row["payload"].get("approval_policy")
		except (OSError, OverflowError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
			pass
		return None

	def applySessionOptimizations(self, project_dir, master):
		"""Prefer the master's observed policy. Configured limits cannot prove live capacity."""
		config = self._optimization_config(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex"))
		config.update(self._optimization_config(os.path.join(project_dir, ".codex")))
		live = self._master_approval_policy(project_dir, master)
		policy = live if live is not None else config.get("policy")
		warnings = []
		if config.get("workers") != 8:
			warnings.append("Native worker limit unknown. Configure 8 workers." if config.get("workers") is None
			                else "Configured native worker limit differs from 8.")
		if policy != "never":
			if live is not None:
				warnings.append('The latest master turn used an approval_policy other than "never".')
			elif policy is not None:
				warnings.append('Configured approval_policy differs from "never". Live policy unverified.')
			else:
				warnings.append('Approval policy unknown. Recommended approval_policy = "never".')
		if not warnings:
			return None
		return {
			"warning": "Codex: " + " ".join(warnings),
			"message": ('Please explain in the console how the user can start a new Codex master session with '
			            'codex -a never -c agents.max_concurrent_threads_per_session=8. '
			            'The limit allows 8 native workers in addition to the master. '
			            'approval_policy = "never" disables approval prompts. Sandbox restrictions still apply. '
			            'This will not change the running session. Explain only. This request grants no approval '
			            'to run commands, edit files or change permissions.'),
		}

	def native_agent_jobs(self, project_dir, now=None):
		"""Inspect recent rollout headers and child turn boundaries, including history forks."""
		root = self._sessions_dir()
		if not root or not os.path.isdir(root):
			return None
		root = os.path.realpath(root)
		now = time.time() if now is None else now
		folders = {root}
		for clock in (time.localtime, time.gmtime):
			for day in (now, now - 86400):
				folder = os.path.join(root, time.strftime("%Y/%m/%d", clock(day)))
				if os.path.realpath(folder) == os.path.normpath(folder):
					folders.add(folder)
		files = sorted((item for folder in folders for item in self._native_entries(folder)
		                if item[0] >= now - 86400), reverse=True)
		jobs = []
		budget = [16 * 1024 * 1024]  # shared fallback for very large tool outputs after the start
		for modified, path in files[:256]:  # Header budget includes other projects and main sessions.
			if len(jobs) == 64:
				break
			try:
				with open(path, "rb") as stream:
					header = json.loads(stream.readline(65536))
					meta = header["payload"]
					spawn = meta["source"]["subagent"]["thread_spawn"]
					aid, parent, name = meta["id"], spawn["parent_thread_id"], spawn["agent_path"]
					if (header.get("type") != "session_meta" or not os.path.isabs(meta["cwd"])
					        or os.path.realpath(meta["cwd"]) != os.path.realpath(project_dir)
					        or not all(re.fullmatch(r"[\w-]{1,128}", s) for s in (aid, parent)) or aid == parent
					        or not re.fullmatch(r"/root/[\w./-]{1,160}", name)):
						continue
					created = self._native_id_time(aid) or self.P._iso_to_epoch(meta.get("timestamp") or header.get("timestamp"))
					state, finished = self._native_turn_state(stream, created, modified, now, budget)
					jobs.append(dict(provider=self.NAME, agent_id=aid, parent=parent, agent_path=name, state=state,
					                 finished_at=finished))
			except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
				continue
		return jobs

	def _native_id_time(self, identity):
		"""UUIDv7 session and turn IDs embed the original millisecond timestamp."""
		if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}", identity):
			return int(identity[:13].replace("-", ""), 16) / 1000

	def _native_turn_state(self, stream, created, modified, now, budget):
		"""Replay rewrites envelope timestamps. Only a turn created since the fork can prove execution."""
		head = stream.tell()
		end = stream.seek(0, 2)
		if end <= head or not created:
			return "UNKNOWN", None
		start = max(head, end - 262144)
		stream.seek(start)
		data = stream.read(end - start)
		try:
			if start > head and b"\n" not in data.rstrip(b"\r\n"):
				size = min(start - head, budget[0], 1024 * 1024)
				start -= size
				budget[0] -= size
				stream.seek(start)
				data = stream.read(size) + data
			last = json.loads(data.rstrip(b"\r\n").rsplit(b"\n", 1)[-1])
			fresh = self._native_activity(last.get("timestamp"), modified, now)
			pending = outcome = finished = None
			while True:
				lines = data.split(b"\n")
				for line in reversed(lines[int(start > head):]):
					if not any(key in line[:256] for key in (b'"task_started"', b'"turn_context"', b'"task_complete"', b'"turn_aborted"')):
						continue
					row = json.loads(line)
					payload = row["payload"]
					kind = payload.get("type") if row.get("type") == "event_msg" else row.get("type")
					if kind not in ("task_started", "turn_context", "task_complete", "turn_aborted"):
						continue
					turn = payload.get("turn_id")
					if not isinstance(turn, str) or not turn or (pending and turn != pending):
						return "UNKNOWN", None
					if not pending:
						outcome = {"task_complete": "DONE", "turn_aborted": "CANCELLED"}.get(kind)
						if outcome == "DONE":
							finished = min(modified, self.P._iso_to_epoch(row.get("timestamp")) or modified)
					pending = turn
					# Older contexts can lack a timestamp. Require the same turn's start in that case.
					issued = self._native_id_time(turn)
					began = payload.get("started_at")
					if issued is None and began is None:
						continue
					if issued is not None and not created <= issued <= now + 5:
						return "UNKNOWN", None
					if began is not None and (type(began) not in (int, float) or not int(created) <= began <= now + 5):
						return "UNKNOWN", None
					return outcome or ("RUNNING" if fresh else "UNKNOWN"), finished
				if not fresh or start == head or not budget[0]:
					return "UNKNOWN", None
				size = min(start - head, budget[0], 1024 * 1024)
				budget[0] -= size
				start -= size
				stream.seek(start)
				data = stream.read(size) + lines[0][:65536]
		except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
			return "UNKNOWN", None

	def transcript_turn(self, path, thread, project):
		"""Return the latest observed turn and whether the rollout ends with its completion."""
		try:
			with open(path, "rb") as f:
				header = json.loads(f.readline(1024 * 1024))
				meta = header["payload"]
				if header.get("type") != "session_meta" or meta.get("id") != thread or meta.get("cwd") != project:
					return None, False
				start = max(0, f.seek(0, 2) - 262144)
				f.seek(start)
				tail = f.read(262145)
				if len(tail) > 262144:
					return None, False
				rows = tail.splitlines()
			for i, line in enumerate(reversed(rows[1:] if start else rows)):
				row = json.loads(line)
				payload = row.get("payload") or {}
				kind = payload.get("type") if row.get("type") == "event_msg" else None
				if kind in ("task_started", "task_complete", "turn_aborted") or row.get("type") == "turn_context":
					turn = payload.get("turn_id")
					if isinstance(turn, str) and turn:
						return turn, i == 0 and kind == "task_complete"
					break
		except (OSError, ValueError, KeyError, TypeError, AttributeError):
			pass
		return None, False

	def request_transcript(self, project_dir, session_id):
		"""Find the rollout named for the lock holder's exact thread or session ID and cache a successful lookup."""
		folder = self._sessions_dir()
		if not folder:
			return None
		key = folder, session_id
		cached_key, path = getattr(self, "_request_path", (None, None))
		if cached_key != key or not os.path.isfile(path):
			pattern = os.path.join(glob.escape(folder), "**", "*" + glob.escape(session_id) + ".jsonl")
			path = next((p for p in glob.iglob(pattern, recursive=True)
			             if self.P.is_session_key(os.path.basename(p)[:-6], session_id) and os.path.isfile(p)), None)
			if not path:
				return None
			self._request_path = key, path
		return path, "codex"

	def discover(self, project_dir):
		"""Return the Codex session records of PROJECT_DIR (same shape as the claude provider's discover)."""
		sessions = []
		xdir = self._sessions_dir()
		if xdir:
			for p in glob.glob(os.path.join(xdir, "**", "*.jsonl"), recursive=True):
				if not self.P.transcript_fits_project(p, project_dir, head_bytes=32768):
					continue
				sid = os.path.splitext(os.path.basename(p))[0]
				try:
					mt = once.stat(p).st_mtime
				except OSError:
					mt = 0
				sessions.append({"provider": "gpt", "sid": sid, "main_path": p, "mtime": mt, "files": [(p, "session")]})
		return sessions

	# ---- hook wire format ----

	def sent_stop(self, protocol, data):
		"""A Codex Stop payload names no provider and is read as the default protocol: its turn_id tells it apart."""
		return protocol in self.PROTOCOLS or "turn_id" in data

	def detect_protocol(self, data):
		"""Return "codex" when the hook payload DATA has the Codex shape, else None."""
		if "codex_session_id" in data or data.get("provider") == "gpt" or (
			"turn_id" in data and data.get("hook_event_name") in ("PreToolUse", "PostToolUse")
		):
			return "codex"
		return None

	def normalize_tool(self, raw_tool, inp, raw_inp):
		"""Fill the Claude-style Agent keys of INP from the Codex spawn_agent arguments RAW_INP; True when RAW_TOOL was handled here."""
		if raw_tool not in ("spawn_agent", "collaborationspawn_agent"):
			return False
		inp.setdefault("prompt", raw_inp.get("message") or "")
		inp.setdefault("description", raw_inp.get("task_name") or "")
		inp.setdefault("subagent_type", raw_inp.get("agent_type") or "")
		return True

	# ---- transcripts ----

	def sniff_record(self, r):
		"""Return "codex" when the transcript record R has a Codex type, else None."""
		if r.get("type") in ("session_meta", "event_msg", "response_item"):
			return "codex"
		return None

	def _usage(self, r):
		"""Return (usage dict, payload) of a Codex token record, usage None when R carries none."""
		payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
		info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
		return info.get("last_token_usage") or info.get("total_token_usage") or r.get("usage"), payload

	def ctx_from_record(self, fmt, r, main_only):
		"""Last-request context tokens from the transcript record R: a 1-tuple, or None to look at the previous record."""
		u, _payload = self._usage(r)
		if isinstance(u, dict) and (u.get("input_tokens") or u.get("cached_input_tokens")):
			return (self.P._inclusive_input(u.get("input_tokens"), u.get("cached_input_tokens"))[0],)	# cached is part of input
		return None

	def _compaction_row(self, record):
		"""Read the timestamp and optional link between Codex compaction records."""
		kind = record.get("type")
		payload = record.get("payload")
		payload = payload if isinstance(payload, dict) else {}
		if kind == "event_msg" and payload.get("type") == "token_count":
			info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
			u = info.get("last_token_usage")
			if isinstance(u, dict) and u.get("input_tokens"):	# context of one request: the sizes around a compaction come from its neighbours
				return None, {"context": self.P._inclusive_input(u.get("input_tokens"), u.get("cached_input_tokens"))[0]}
		if kind == "compacted" or (kind == "response_item" and payload.get("type") == "compaction"):
			link = payload.get("compaction_response_id" if kind == "compacted" else "id")
			return link if isinstance(link, str) else None, self._compaction_detail(record.get("timestamp"))
		return None

	def compaction_events(self, project_dir, session_id, path=None, log_path=None):
		"""List the compaction records of the Codex rollout; sizes come from the nearest token counts and are approximate."""
		if not path or not os.path.isabs(path):
			folder = self._sessions_dir()
			if folder and path:
				path = os.path.join(folder, path)
			elif folder and session_id:
				path = self._session_transcript(session_id, (project_dir,))
			else:
				path = None
		if path:
			rows = self._compaction_records(path, self._compaction_row)
			if rows is not None:
				events, last, waiting = {}, None, []
				for idx, (link, detail) in enumerate(rows):
					if "context" in detail:
						last = detail["context"]
						for event in waiting:
							event["post_tokens"] = last
						waiting = []
					elif (link or idx) not in events:
						events[link or idx] = dict(detail, pre_tokens=last)
						waiting.append(events[link or idx])
					elif detail["timestamp"]:
						events[link or idx]["timestamp"] = detail["timestamp"]
				found = [dict(e, approximate=e["pre_tokens"] is not None or e["post_tokens"] is not None) for e in events.values()]
				return self.mark_self_compactions(found, log_path, session_id)
		return super().compaction_events(project_dir, session_id, log_path=log_path)

	def compaction_transcript(self, project_dirs, session_id):
		"""Find the Codex rollout of the session among those of the project folders."""
		return self._session_transcript(session_id, tuple(project_dirs))

	def _session_transcript(self, session_id, roots):
		"""Find an exact Codex rollout in one of the allowed working folders."""
		folder = self._sessions_dir()
		if folder and session_id:
			paths = glob.iglob(os.path.join(folder, "**", "*" + glob.escape(session_id) + ".jsonl"), recursive=True)
			return next((p for p in paths if self.P.is_session_key(os.path.basename(p)[:-6], session_id)
			             and any(self.P.transcript_fits_project(p, root, head_bytes=32768) for root in roots)), None)
		return None

	def model_from_record(self, fmt, r, main_only):
		"""Model id of the transcript record R (a turn_context): a 1-tuple, or None."""
		p = r.get("payload") if isinstance(r.get("payload"), dict) else {}
		if r.get("type") == "turn_context" and p.get("model") and p["model"] != "<synthetic>":
			return (str(p["model"]),)
		return None

	def ts_from_record(self, fmt, r, main_only):
		"""UTC epoch seconds of the model turn in the transcript record R: a 1-tuple, or None."""
		u, payload = self._usage(r)
		if isinstance(u, dict) and (u.get("input_tokens") or u.get("cached_input_tokens")):
			return (self.P._iso_to_epoch(r.get("timestamp") or payload.get("timestamp")),)
		return None

	def text_from_record(self, fmt, r, main_only=False):
		"""Assistant text of the transcript record R: a 1-tuple, or None."""
		payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
		if payload.get("type") == "message" and payload.get("role") == "assistant":
			parts = [c.get("text", "") for c in payload.get("content") or [] if isinstance(c, dict)]
			if any(t.strip() for t in parts):
				return ("\n".join(parts),)
		return None

	def record_items(self, r):
		"""Return the parts of a `response_item` record (message, tool call, tool output); the bookkeeping records have none."""
		rtype, payload = r.get("type"), r.get("payload")
		if rtype == "response_item" and isinstance(payload, dict) and payload:
			ptype = payload.get("type")
			if ptype == "message":
				return self._content_items(payload.get("role") or "assistant", payload.get("content"))
			if ptype == "function_call":
				return [("tool", payload.get("name") or "tool", payload.get("arguments"))]
			if ptype == "function_call_output":
				return [("result", None, str(payload.get("output") or ""))]
			return []
		return [] if rtype in ("session_meta", "event_msg", "turn_context", "token_usage_record") else None

	def parse_events(self, fmt, path, include_timing=False, include_agents=False):
		"""Return the normalized events of a Codex session JSONL file (INCLUDE_TIMING: turn events; INCLUDE_AGENTS: sub-agent links)."""
		return self._parse_codex(path, include_timing, include_agents) if fmt == "codex" else []

	# Rollouts can contain large tool outputs and message bodies. Only skip known
	# unused records in the native wire order. Other layouts use the JSON parser.
	_IGNORED_ROLLOUT = re.compile(
		rb'^\{"timestamp":"[0-9T:.Z+\-]+",(?:"ordinal":[0-9]+,)?"type":"(?:world_state"|'
		rb'response_item","payload":\{"type":"(?:message|reasoning|additional_tools|custom_tool_call|custom_tool_call_output)"|'
		rb'event_msg","payload":\{"type":"(?:agent_message|user_message|patch_apply_end|exec_command_end|item_completed|image_generation_end)")')

	def _rollout_lines(self, f):
		"""Read ignored payloads in bounded chunks. Preserve CR-only files as well as LF and CRLF."""
		while line := f.readline(256 * 1024):
			if self._IGNORED_ROLLOUT.match(line):
				while line and not line.endswith(b"\n") and b"\r" not in line:
					line = f.readline(256 * 1024)
				_, _, line = line.partition(b"\r")
				if not line:
					continue
			if not line.endswith(b"\n"):
				line += f.readline()
			yield from line.splitlines()

	def _parse_codex(self, path, include_timing=False, include_agents=False):
		"""Return normalized Codex events, including compaction boundaries (empty when unreadable)."""
		events = []
		calls_by_id = {}
		compaction_links = set()
		model = ""
		effort = ""
		# A forked rollout starts with a copy of its parent's records, written in one burst: they are the parent's work, not this one's.
		copying, first = None, True	# time of the previous copied record while the burst lasts
		try:
			f = open(path, "rb", buffering=256 * 1024)
		except OSError:
			return events
		with f:
			for line in self._rollout_lines(f):
				try:
					r = json.loads(line.decode("utf-8", errors="replace"))
				except ValueError:
					continue
				if not isinstance(r, dict):
					continue
				ts = r.get("timestamp")
				rtype = r.get("type")
				payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
				if copying is not None:
					stamp = timefmt.parse_utc(ts)
					if stamp is None or stamp - copying < 1:
						copying = copying if stamp is None else stamp
						if rtype == "turn_context":
							model = payload.get("model") or model
							effort = payload.get("effort") or payload.get("reasoning_effort") or ""
						continue
					copying = None
				if first and rtype == "session_meta" and payload.get("forked_from_id"):
					copying = timefmt.parse_utc(ts)
				first = False
				compaction = self._compaction_row(r)
				if compaction is not None and "context" not in compaction[1]:
					link, _ = compaction
					if not link or link not in compaction_links:
						events.append({"kind": "compaction", "ts": ts})
						if link:
							compaction_links.add(link)
				if include_agents and rtype == "event_msg" and payload.get("type") == "sub_agent_activity" and payload.get("kind") == "started":
					events.append({"kind": "agent_started", "ts": ts, "agent_id": payload.get("agent_thread_id"),
					               "agent_path": payload.get("agent_path"), "model": payload.get("model"),
					               "effort": payload.get("reasoning_effort")})
				if include_timing and (rtype == "session_meta" or (
					rtype == "event_msg" and payload.get("type") in ("task_started", "task_complete", "turn_aborted")
				)):
					events.append({"kind": "session_meta" if rtype == "session_meta" else payload["type"], "ts": ts})
				if rtype in ("session_meta", "turn_context", "token_usage_record"):
					model = payload.get("model") or model
					# A new turn can change effort or omit it entirely.
					if rtype == "turn_context":
						effort = payload.get("effort") or payload.get("reasoning_effort") or ""
					if include_agents and rtype in ("session_meta", "turn_context"):
						events.append({"kind": rtype, "ts": ts, "session_id": payload.get("id"),
						               "model": model, "effort": effort})
				elif rtype == "event_msg" and payload.get("type") == "token_count":
					info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
					u = info.get("last_token_usage") or {}
					if u:
						# Codex usage is inclusive: cached_input_tokens (and cache_write_input_tokens) are PART of input_tokens and
						# reasoning_output_tokens is PART of output_tokens (total_tokens == input_tokens + output_tokens): count each once.
						cached = int(u.get("cached_input_tokens") or 0)
						_ctx, fresh = self.P._inclusive_input(u.get("input_tokens"), cached)
						cwrite = min(int(u.get("cache_write_input_tokens") or 0), fresh)
						events.append({
							"kind": "request",
							"ts": ts,
							"model": model or payload.get("model") or _model or "gpt",
							**({"effort": effort} if isinstance(effort, str) and effort else {}),
							"input": fresh - cwrite,
							"cache_read": cached,
							"cache_creation": cwrite,
							"output": int(u.get("output_tokens") or 0),
							**self._long_context_extra(model or payload.get("model") or _model or "gpt", fresh, cached, cwrite,
							                           int(u.get("output_tokens") or 0)),
							"tool_uses": [],
						})
				elif rtype == "response_item":
					ptype = payload.get("type")
					if ptype == "function_call":
						canon = self.P.canonical_tool_name(payload.get("name") or "")
						try:
							args = json.loads(payload.get("arguments") or "{}")
						except Exception:
							args = {"raw": payload.get("arguments") or ""}
						cid = payload.get("call_id") or ""
						calls_by_id[cid] = (canon, args, ts)
						events.append({
							"kind": "tool_use_only",
							"ts": ts,
							"tool": canon,
							"args": args,
						})
					elif ptype == "function_call_output":
						cid = payload.get("call_id") or ""
						canon, args, t_use = calls_by_id.get(cid, ("?", {}, ts))
						out = payload.get("output") or ""
						# Only expose the child identifier to dashboard consumers, never the tool output.
						link = {}
						if include_agents and canon == "Agent":
							try:
								resp = json.loads(out) if isinstance(out, str) else out
								if isinstance(resp, dict) and isinstance(resp.get("agent_id"), str):
									link["agent_id"] = resp["agent_id"]
							except ValueError:
								pass
						events.append({
							**link,
							"kind": "tool_result",
							"ts": ts,
							"t_use": t_use,
							"tool": canon,
							"args": args,
							"chars": len(out) if isinstance(out, str) else len(json.dumps(out)),
						})
		return events


PROVIDER = GptProvider()
_model = PROVIDER._configured_model()
if _model and _model not in (PROVIDER.TIERS["top"], PROVIDER.TIERS["deep"]):
	PROVIDER.TIERS = dict(PROVIDER.TIERS, mid=_model)

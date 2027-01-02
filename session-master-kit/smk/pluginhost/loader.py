"""Plugin loading and events, the plugin API and the plugin command dispatch."""
import ast
import contextlib
import contextvars
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time

from smk.ledger import access
from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import demos
from smk.agents import registry
from smk.project import folders
from smk.session import home
from smk.session import inbox
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.base import signals
from smk.pluginhost import names as _names
from smk.base import platform_compat as PC
from smk.base.flat import KL as _KL
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


# ==== plugins (9.10.0) ====
# Project features beside an unmodified master.py: every <plugin folder>/*.py with a register(api) function (INSTRUCTIONS.md
# "Plugins"). Plugins are local project code with the same trust as master.py; the kit never downloads plugins. A plugin that fails to
# load is reported in one line (name + error) and skipped; an exception in a plugin callback is reported and never fails master.py.
PLUGIN_API_VERSION = "11.0.0"	# loop_tick subscriptions require an explicit interval
PLUGIN_EVENTS = ("agent_add", "agent_done", "worker_started", "worker_exited", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_status", "t_done", "handover_check",
                 # 10.1.0: kit actions
                 "master_claim", "inbox_post", "q_asked", "brief_written", "after_demo_queued", "after_demo_done",
                 # 10.2.0: task tokens, other ledger field events
                 "t_tokens", "ledger_event",
                 # 10.1.0: Claude Code hook events (stop-hook, session-hook, event-hook)
                 "stop", "session_start", "subagent_stop", "pre_compact", "notification", "session_end",
                 # 10.9.0: after a compaction (Claude Code / Codex PostCompact)
                 "post_compact", "loop_tick")
HOOK_EVENT_NAMES = {"Stop": "stop", "SessionStart": "session_start", "SubagentStop": "subagent_stop", "PreCompact": "pre_compact",
                    "Notification": "notification", "SessionEnd": "session_end",
                    "PostCompact": "post_compact"}	# hook_event_name -> plugin event
PLUGIN_RESERVED = ("dirs", "files", "enabled", "disabled")	# keys of the "plugins" config object, never plugin names
_PLUGIN_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_PLUGIN_EVENT_CUSTOM = re.compile(r"^plugin\.[A-Za-z][A-Za-z0-9_]*\.[a-z][a-z0-9_]*$")	# 10.1.0: api.emit / api.on custom events
_EMIT_DEPTH = contextvars.ContextVar("emit_depth", default=0)	# nested api.emit() calls of this thread
_SQLITE_CONNS = {}	# 10.1.0: (plugin, path) -> sqlite3 connection of api.sqlite() in the main thread
_SQLITE_OWN = threading.local()	# .conns: the same of any other thread; a connection serves only the thread that opened it


class _Connections(dict):
	"""The connections of one thread. They are closed when the thread ends: one left to the garbage collector keeps its locks until then."""

	def __del__(self):
		for c in self.values():
			try:
				c.close()
			except Exception:
				pass


def _sqlite_close_all():
	"""Close every sqlite connection plugins opened through api.sqlite."""
	for c in list(_SQLITE_CONNS.values()):
		try:
			c.close()
		except Exception:
			pass
	_SQLITE_CONNS.clear()


_QUIET_LOCK = threading.Lock()
_QUIET = []	# [threads inside, sink, stdout and stderr before] while an action runs


@contextlib.contextmanager
def _quiet():
	"""No output of the process while a plugin action runs: the first one in redirects both streams, the last one out restores them."""
	with _QUIET_LOCK:
		if not _QUIET:
			_QUIET[:] = [0, open(os.devnull, "w"), (sys.stdout, sys.stderr)]
			sys.stdout = sys.stderr = _QUIET[1]
		_QUIET[0] += 1
	try:
		yield
	finally:
		with _QUIET_LOCK:
			_QUIET[0] -= 1
			if not _QUIET[0]:
				_count, sink, (sys.stdout, sys.stderr) = _QUIET
				_QUIET.clear()
				sink.close()


_PLUGIN_CMD = re.compile(r"^[a-z][a-z0-9-]*$")
_PLUGINS = None	# list of plugin records after load_plugins()
PLUGIN_CMDS = {}	# command name -> {"func", "help", "args", "min_args", "rec"}
_PLUGINS_REPORTED = [False]


def _plugin_conf():
	"""The "plugins" block of the project configuration (an empty dict when absent)."""
	c = home.CONFIG.get("plugins", {})
	return c if isinstance(c, dict) else {}


def plugin_dirs():
	"""Plugin folders: config "plugins": {"dirs": [...]} (relative to the project), default <folder of master.py>/plugins."""
	dirs = _plugin_conf().get("dirs") or [os.path.join(home.KIT_DIR, "plugins")]
	return [os.path.normpath(os.path.join(home.PROJECT, os.path.expanduser(d))) for d in dirs]


def _vtuple(v):
	"""Version text -> (major, minor, patch) tuple of ints."""
	n = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
	return tuple(n + [0] * (3 - len(n)))


def plugin_requires_ok(requires, have=PLUGIN_API_VERSION):
	"""`requires` = comma-separated clauses like ">=9.10" or ">=9.10, <10" (operators >= > <= < == !=; bare version = >=)."""
	ops = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
	       "==": lambda a, b: a == b, "!=": lambda a, b: a != b}
	for clause in str(requires).split(","):
		clause = clause.strip()
		if not clause:
			continue
		m = re.match(r"^(>=|<=|==|!=|>|<)?\s*(\d+(?:\.\d+){0,2})$", clause)
		if not m:
			raise ValueError("bad requires clause %r" % clause)
		if not ops[m.group(1) or ">="](_vtuple(have), _vtuple(m.group(2))):
			return False
	return True


class _UnknownEvent(ValueError):
	"""Signal a registration error without echoing the supplied event."""


class _InvalidInterval(ValueError):
	"""Identify invalid loop subscriptions without echoing plugin input."""


def _oneline(ex):
	"""Return an exception category without formatting a plugin's message or arguments."""
	if isinstance(ex, _UnknownEvent):
		return "ValueError: unknown event (custom events: plugin.<plugin>.<event>)"
	if isinstance(ex, _InvalidInterval):
		return "ValueError: api.on requires a positive integer interval_seconds for loop_tick only"
	import sqlite3
	if type(ex) is sqlite3.OperationalError:
		return "OperationalError"
	return type(ex).__name__ if type(ex).__module__ == "builtins" else "Exception"


_RUN_BYTES = 1024 * 1024


def _drain(pipe, data):
	"""Drain a child pipe through EOF, retaining a bounded prefix and one overflow byte."""
	with pipe:
		while True:	# the raw descriptor: a daemon thread blocked in a buffered read aborts Python 3.12 at exit
			chunk = os.read(pipe.fileno(), 65536)
			if not chunk:
				return
			data.extend(chunk[:_RUN_BYTES + 1 - len(data)])


def _capture(process, timeout, result):
	"""Read both pipes concurrently with one deadline for the process and inherited handles."""
	deadline = time.monotonic() + timeout
	out, err = bytearray(), bytearray()
	readers = [threading.Thread(target=_drain, args=pair, daemon=True)
	           for pair in ((process.stdout, out), (process.stderr, err))]
	try:
		for thread in readers:
			thread.start()
		for thread in readers:
			thread.join(max(0, deadline - time.monotonic()))
			if thread.is_alive():
				raise subprocess.TimeoutExpired("plugin", timeout)
		process.wait(timeout=max(0, deadline - time.monotonic()))
	except subprocess.TimeoutExpired:
		result["timed_out"] = True
		PC.kill_tree(process)
		process.wait(timeout=5)
		for thread in readers:
			thread.join(1)
	except BaseException:
		PC.kill_tree(process)
		process.wait(timeout=5)
		raise
	return bytes(out), bytes(err)


@contextlib.contextmanager
def _locked_log(path):
	"""Use the state-file lock convention with link checks for both files."""
	path = PC.checked_write_path(path)
	with PC.protected_append(path + ".lock") as lock:
		if not PC.lock_ex(lock, PC.state_files().HOOK_WAIT):
			raise OSError("plugin log busy")
		with PC.protected_append(path) as log:
			yield log


def _as_lines(r):
	"""Normalise a plugin result (None, string or iterable) to a list of non-empty lines."""
	if r is None:
		return []
	if isinstance(r, str):
		return [l for l in r.splitlines() if l.strip()]
	return [str(x) for x in r if x is not None and str(x).strip()]


def _command_shape(command):
	"""Classify the syntax of a plugin command for the plugin log (a bounded prefix; no prediction of permission decisions)."""
	if not isinstance(command, str) or not command:
		return "unknown"
	text = command[:4096].strip()
	for shape, pattern in (("substitution", r"\$\(|`"), ("multiline", r"\n"), ("chain", r"&&|\|\||;"),
	                       ("pipeline", r"\|"), ("redirect", r"[<>]"), ("background", r"&"),
	                       ("change-directory", r"^cd\s"), ("environment", r"^[\w]+="),
	                       ("absolute-path", r"(?:^|\s)(?:/|[a-zA-Z]:[\\/])")):
		if re.search(pattern, text):
			return shape
	return "simple"


class PluginAPI:
	"""The object passed to a plugin's register(api). Registrations take effect only when register() returns without an error."""

	def __init__(self, rec):
		"""Build the api object of one plugin record (name, versions, project/state paths)."""
		self.name = rec["name"]
		self.version = PLUGIN_API_VERSION
		self.kit_version = home.kit_version()
		self.kit_dir = home.KIT_DIR
		self.project_dir = home.PROJECT
		self.improvement_ledger = folders.improvement_ledger(home.PROJECT_RECORD)
		self.state_dir = home.STATE
		self.platform = PC.platform_name()
		self._rec = rec

	def command(self, name, func, help="", args="", min_args=0, writes=False):
		"""New subcommand `master.py NAME ARGS...`: func(list_of_args) -> exit code (None = 0); WRITES: it writes the ledger, so the
		SMK server runs it (smk.session.server_client). Refused (warning, plugin still
		loads) when NAME is a built-in command, already taken by another plugin, or not lower-case letters/digits/'-'."""
		why = None
		if not isinstance(name, str) or not _PLUGIN_CMD.match(name):
			why = "not a valid command name (lower-case letters, digits, '-')"
		elif name in builtin_commands():
			why = "a built-in master.py command has this name"
		elif name in PLUGIN_CMDS:
			why = "already registered by plugin " + PLUGIN_CMDS[name]["rec"]["name"]
		elif name in self._rec["pending_cmds"]:
			why = "registered twice by this plugin"
		elif not callable(func):
			why = "func is not callable"
		if why:
			self._rec["warnings"].append("command '%s' refused: %s" % (name, why))
			return False
		self._rec["pending_cmds"][name] = {"func": func, "help": str(help or ""), "args": str(args or ""), "min_args": int(min_args), "writes": bool(writes)}
		return True

	def _add(self, kind, func):
		"""Register a callback of this kind on the plugin record."""
		if not callable(func):
			raise TypeError(kind + ": func is not callable")
		self._rec[kind].append(func)
		return func

	def on_claim(self, func):
		"""func() -> str or list of lines, printed by `claim` (prefixed [plugin])."""
		return self._add("claim", func)

	def on_status(self, func):
		"""func() -> str or list of lines, printed by `status` and `status-all` (prefixed [plugin])."""
		return self._add("status", func)

	def brief_pitfalls(self, func):
		"""func(job, model, board) -> str or list of lines, appended to the PITFALLS of `brief JOB`."""
		return self._add("pitfalls", func)

	def hook_check(self, func):
		"""func(tool_name, tool_input, data) -> None, ("deny", reason), ("allow", reason) or {"decision": ..., "reason": ...}.
		Runs in `master.py hook` (PreToolUse) before the built-in checks; any deny blocks the call (deny wins over allow)."""
		return self._add("hooks", func)

	def on_prompt(self, func):
		"""func(prompt, data) -> None, a string or a list of lines: text added to the session's context for this user prompt.
		Runs in `master.py prompt-hook` (UserPromptSubmit); the texts of all plugins are joined with newlines, plugins in name order."""
		return self._add("prompt", func)

	def on_stop(self, func):
		"""func(data) -> None, a string or a list of lines: a nudge when the session stops (10.8.0). A non-empty text makes the Stop hook
		block the stop (reason = text), so the master continues with the next task. Runs in `master.py stop-hook`. A stop with
		stop_hook_active (a chained stop) blocks again only for lines not yet shown in this chain (STATE/stop-chain.json), so a chain ends."""
		return self._add("stop", func)

	def on_post_tool(self, func):
		"""func(tool_name, tool_input, data) after a tool call finished; return value ignored (observe only).
		Runs in `master.py post-hook` (PostToolUse) for the tools of that hook entry's matcher; data has "tool_response"."""
		return self._add("post", func)

	def on_session_start(self, func):
		"""func(source, data) -> None, a string or a list of lines: text added to the context of a starting session (source = startup,
		resume, clear or compact). Runs in `master.py session-hook` (SessionStart); texts joined like on_prompt."""
		return self._add("session", func)

	def service(self, name, check, start=None, stop=None, used=None, managed=True):
		"""Add a service of the master (smk/session/services.py): a background program the master session owns. CHECK() -> {"state":
		"alive" | "dead" | "unknown" | "stopped" | "foreign", "pid": N, "owner": {...}, "detail": "..."}; START(env) starts it with the
		environment ENV (per-session variables removed, the owner record added); STOP() stops it for a restart; USED() -> whether the
		project uses it (default True). `claim` restarts a program of a former master, the task loop restarts a dead one; MANAGED=False
		only shows and verifies it. NAME: lower-case letters, digits, '-'; a built-in service name is refused.
		A managed child publishes its PID, waits for smk.base.suspension.ready() and checks suspension.active() before each
		dispatch and at least once per second. Its stop callback must verify the recorded generation before signalling."""
		from smk.session import services
		if not isinstance(name, str) or not _PLUGIN_CMD.match(name) or not callable(check) or name in services.KIT_NAMES:
			self._rec["warnings"].append("service %r refused: invalid or taken name, or check is not callable" % (name,))
			return None
		for func in (start, stop, used):
			if func is not None and not callable(func):
				raise TypeError("service(%s): start, stop and used must be callable" % name)
		svc = services.Service(name, check, start, stop, used, managed=managed, origin=self.name)
		self._rec.setdefault("services", []).append(svc)
		return svc

	def on(self, event, func, *, interval_seconds=None):
		"""Subscribe to a read-only event payload. For loop_tick, specify the minimum whole seconds between calls."""
		if event not in PLUGIN_EVENTS and not (isinstance(event, str) and _PLUGIN_EVENT_CUSTOM.match(event)):
			raise _UnknownEvent("unknown event (custom events: plugin.<plugin>.<event>)")
		if not callable(func):
			raise TypeError("on(%s): func is not callable" % event)
		if event == "loop_tick":
			if type(interval_seconds) is not int or not 1 <= interval_seconds <= 2**53 - 1:
				raise _InvalidInterval("on(loop_tick): interval_seconds must be a positive integer in 1..9007199254740991")
			name = getattr(func, "__name__", None) or type(func).__name__
			key = f"plugin:{self.name}:{name.replace(':', '_')}"
			entries = self._rec.setdefault("loop_intervals", [])
			count = sum(1 for item in entries if item["id"] == key or item["id"].startswith(key + ":")) + 1
			label = name.strip("_<>").replace("_", " ").capitalize() or "Callback"
			if count > 1:
				key, label = f"{key}:{count}", f"{label} ({count})"
			entries.append(dict(id=key, plugin=self.name, text=label, seconds=interval_seconds))
		elif interval_seconds is not None:
			raise _InvalidInterval("interval_seconds applies only to loop_tick")
		self._rec["events"].setdefault(event, []).append(func)
		return func

	def emit(self, event, payload=None, **fields):
		"""10.1.0: fire the custom event plugin.<this plugin>.<EVENT> (EVENT: lower-case letters, digits, '_') to every plugin that
		registered it with api.on(); payload = dict PAYLOAD + FIELDS (same rules as kit events: small fields, large data as *_path).
		Returns the number of callbacks called. Nested emits deeper than 5 are dropped."""
		if not isinstance(event, str) or not re.match(r"^[a-z][a-z0-9_]*$", event):
			raise ValueError("emit: event name must be lower-case letters, digits, '_'")
		if _EMIT_DEPTH.get() >= 5:
			return 0
		full = "plugin.%s.%s" % (self.name, event)
		data = dict(payload or {})
		data.update(fields)
		data = {k: v for k, v in data.items() if isinstance(k, str) and k not in ("event", "time")}
		n = sum(len(r["events"].get(full, [])) for r in loaded_plugins())
		depth = _EMIT_DEPTH.set(_EMIT_DEPTH.get() + 1)
		try:
			plugin_event(full, **data)
		finally:
			_EMIT_DEPTH.reset(depth)
		return n

	def config(self, section=None):
		"""Copy of session-master-config.json "plugins": {SECTION: {...}} (default SECTION = this plugin's name); {} when missing."""
		v = _plugin_conf().get(section or self.name, {})
		return json.loads(json.dumps(v)) if isinstance(v, dict) else {}

	def state_path(self, name):
		"""Path of a file of this plugin under <state dir>/plugins/<plugin>/ (the folder is created)."""
		leaf = os.path.basename(str(name))
		if not _PLUGIN_NAME.fullmatch(self.name) or self.name != self._rec["name"] or leaf in ("", ".", ".."):
			raise ValueError("invalid plugin state name")
		d = os.path.join(home.STATE, "plugins", self.name)
		path = os.path.join(d, leaf)
		PC.checked_write_path(path)
		os.makedirs(d, exist_ok=True)
		PC.checked_write_path(path)
		return path

	def sqlite(self, name):
		"""10.1.0: sqlite3 connection to <state dir>/plugins/<plugin>/<basename of NAME> (this plugin's private DB), set up for several
		processes: journal_mode=WAL, busy_timeout 5000 ms, synchronous=NORMAL, autocommit (isolation_level=None; group writes with
		BEGIN IMMEDIATE ... COMMIT). One connection per plugin + name and thread, closed at the end of the thread or
		process. Errors raise sqlite3.Error (caught like any callback error when not handled)."""
		import sqlite3
		path = self.state_path(name)
		for suffix in ("-shm", "-wal", "-journal"):
			PC.checked_write_path(path + suffix)
		key = (self.name, path)
		main = threading.current_thread() is threading.main_thread()
		conns = _SQLITE_CONNS if main else _SQLITE_OWN.__dict__.setdefault("conns", _Connections())
		c = conns.get(key)
		if c is not None:
			return c
		c = sqlite3.connect(path, timeout=5.0, isolation_level=None)
		try:
			c.execute("PRAGMA busy_timeout=5000")
			c.execute("PRAGMA journal_mode=WAL")
			c.execute("PRAGMA synchronous=NORMAL")
		except Exception:
			c.close()
			raise
		if main and not conns:
			import atexit
			atexit.register(_sqlite_close_all)
		conns[key] = c
		return c

	# ---- 10.1.0 actions: each runs the same code as the CLI command, its output is suppressed (never sent to a hook's stdout);
	# any error or refusal (SystemExit, BLOCKED (master lock), exception) is logged and returns None / False. Plugins never start
	# Claude agents: api.post / api.ask ask the master instead.
	def _act(self, what, func, *a, **k):
		"""Run FUNC for an api method, logging only its outcome."""
		try:
			with _quiet():
				r = func(*a, **k)
		except (Exception, SystemExit) as ex:
			blocked = isinstance(ex, (KitError, SystemExit)) and "BLOCKED (master lock)" in str(ex)
			self.log(what, "FAILED:", "BLOCKED (master lock)" if blocked else _oneline(ex))
			return None
		self.log(what, "completed")
		return r

	def post(self, text):
		"""Post TEXT to the master inbox as `plugin:<name>` (= `master.py post --from plugin:<name> TEXT`); post number or None."""
		if not isinstance(text, str) or not text.strip():
			self.log("post FAILED: empty text")
			return None
		return self._act("post", inbox.post, "plugin:" + self.name, text)

	def ask(self, title, text, options=None, default=None):
		"""Numbered question (`q-add`, ledger when configured; master-only like the CLI): OPTIONS (list) are appended as
		"(a) ... (b) ...", DEFAULT is a letter or text. Q number or None (also when this session is not the master: BLOCKED)."""
		if not title or not text:
			self.log("ask FAILED: title and text are required")
			return None
		q = str(text).strip()
		if options:
			q += " " + " ".join("(%s) %s" % (chr(97 + i), o) for i, o in enumerate(list(options)[:26]))
		return self._act("ask", access.current(_submod).q_add, q, title=str(title), default=str(default) if default else None)

	def task(self, title, text):
		"""Numbered task (`t-add --source plugin:<name>`; master-only like the CLI). T number or None."""
		if not title or not text:
			self.log("task FAILED: title and text are required")
			return None
		return self._act("task", access.current(_submod).t_add, str(text), str(title), "plugin:" + self.name)

	def spawn(self, argv, what, log_path=None):
		"""Start ARGV (list, no shell) DETACHED and register it like `proc-add` (owner: the live master's name, else plugin:<name>),
		so procs / proc-wait / status-all see it. Output -> LOG_PATH (default state_path("spawn.log")). pid or None. Never for agents."""
		from smk.base import suspension
		if suspension.active():
			return None
		if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(x, str) for x in argv):
			self.log("spawn FAILED: argv must be a non-empty list of strings")
			return None

		def go():
			"""Start the detached process and register it as a process of the live master."""
			default = PC.checked_write_path(self.state_path("spawn.log"))
			log = PC.checked_write_path(os.path.join(home.PROJECT, os.path.expanduser(log_path))) if log_path else default
			if not home.under(log, os.path.dirname(default)):
				allowed = self.config().get("spawn_logs", [])
				if not isinstance(allowed, list) or not any(
				        isinstance(p, str) and log == PC.checked_write_path(os.path.join(home.PROJECT, os.path.expanduser(p)))
				        for p in allowed):
					raise ValueError("unregistered spawn log")
			with PC.protected_append(log) as stream:
				if suspension.active():
					return None
				pid = processes.spawn_detached(list(argv), stream)
			owner = (master_lock.live_lock() or {}).get("name") or "plugin:" + self.name
			registry.proc_add(owner, pid, "%s (plugin %s)" % (what, self.name), log=log, detached=True)
			return pid
		return self._act("spawn", go)

	def after_demo(self, cmd):
		"""Queue CMD like `master.py after-demo CMD` (same refusal: empty or starting with "-"). Queue number or None."""
		if not isinstance(cmd, str) or not cmd.strip() or cmd.lstrip().startswith("-"):
			self.log("after_demo FAILED: refused command")
			return None
		owner = (master_lock.live_lock() or {}).get("name") or "plugin:" + self.name
		return self._act("after_demo", demos.after_demo_add, cmd, None, owner)

	def lock(self, name, timeout=10.0):
		"""Context manager: cross-process exclusive lock file <state dir>/plugins/<plugin>/<NAME>.lock (kit lock helpers, all OSes).
		Yields True when held, False after TIMEOUT seconds without it (the block still runs; check the value)."""
		api = self

		@contextlib.contextmanager
		def cm():
			"""Context manager for api.lock: an exclusive named lock with timeout."""
			stack, got, n = contextlib.ExitStack(), False, 0
			try:
				f = stack.enter_context(PC.protected_append(api.state_path(os.path.basename(str(name)) + ".lock")))
				end = time.time() + max(0.0, float(timeout))
				while True:
					if locking.lock_try(f):
						got = True
						break
					if time.time() >= end:
						api.log("lock timeout")
						break
					time.sleep(PC.backoff(n, 0.005, 0.1))
					n += 1
			except Exception as ex:
				api.log("lock FAILED:", _oneline(ex))
			try:
				yield got
			finally:
				stack.close()
		return cm()

	def run(self, args, timeout=10, cwd=None, env=None):
		"""Run a SHORT command: ARGS is a list (never a shell; a string is refused). The process (group) is killed after TIMEOUT
		seconds. Returns a dict {rc, stdout, stderr, timed_out, ok, error, stdout_path, stderr_path}: stdout/stderr are cut to 4096
		characters, longer output (up to 1 MiB per stream) is saved under the plugin's state folder and named in *_path (else None). Logged to
		plugin.log and to the config "plugin_command_log" file (JSON lines). Never raises; errors give ok False."""
		res = {"rc": None, "stdout": "", "stderr": "", "timed_out": False, "ok": False, "error": None, "stdout_path": None,
		       "stderr_path": None}
		t0 = time.time()
		if not isinstance(args, (list, tuple)) or not args or not all(isinstance(x, str) for x in args):
			res["error"] = "args must be a non-empty list of strings (no shell)"
			self._run_log(args, cwd, res, t0)
			return res
		try:
			to = max(0.1, float(timeout))
			kw = PC.group_kwargs()
			e = None
			if env:
				e = dict(os.environ)
				e.update({str(k): str(v) for k, v in env.items()})
			p = subprocess.Popen(list(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
			                     cwd=cwd or home.PROJECT, env=e, **kw)
			out, err = _capture(p, to, res)
			res["rc"] = p.returncode
			stamp = time.strftime("%Y%m%d-%H%M%S") + "-%d" % p.pid
			for k, data in (("stdout", out), ("stderr", err)):
				txt = data[:_RUN_BYTES].decode("utf-8", "replace")
				if len(data) > _RUN_BYTES:
					txt += "\n...[capture limit reached]"
				if len(txt) > PAYLOAD_STR_MAX:
					path = self.state_path("run-%s.%s.txt" % (stamp, k))
					with PC.protected_append(path, exclusive=True) as f:
						f.write(txt.encode())
					res[k + "_path"] = path
					txt = txt[:PAYLOAD_STR_MAX] + "\n...[truncated %d chars; capture: %s_path]" % (len(txt) - PAYLOAD_STR_MAX, k)
				res[k] = txt
			res["ok"] = res["rc"] == 0 and not res["timed_out"]
			if res["timed_out"]:
				res["error"] = "timeout after %s (process group killed)" % PC.format_seconds(to)
		except Exception as ex:
			res["error"] = _oneline(ex)
		self._run_log(args, cwd, res, t0)
		return res

	def _run_log(self, args, cwd, res, t0):
		"""Log an api.run call (and append it to the optional command log)."""
		shape = _command_shape(args[0] if isinstance(args, (list, tuple)) and args else None)
		seconds = round(time.time() - t0, 3)
		self.log("run", shape, "rc=%s ok=%s timed_out=%s seconds=%s" % (res["rc"], res["ok"], res["timed_out"], PC.format_seconds(seconds, unit=False)))
		pat = home.CONFIG.get("plugin_command_log")
		if not pat or not isinstance(pat, str):
			return
		try:
			path = os.path.expanduser(pat.replace("YYYY-MM-DD", timefmt.format_local(fmt="%Y-%m-%d")))
			if not os.path.isabs(path):
				path = os.path.join(home.PROJECT, path)
			rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": "plugin:" + self.name, "shape": shape,
			       "rc": res["rc"], "ok": res["ok"], "timed_out": res["timed_out"], "seconds": seconds}
			with _locked_log(path) as f:
				if f.seek(0, os.SEEK_END):
					f.seek(-1, os.SEEK_END)
					if f.read(1) != b"\n":
						f.write(b"\n")
				f.write(json.dumps(rec).encode() + b"\n")
		except Exception:
			pass

	def notify(self, text, title=None):
		"""Record the message in plugin.log; always False (no desktop notification is sent)."""
		self.log("notify:", str(title or ""), str(text)[:500])
		return False

	def log(self, *parts):
		"""Append one timestamped line to <state dir>/plugins/<plugin>/plugin.log."""
		try:
			with PC.protected_append(self.state_path("plugin.log")) as f:
				f.write((time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(p) for p in parts).replace("\n", " ") + "\n").encode())
		except Exception:
			pass


def _new_plugin_rec(name, path):
	"""Empty registry record of a plugin (state, callbacks and commands it registers)."""
	return {"name": name, "path": path, "state": "?", "version": "?", "description": "", "error": None, "warnings": [],
	        "pending_cmds": {}, "commands": [], "claim": [], "status": [], "pitfalls": [], "hooks": [], "prompt": [], "post": [], "session": [], "stop": [],
	        "events": {}}


def _load_plugin(rec):
	"""Import the plugin file of REC and run its register(api); records state, errors and warnings in REC."""
	import importlib.util
	modname = "session_master_plugin_" + rec["name"]
	old_bc = sys.dont_write_bytecode
	sys.dont_write_bytecode = True	# no __pycache__ in the project's plugin folder
	try:
		spec = _KL.spec(modname, rec["path"])
		mod = importlib.util.module_from_spec(spec)
		sys.modules[modname] = mod
		spec.loader.exec_module(mod)
		rec["version"] = str(getattr(mod, "version", None) or getattr(mod, "__version__", None) or "?")
		rec["description"] = ((getattr(mod, "__doc__", None) or "").strip().splitlines() or [""])[0][:120]
		req = getattr(mod, "requires", None)
		if req and not plugin_requires_ok(req):
			rec["state"], rec["error"] = "skipped", "requires %s, plugin API is %s" % (req, PLUGIN_API_VERSION)
			return
		reg = getattr(mod, "register", None)
		if not callable(reg):
			sys.modules.pop(modname, None)
			rec["state"], rec["error"] = "failed", "TypeError: no register(api) function"
			return
		reg(PluginAPI(rec))
	except (Exception, SystemExit) as ex:
		sys.modules.pop(modname, None)
		rec["state"], rec["error"] = "failed", _oneline(ex)
		for k in ("claim", "status", "pitfalls", "hooks", "prompt", "post", "session", "stop"):
			rec[k] = []
		rec["events"], rec["pending_cmds"], rec["services"] = {}, {}, []
		return
	finally:
		sys.dont_write_bytecode = old_bc
	for name, c in rec["pending_cmds"].items():
		if name in PLUGIN_CMDS:	# taken by a plugin loaded earlier: the first one (by name) keeps it
			rec["warnings"].append("command '%s' refused: already registered by plugin %s" % (name, PLUGIN_CMDS[name]["rec"]["name"]))
			continue
		PLUGIN_CMDS[name] = dict(c, rec=rec)
		rec["commands"].append(name)
	rec["pending_cmds"] = {}
	rec["state"] = "loaded"
	if rec["name"] == "task_progress" and "t-est" in rec["commands"] and callable(getattr(mod, "compute_view", None)):
		mod._smk_progress_commands = frozenset(rec["commands"])
		rec["task_progress"] = mod	# use the registered implementation, including a custom plugin directory


def load_plugins(force=False):
	"""Load every plugin once per process, in name order. Config "plugins": {"dirs": [...], "files": [...], "enabled": [...],
	"disabled": [...], "<plugin>": {...}}; env MASTER_NO_PLUGINS=1 loads none."""
	global _PLUGINS
	if _PLUGINS is not None and not force:
		return _PLUGINS
	_PLUGINS = []
	PLUGIN_CMDS.clear()
	if os.environ.get("MASTER_NO_PLUGINS") == "1":
		return _PLUGINS
	c = _plugin_conf()
	enabled = c.get("enabled")
	disabled = set(c.get("disabled") or [])
	paths = []
	for d in plugin_dirs():
		paths += sorted(glob.glob(os.path.join(glob.escape(d), "*.py")))
	paths += [os.path.normpath(os.path.join(home.PROJECT, os.path.expanduser(f))) for f in (c.get("files") or [])]
	found, dups = {}, []
	for p in paths:
		name = os.path.splitext(os.path.basename(p))[0]
		if name.startswith("_"):	# helper modules (_common.py, __init__.py) are not plugins
			continue
		if name in found:
			if os.path.normcase(found[name]) != os.path.normcase(p):
				dups.append((name, p))
			continue
		found[name] = p
	for name in sorted(found):
		rec = _new_plugin_rec(name, found[name])
		if name in PLUGIN_RESERVED or not _PLUGIN_NAME.match(name):
			rec["state"], rec["error"] = "failed", "invalid plugin name (letters, digits, '_'; not %s)" % "/".join(PLUGIN_RESERVED)
		elif name in disabled or (isinstance(enabled, list) and name not in enabled):
			rec["state"] = "disabled"
		elif not os.path.isfile(found[name]):
			rec["state"], rec["error"] = "failed", "file not found"
		else:
			_load_plugin(rec)
		_PLUGINS.append(rec)
	for name, p in dups:
		rec = _new_plugin_rec(name, p)
		rec["state"], rec["error"] = "failed", "duplicate plugin name (loaded from %s)" % found[name]
		_PLUGINS.append(rec)
	return _PLUGINS


def loaded_plugins():
	"""Plugin records in state `loaded` (empty list on any error)."""
	try:
		return [r for r in load_plugins() if r["state"] == "loaded"]
	except Exception:
		return []


def _plugin_error_log(rec, what, ex):
	"""Append one line (time, plugin, hook, exception type) to STATE/plugin-errors.jsonl, trimmed to the last 200 lines
	once it exceeds 400 lines; never raises."""
	try:
		path = os.path.join(home.STATE, "plugin-errors.jsonl")
		line = json.dumps({"ts": time.time(), "plugin": rec["name"], "hook": what, "type": _oneline(ex)})
		with _locked_log(path) as f:
			f.write(line.encode() + b"\n")
			size = f.seek(0, os.SEEK_END)
			f.seek(max(0, size - 262144))
			lines = f.read(262144).decode("utf-8", "replace").splitlines()
			if size > 262144:
				lines = lines[1:]
			if len(lines) > 400 or size > 262144:
				f.truncate(0)
				f.write(("\n".join(lines[-200:]) + "\n").encode())
	except Exception:
		pass


def plugin_error_count():
	"""Number of lines in STATE/plugin-errors.jsonl (0 when missing or unreadable)."""
	try:
		with open(os.path.join(home.STATE, "plugin-errors.jsonl"), encoding="utf-8") as f:
			return sum(1 for l in f if l.strip())
	except Exception:
		return 0


def plugin_call(rec, what, func, *a):
	"""Call a plugin callback; a failure is printed to stderr, logged to STATE/plugin-errors.jsonl and returns None."""
	try:
		return func(*a)
	except (Exception, SystemExit) as ex:
		print("plugin %s: %s failed: %s" % (rec["name"], what, _oneline(ex)), file=sys.stderr)
		_plugin_error_log(rec, what, ex)
		return None


def plugin_problems():
	"""One line per failed/skipped plugin and per refused registration."""
	out = []
	for r in load_plugins():
		if r["state"] in ("failed", "skipped"):
			out.append("plugin %s: %s: %s" % (r["name"], r["state"], r["error"]))
		out += ["plugin %s: %s" % (r["name"], w) for w in r["warnings"]]
	return out


def plugin_report():
	"""Print plugin_problems() to stderr once per process (every command except the hooks and `plugins`)."""
	if _PLUGINS_REPORTED[0]:
		return
	_PLUGINS_REPORTED[0] = True
	try:
		for l in plugin_problems():
			print(l, file=sys.stderr)
	except Exception:
		pass


def plugin_lines(kind, *a, prefix=True):
	"""Lines of every loaded plugin's KIND callbacks ("claim", "status", "pitfalls")."""
	from smk.base import suspension
	if suspension.active() and kind in ("claim", "session", "prompt", "status"):
		return []
	out = []
	for rec in loaded_plugins():
		for f in rec[kind]:
			for l in _as_lines(plugin_call(rec, "on_" + kind if kind != "pitfalls" else "brief_pitfalls", f, *a)):
				out.append(("[%s] " % rec["name"] if prefix else "") + l)
	return out


def plugin_print(kind):
	"""Print the plugin lines of this kind (claim/status)."""
	for l in plugin_lines(kind):
		print(l)


PAYLOAD_STR_MAX = 4096	# 10.1.0: longer string fields are cut (marker added); large data travels as a *_path field


def _payload_fields(payload):
	"""10.1.0: payload rules: str fields > PAYLOAD_STR_MAX chars are cut with a marker; every `*_path` field (a file path) is made
	absolute and gets `*_size` (bytes) when the file exists and no size was given."""
	out = dict(payload)
	for k, v in list(out.items()):
		if isinstance(v, str) and len(v) > PAYLOAD_STR_MAX:
			out[k] = v[:PAYLOAD_STR_MAX] + "\n...[truncated %d chars; full data: the *_path field(s) of this event]" % (len(v) - PAYLOAD_STR_MAX)
		if k.endswith("_path") and isinstance(v, str) and v:
			p = os.path.expanduser(v)
			if not os.path.isabs(p):
				p = os.path.join(home.REPO, p)
			out[k] = os.path.normpath(p)
			sk = k[:-5] + "_size"
			if sk not in payload:
				try:
					out[sk] = os.path.getsize(out[k])
				except OSError:
					out[sk] = None
	return out


def loop_intervals():
	"""Registered callback defaults for the Task Loop panel, excluding skipped and failed plugins."""
	return [dict(row) for rec in loaded_plugins() for row in rec.get("loop_intervals", ())]


def _tick_due(rec, index, settings):
	"""Claim one callback's interval before calling it, even when its previous attempt raised."""
	entry = rec["loop_intervals"][index]
	key = entry["id"]
	edit = settings.get(key) if isinstance(settings, dict) else None
	seconds = entry["seconds"]
	if isinstance(edit, dict):
		if edit.get("enabled") is False:
			return False
		value = edit.get("seconds")
		if type(value) is int and 1 <= value <= 2**53 - 1:
			seconds = value
	last = rec.setdefault("last_tick", {})
	now = time.monotonic()
	if key in last and now - last[key] < seconds:
		return False
	last[key] = now
	return True


def plugin_event(event, **payload):
	"""Call every plugin's callbacks for EVENT with a read-only payload; never raises."""
	try:
		from smk.base import suspension
		if suspension.active():
			return
		import types
		recs = [r for r in loaded_plugins() if r["events"].get(event)]
		if not recs:
			return
		data = types.MappingProxyType(dict(_payload_fields(payload), event=event, time=timefmt.format_local()))
		if event == "loop_tick":
			settings = home.P.saved_settings(home.STATE, home.CONFIG).get("task_loop_nudges")
		for rec in recs:
			for index, f in enumerate(rec["events"][event]):
				if event == "loop_tick" and not _tick_due(rec, index, settings):
					continue
				plugin_call(rec, "event " + event, f, data)
	except Exception:
		pass


def _plugin_decision(r):
	"""Normalise a plugin hook result to (`deny`|`allow`, reason), or None."""
	if r is None:
		return None
	if isinstance(r, str):
		r = (r, "")
	if isinstance(r, dict):
		r = (r.get("decision"), r.get("reason", ""))
	if isinstance(r, (tuple, list)) and r and str(r[0]).lower() in ("deny", "allow"):
		return str(r[0]).lower(), (str(r[1]) if len(r) > 1 and r[1] else "")
	return None


def plugin_hook_checks(data):
	"""(deny reasons, allow reasons) of every loaded plugin's hook_check for one PreToolUse call."""
	import types
	deny, allow = [], []
	recs = [r for r in loaded_plugins() if r["hooks"]]
	if not recs:
		return deny, allow
	tool = data.get("tool_name", "")
	inp = types.MappingProxyType(dict(data.get("tool_input", {}) or {}))
	ro = types.MappingProxyType(dict(data))
	for rec in recs:
		for f in rec["hooks"]:
			d = _plugin_decision(plugin_call(rec, "hook_check", f, tool, inp, ro))
			if d:
				(deny if d[0] == "deny" else allow).append("%s: %s" % (rec["name"], d[1] or d[0]))
	return deny, allow


def prompt_text(r):
	"""on_prompt return value -> text ("" for nothing): a string as is (trailing newlines removed), a list joined with newlines."""
	if r is None:
		return ""
	if isinstance(r, str):
		return r.rstrip("\r\n") if r.strip() else ""
	if isinstance(r, (list, tuple)):
		return "\n".join(_as_lines(r))
	return ""


def plugin_hook_event(event, data):
	"""10.1.0: fire plugin event EVENT with the hook JSON fields as payload ("event"/"time" are set by plugin_event)."""
	plugin_event(event, **{k: v for k, v in data.items() if isinstance(k, str) and k not in ("event", "time")})


_BUILTIN_COMMANDS_FN = [None]	# returns the names of the built-in commands; without one the function registered with signals answers


def register_builtin_commands(func):
	"""Register FUNC() -> the names of the built-in commands; the plugin host asks it instead of reading the command table."""
	_BUILTIN_COMMANDS_FN[0] = func


def builtin_commands():
	"""Names of the built-in commands (empty before the entry file registered them)."""
	return (_BUILTIN_COMMANDS_FN[0] or signals.commands)()


def plugin_command(cmd, args):
	"""Run a plugin command; False when CMD is not one."""
	if cmd in builtin_commands():
		return False
	load_plugins()
	c = PLUGIN_CMDS.get(cmd)
	if not c:
		return False
	if len(args) < c["min_args"]:
		raise KitError("usage: master.py %s %s\n  missing arguments (plugin %s)" % (cmd, c["args"], c["rec"]["name"]), code=2)
	try:
		rc = c["func"](list(args))
	except (KitError, SystemExit):
		raise
	except Exception as ex:
		raise KitError("plugin %s: command %s failed: %s" % (c["rec"]["name"], cmd, _oneline(ex)))
	if isinstance(rc, int) and not isinstance(rc, bool) and rc:
		raise KitError(code=rc)
	return True


KNOWN_PLUGIN_COMMANDS = {"improvements": "master_notes", "q-request": "master_notes", "q-requests": "master_notes",
                         "q-promote": "master_notes", "q-dismiss": "master_notes"}	# example-plugin commands the kit knows by name


def known_plugin_command_notice(cmd):
	"""Return "<cmd>: provided by plugin <name>, not installed" when CMD belongs to a known example plugin that did not load, else None."""
	name = KNOWN_PLUGIN_COMMANDS.get(cmd)
	if not name or cmd in builtin_commands() or cmd in PLUGIN_CMDS:
		return None
	return "%s: provided by plugin %s, not installed (copy examples/plugins/%s.py to the plugins folder)" % (cmd, name, name)


MASTER_HOLDERS = ("M", "master", "main")	# the variable names plugins give the module of master.py


def master_name_uses(path):
	"""Names of master.py that the plugin file PATH reads as `M.name`, `master.name` or `main.name`: (names the compatibility layer answers, names master does not have)."""
	try:
		with open(path, encoding="utf-8") as f:
			tree = ast.parse(f.read())
	except (OSError, SyntaxError, ValueError):
		return [], []
	used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in MASTER_HOLDERS}
	moved = sorted(n for n in used if n in _names.OWNER)
	known = set(_names.OWNER) | set(_names.SUBMOD_EXPORTS) | set(_names.LAZY_FUNCS) | set(_names.STDLIB) | {"open", "_submod", "_SUBMODS", "PC", "P"}
	return moved, sorted(n for n in used if n not in known and not n.startswith("__"))


def _name_list(items):
	"""Comma list of at most 8 items with the number of the rest."""
	limit = 8
	return ", ".join(items[:limit]) + (" (+%d more)" % (len(items) - limit) if len(items) > limit else "")


def plugins_cmd(check=False):
	"""`plugins [--check]`: one line per plugin (state, version, what it registered). --check: exit 1 when a plugin failed, was
	skipped or had a registration refused (loads and registers the plugins, runs none of their commands or callbacks)."""
	recs = load_plugins()
	dirs = plugin_dirs()
	rp = os.path.realpath(home.PROJECT)
	print("plugin API %s; folders: %s" % (PLUGIN_API_VERSION, ", ".join(
		"%s%s" % (PC.posix_path(os.path.relpath(os.path.realpath(d), rp)) if home.under(os.path.realpath(d), rp) else d,
		          "" if os.path.isdir(d) else " (missing)") for d in dirs)))
	if os.environ.get("MASTER_NO_PLUGINS") == "1":
		print("MASTER_NO_PLUGINS=1: no plugin loaded")
	if not recs:
		print("no plugins")
	bad = 0
	for r in recs:
		if r["state"] == "loaded":
			ev = sorted(r["events"])
			parts = ["commands: " + (", ".join(r["commands"]) or "-")]
			for k, label in (("claim", "claim"), ("status", "status"), ("pitfalls", "brief"), ("hooks", "hook"), ("prompt", "prompt"),
			                 ("post", "post-tool"), ("session", "session-start"), ("stop", "stop")):
				if r[k]:
					parts.append("%s: %d" % (label, len(r[k])))
			if ev:
				parts.append("events: " + ", ".join(ev))
			print("LOADED   %s %s | %s%s" % (r["name"], r["version"], "; ".join(parts), (" | " + r["description"]) if r["description"] else ""))
		elif r["state"] == "disabled":
			print("DISABLED %s (config plugins.disabled / plugins.enabled)" % r["name"])
		else:
			bad += 1
			print("%s %s %s | %s" % (r["state"].upper().ljust(8), r["name"], r["version"], r["error"]))
		for w in r["warnings"]:
			bad += 1
			print("WARNING  %s: %s" % (r["name"], w))
		if r["state"] == "loaded":
			moved, unknown = master_name_uses(r["path"])
			if moved:
				print("NOTE     %s: uses names of the old master.py, answered by the compatibility layer: %s" % (r["name"], _name_list(moved)))
			if unknown:
				print("NOTE     %s: uses names master.py does not have: %s" % (r["name"], _name_list(unknown)))
	n_err = plugin_error_count()
	if n_err:
		print("plugin callback failures logged: %d (STATE/plugin-errors.jsonl)" % n_err)
	if check:
		print("plugins --check: %s" % ("OK" if not bad else "%d problem(s)" % bad))
		return 1 if bad else 0
	return 0

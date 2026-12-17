"""Plugin loader, plugin api and prompt/post/session hooks of master.py; run inside its namespace by master._include."""
# ==== plugins (9.10.0) ====
# Project features beside an unmodified master.py: every <plugin folder>/*.py with a register(api) function (INSTRUCTIONS.md
# "Plugins"). Plugins are local project code with the same trust as master.py; the kit never downloads plugins. A plugin that fails to
# load is reported in one line (name + error) and skipped; an exception in a plugin callback is reported and never fails master.py.
PLUGIN_API_VERSION = "10.2.0"	# 10.1.0: on_prompt (UserPromptSubmit), on_post_tool (PostToolUse); 10.2.0: t_tokens event
PLUGIN_EVENTS = ("agent_add", "agent_done", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_status", "t_done", "handover_check",
                 # 10.1.0: kit actions
                 "master_claim", "inbox_post", "q_asked", "brief_written", "after_demo_queued", "after_demo_done",
                 # 10.2.0: task tokens, other ledger field events
                 "t_tokens", "ledger_event",
                 # 10.1.0: Claude Code hook events (stop-hook, session-hook, event-hook)
                 "stop", "session_start", "subagent_stop", "pre_compact", "notification", "session_end",
                 # 10.9.0: after a compaction (Claude Code / Codex PostCompact)
                 "post_compact")
HOOK_EVENT_NAMES = {"Stop": "stop", "SessionStart": "session_start", "SubagentStop": "subagent_stop", "PreCompact": "pre_compact",
                    "Notification": "notification", "SessionEnd": "session_end",
                    "PostCompact": "post_compact", "PreCompress": "pre_compact"}	# hook_event_name -> plugin event (PreCompress: Gemini CLI)
PLUGIN_RESERVED = ("dirs", "files", "enabled", "disabled")	# keys of the "plugins" config object, never plugin names
BUILTIN_COMMANDS = frozenset((
	"claim", "status", "who", "am-i", "hook", "post", "inbox", "ack", "proc-add", "agent-add", "agent-run", "agent-message", "agent-done", "tokens", "procs",
	"proc-wait", "after-demo", "after-demo-watch", "after-demo-list", "after-demo-clear", "demo-open", "q-add", "q-ask", "q-reply", "q-list", "q-asked",
	"q-answer", "q-handled", "q-done", "q-history", "t-history", "t-trace", "q-reopen", "t-reopen", "ledger-stats", "ledger-import", "t-add", "t-amend", "t-list", "t-status",
	"t-done", "brief", "brief-check", "brief-launch", "keep-list", "close-status", "q-note", "q-picture", "q-edit", "code-agents", "status-all", "archive", "start-load",
	"handover-age", "agent-hook", "stop-hook", "version", "stats", "platform-check", "caffeine", "plugins", "plugin-api", "help", "install", "migrate",
	"prompt-hook", "post-hook", "session-hook", "event-hook",
	# 10.2.0
	"t-tokens", "t-set", "t-redo", "t-spend", "t-wait", "t-link", "t-size", "t-check", "q-cost", "q-rule", "report",
	# 10.5.0
	"lock-files", "unlock-files", "file-locks", "dashboard", "fence", "archive-state",
	# T80
	"t-show", "q-show",
	# 10.9.0
	"t-pause", "t-resume", "context-tune",
	# 10.10.0
	"t-prerelease", "t-postrelease", "t-block", "t-release", "t-project", "q-project", "push-record", "push-check", "t-provider-check", "compact-ready", "copy", "copies", "copy-refresh", "merge-copies", "sweep-work", "maintenance", "recurring",
	"heavy", "machine", "helper", "rules", "handover-refresh", "ci-timings-import"))
_PLUGIN_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_PLUGIN_EVENT_CUSTOM = re.compile(r"^plugin\.[A-Za-z][A-Za-z0-9_]*\.[a-z][a-z0-9_]*$")	# 10.1.0: api.emit / api.on custom events
_EMIT_DEPTH = [0]
_SQLITE_CONNS = {}	# 10.1.0: (plugin, path) -> sqlite3 connection of api.sqlite()


def _sqlite_close_all():
	"""Close every sqlite connection plugins opened through api.sqlite."""
	for c in list(_SQLITE_CONNS.values()):
		try:
			c.close()
		except Exception:
			pass
	_SQLITE_CONNS.clear()
_PLUGIN_CMD = re.compile(r"^[a-z][a-z0-9-]*$")
_PLUGINS = None	# list of plugin records after load_plugins()
_PLUGIN_CMDS = {}	# command name -> {"func", "help", "args", "min_args", "rec"}
_PLUGINS_REPORTED = [False]


def _plugin_conf():
	"""The "plugins" block of the project configuration (an empty dict when absent)."""
	c = CONFIG.get("plugins", {})
	return c if isinstance(c, dict) else {}


def plugin_dirs():
	"""Plugin folders: config "plugins": {"dirs": [...]} (relative to the project), default <folder of master.py>/plugins."""
	dirs = _plugin_conf().get("dirs") or [os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugins")]
	return [os.path.normpath(os.path.join(PROJECT, os.path.expanduser(d))) for d in dirs]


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


def _oneline(ex):
	"""Exception as a single line `Type: message`, cut to 300 characters."""
	return ("%s: %s" % (type(ex).__name__, ex)).replace("\n", " ")[:300]


def _as_lines(r):
	"""Normalise a plugin result (None, string or iterable) to a list of non-empty lines."""
	if r is None:
		return []
	if isinstance(r, str):
		return [l for l in r.splitlines() if l.strip()]
	return [str(x) for x in r if x is not None and str(x).strip()]


class PluginAPI:
	"""The object passed to a plugin's register(api). Registrations take effect only when register() returns without an error."""

	def __init__(self, rec):
		"""Build the api object of one plugin record (name, versions, project/state paths)."""
		self.name = rec["name"]
		self.version = PLUGIN_API_VERSION
		self.kit_version = kit_version()
		self.project_dir = PROJECT
		self.state_dir = STATE
		self.platform = PC.platform_name()
		self._rec = rec

	def command(self, name, func, help="", args="", min_args=0):
		"""New subcommand `master.py NAME ARGS...`: func(list_of_args) -> exit code (None = 0). Refused (warning, plugin still
		loads) when NAME is a built-in command, already taken by another plugin, or not lower-case letters/digits/'-'."""
		why = None
		if not isinstance(name, str) or not _PLUGIN_CMD.match(name):
			why = "not a valid command name (lower-case letters, digits, '-')"
		elif name in BUILTIN_COMMANDS:
			why = "a built-in master.py command has this name"
		elif name in _PLUGIN_CMDS:
			why = "already registered by plugin " + _PLUGIN_CMDS[name]["rec"]["name"]
		elif name in self._rec["pending_cmds"]:
			why = "registered twice by this plugin"
		elif not callable(func):
			why = "func is not callable"
		if why:
			self._rec["warnings"].append("command '%s' refused: %s" % (name, why))
			return False
		self._rec["pending_cmds"][name] = {"func": func, "help": str(help or ""), "args": str(args or ""), "min_args": int(min_args)}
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

	def on(self, event, func):
		"""func(payload) for a lifecycle event (PLUGIN_EVENTS); payload is a read-only mapping with "event" and "time"."""
		if event not in PLUGIN_EVENTS and not (isinstance(event, str) and _PLUGIN_EVENT_CUSTOM.match(event)):
			raise ValueError("unknown event %r (custom events: plugin.<plugin>.<event>; kit events: %s)" % (event, ", ".join(PLUGIN_EVENTS)))
		if not callable(func):
			raise TypeError("on(%s): func is not callable" % event)
		self._rec["events"].setdefault(event, []).append(func)
		return func

	def emit(self, event, payload=None, **fields):
		"""10.1.0: fire the custom event plugin.<this plugin>.<EVENT> (EVENT: lower-case letters, digits, '_') to every plugin that
		registered it with api.on(); payload = dict PAYLOAD + FIELDS (same rules as kit events: small fields, large data as *_path).
		Returns the number of callbacks called. Nested emits deeper than 5 are dropped."""
		if not isinstance(event, str) or not re.match(r"^[a-z][a-z0-9_]*$", event):
			raise ValueError("emit: event name must be lower-case letters, digits, '_'")
		if _EMIT_DEPTH[0] >= 5:
			return 0
		full = "plugin.%s.%s" % (self.name, event)
		data = dict(payload or {})
		data.update(fields)
		data = {k: v for k, v in data.items() if isinstance(k, str) and k not in ("event", "time")}
		n = sum(len(r["events"].get(full, [])) for r in _loaded_plugins())
		_EMIT_DEPTH[0] += 1
		try:
			plugin_event(full, **data)
		finally:
			_EMIT_DEPTH[0] -= 1
		return n

	def config(self, section=None):
		"""Copy of session-master-config.json "plugins": {SECTION: {...}} (default SECTION = this plugin's name); {} when missing."""
		v = _plugin_conf().get(section or self.name, {})
		return json.loads(json.dumps(v)) if isinstance(v, dict) else {}

	def state_path(self, name):
		"""Path of a file of this plugin under <state dir>/plugins/<plugin>/ (the folder is created)."""
		d = os.path.join(STATE, "plugins", self.name)
		os.makedirs(d, exist_ok=True)
		return os.path.join(d, os.path.basename(str(name)))

	def sqlite(self, name):
		"""10.1.0: sqlite3 connection to <state dir>/plugins/<plugin>/<basename of NAME> (this plugin's private DB), set up for several
		processes: journal_mode=WAL, busy_timeout 5000 ms, synchronous=NORMAL, autocommit (isolation_level=None; group writes with
		BEGIN IMMEDIATE ... COMMIT). One connection per plugin + name per process, closed at exit. Errors raise sqlite3.Error (caught
		like any callback error when not handled)."""
		import sqlite3
		path = self.state_path(name)
		key = (self.name, path)
		c = _SQLITE_CONNS.get(key)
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
		if not _SQLITE_CONNS:
			import atexit
			atexit.register(_sqlite_close_all)
		_SQLITE_CONNS[key] = c
		return c

	# ---- 10.1.0 actions: each runs the same code as the CLI command, its stdout goes to plugin.log (never to a hook's stdout);
	# any error or refusal (SystemExit, BLOCKED (master lock), exception) is logged and returns None / False. Plugins never start
	# Claude agents: api.post / api.ask ask the master instead.
	def _act(self, what, func, *a, **k):
		"""Run FUNC for an api method, capturing its output; failures are logged and return None."""
		import contextlib
		import io
		buf_out, buf_err = io.StringIO(), io.StringIO()
		try:
			with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
				r = func(*a, **k)
		except (Exception, SystemExit) as ex:
			msg_ = str(ex.code) if isinstance(ex, SystemExit) else _oneline(ex)
			self.log(what, "FAILED:", msg_, buf_err.getvalue().strip())
			return None
		self.log(what, buf_out.getvalue().strip(), buf_err.getvalue().strip())
		return r

	def post(self, text):
		"""Post TEXT to the master inbox as `plugin:<name>` (= `master.py post --from plugin:<name> TEXT`); post number or None."""
		if not isinstance(text, str) or not text.strip():
			self.log("post FAILED: empty text")
			return None
		return self._act("post", post, "plugin:" + self.name, text)

	def ask(self, title, text, options=None, default=None):
		"""Numbered question (`q-add`, ledger when configured; master-only like the CLI): OPTIONS (list) are appended as
		"(a) ... (b) ...", DEFAULT is a letter or text. Q number or None (also when this session is not the master: BLOCKED)."""
		if not title or not text:
			self.log("ask FAILED: title and text are required")
			return None
		q = str(text).strip()
		if options:
			q += " " + " ".join("(%s) %s" % (chr(97 + i), o) for i, o in enumerate(list(options)[:26]))
		return self._act("ask", q_add, q, title=str(title), default=str(default) if default else None)

	def task(self, title, text):
		"""Numbered task (`t-add --source plugin:<name>`; master-only like the CLI). T number or None."""
		if not title or not text:
			self.log("task FAILED: title and text are required")
			return None
		return self._act("task", t_add, str(text), str(title), "plugin:" + self.name)

	def spawn(self, argv, what, log_path=None):
		"""Start ARGV (list, no shell) DETACHED and register it like `proc-add` (owner: the live master's name, else plugin:<name>),
		so procs / proc-wait / status-all see it. Output -> LOG_PATH (default state_path("spawn.log")). pid or None. Never for agents."""
		if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(x, str) for x in argv):
			self.log("spawn FAILED: argv must be a non-empty list of strings")
			return None
		log = os.path.abspath(log_path) if log_path else self.state_path("spawn.log")

		def go():
			"""Start the detached process and register it as a process of the live master."""
			pid = spawn_detached(list(argv), log)
			owner = (live_lock() or {}).get("name") or "plugin:" + self.name
			proc_add(owner, pid, "%s (plugin %s)" % (what, self.name), log=log, detached=True)
			return pid
		return self._act("spawn", go)

	def after_demo(self, cmd):
		"""Queue CMD like `master.py after-demo CMD` (same refusal: empty or starting with "-"). Queue number or None."""
		if not isinstance(cmd, str) or not cmd.strip() or cmd.lstrip().startswith("-"):
			self.log("after_demo FAILED: refused command %r" % (cmd,))
			return None
		owner = (live_lock() or {}).get("name") or "plugin:" + self.name
		return self._act("after_demo", after_demo_add, cmd, None, owner)

	def lock(self, name, timeout=10.0):
		"""Context manager: cross-process exclusive lock file <state dir>/plugins/<plugin>/<NAME>.lock (kit lock helpers, all OSes).
		Yields True when held, False after TIMEOUT seconds without it (the block still runs; check the value)."""
		import contextlib
		api = self

		@contextlib.contextmanager
		def cm():
			"""Context manager for api.lock: an exclusive named lock with timeout."""
			f, got, n = None, False, 0
			try:
				f = open(api.state_path(os.path.basename(str(name)) + ".lock"), "a+")
				end = time.time() + max(0.0, float(timeout))
				while True:
					if lock_try(f):
						got = True
						break
					if time.time() >= end:
						api.log("lock", name, "timeout after", timeout)
						break
					time.sleep(PC.backoff(n, 0.005, 0.1))
					n += 1
			except Exception as ex:
				api.log("lock", name, "FAILED:", _oneline(ex))
			try:
				yield got
			finally:
				if f is not None:
					try:
						if got:
							lock_un(f)
						f.close()
					except Exception:
						pass
		return cm()

	def run(self, args, timeout=10, cwd=None, env=None):
		"""Run a SHORT command: ARGS is a list (never a shell; a string is refused). The process (group) is killed after TIMEOUT
		seconds. Returns a dict {rc, stdout, stderr, timed_out, ok, error, stdout_path, stderr_path}: stdout/stderr are cut to 4096
		characters, the full text beyond the cap is saved under the plugin's state folder and named in *_path (else None). Logged to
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
			                     cwd=cwd or PROJECT, env=e, **kw)
			try:
				out, err = p.communicate(timeout=to)
			except subprocess.TimeoutExpired:
				res["timed_out"] = True
				PC.kill_tree(p)
				try:
					out, err = p.communicate(timeout=5)
				except Exception:
					out, err = b"", b""
			res["rc"] = p.returncode
			stamp = time.strftime("%Y%m%d-%H%M%S") + "-%d" % p.pid
			for k, data in (("stdout", out), ("stderr", err)):
				txt = (data or b"").decode("utf-8", "replace")
				if len(txt) > PAYLOAD_STR_MAX:
					path = self.state_path("run-%s.%s.txt" % (stamp, k))
					with open(path, "w", encoding="utf-8") as f:
						f.write(txt)
					res[k + "_path"] = path
					txt = txt[:PAYLOAD_STR_MAX] + "\n...[truncated %d chars; full output: %s_path]" % (len(txt) - PAYLOAD_STR_MAX, k)
				res[k] = txt
			res["ok"] = res["rc"] == 0 and not res["timed_out"]
			if res["timed_out"]:
				res["error"] = "timeout after %gs (process group killed)" % to
		except Exception as ex:
			res["error"] = _oneline(ex)
		self._run_log(args, cwd, res, t0)
		return res

	def _run_log(self, args, cwd, res, t0):
		"""Log an api.run call (and append it to the optional command log)."""
		cmd = " ".join(args) if isinstance(args, (list, tuple)) and all(isinstance(x, str) for x in args) else repr(args)
		self.log("run", cmd[:300], "rc=%s ok=%s timed_out=%s %s" % (res["rc"], res["ok"], res["timed_out"], res["error"] or ""))
		pat = CONFIG.get("plugin_command_log")
		if not pat or not isinstance(pat, str):
			return
		try:
			path = os.path.expanduser(pat.replace("YYYY-MM-DD", time.strftime("%Y-%m-%d")))
			if not os.path.isabs(path):
				path = os.path.join(PROJECT, path)
			os.makedirs(os.path.dirname(path), exist_ok=True)
			rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": "plugin:" + self.name, "cwd": os.path.abspath(cwd or PROJECT),
			       "command": cmd[:2000], "rc": res["rc"], "ok": res["ok"], "timed_out": res["timed_out"],
			       "seconds": round(time.time() - t0, 3), "error": res["error"]}
			sf = PC.state_files()
			with sf.locked(path, sf.HOOK_WAIT):	# parallel writers lose no line (Windows appends are not atomic)
				sf.append_jsonl(path, [rec], ensure_ascii=False)
		except Exception:
			pass

	def notify(self, text, title=None):
		"""Record the message in plugin.log; always False (no desktop notification is sent)."""
		self.log("notify:", str(title or ""), str(text)[:500])
		return False

	def log(self, *parts):
		"""Append one timestamped line to <state dir>/plugins/<plugin>/plugin.log."""
		try:
			with open(self.state_path("plugin.log"), "a", encoding="utf-8") as f:
				f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(p) for p in parts).replace("\n", " ") + "\n")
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
			raise TypeError("no register(api) function")
		reg(PluginAPI(rec))
	except (Exception, SystemExit) as ex:
		sys.modules.pop(modname, None)
		rec["state"], rec["error"] = "failed", _oneline(ex)
		for k in ("claim", "status", "pitfalls", "hooks", "prompt", "post", "session", "stop"):
			rec[k] = []
		rec["events"], rec["pending_cmds"] = {}, {}
		return
	finally:
		sys.dont_write_bytecode = old_bc
	for name, c in rec["pending_cmds"].items():
		if name in _PLUGIN_CMDS:	# taken by a plugin loaded earlier: the first one (by name) keeps it
			rec["warnings"].append("command '%s' refused: already registered by plugin %s" % (name, _PLUGIN_CMDS[name]["rec"]["name"]))
			continue
		_PLUGIN_CMDS[name] = dict(c, rec=rec)
		rec["commands"].append(name)
	rec["pending_cmds"] = {}
	rec["state"] = "loaded"


def load_plugins(force=False):
	"""Load every plugin once per process, in name order. Config "plugins": {"dirs": [...], "files": [...], "enabled": [...],
	"disabled": [...], "<plugin>": {...}}; env MASTER_NO_PLUGINS=1 loads none."""
	global _PLUGINS
	if _PLUGINS is not None and not force:
		return _PLUGINS
	_PLUGINS = []
	_PLUGIN_CMDS.clear()
	if os.environ.get("MASTER_NO_PLUGINS") == "1":
		return _PLUGINS
	c = _plugin_conf()
	enabled = c.get("enabled")
	disabled = set(c.get("disabled") or [])
	paths = []
	for d in plugin_dirs():
		paths += sorted(glob.glob(os.path.join(d, "*.py")))
	paths += [os.path.normpath(os.path.join(PROJECT, os.path.expanduser(f))) for f in (c.get("files") or [])]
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


def _loaded_plugins():
	"""Plugin records in state `loaded` (empty list on any error)."""
	try:
		return [r for r in load_plugins() if r["state"] == "loaded"]
	except Exception:
		return []


def _plugin_error_log(rec, what, ex):
	"""Append one line (time, plugin, hook, exception type, message) to STATE/plugin-errors.jsonl, trimmed to the last 200 lines
	once it exceeds 400 lines; never raises."""
	try:
		path = os.path.join(STATE, "plugin-errors.jsonl")
		os.makedirs(STATE, exist_ok=True)
		line = json.dumps({"ts": time.time(), "plugin": rec["name"], "hook": what, "type": type(ex).__name__,
		                   "message": _oneline(ex)[:300]})
		sf = PC.state_files()
		with sf.locked(path, sf.HOOK_WAIT):	# parallel writers lose no line (Windows appends are not atomic)
			with open(path, "a", encoding="utf-8") as f:
				f.write(line + "\n")
			with open(path, encoding="utf-8") as f:
				lines = f.read().splitlines()
			if len(lines) > 400:
				P.write_atomic(path, "\n".join(lines[-200:]) + "\n", fsync=False)
	except Exception:
		pass


def plugin_error_count():
	"""Number of lines in STATE/plugin-errors.jsonl (0 when missing or unreadable)."""
	try:
		with open(os.path.join(STATE, "plugin-errors.jsonl"), encoding="utf-8") as f:
			return sum(1 for l in f if l.strip())
	except Exception:
		return 0


def _plugin_call(rec, what, func, *a):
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
	out = []
	for rec in _loaded_plugins():
		for f in rec[kind]:
			for l in _as_lines(_plugin_call(rec, "on_" + kind if kind != "pitfalls" else "brief_pitfalls", f, *a)):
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
				p = os.path.join(REPO, p)
			out[k] = os.path.normpath(p)
			sk = k[:-5] + "_size"
			if sk not in payload:
				try:
					out[sk] = os.path.getsize(out[k])
				except OSError:
					out[sk] = None
	return out


def plugin_event(event, **payload):
	"""Call every plugin's callbacks for EVENT with a read-only payload; never raises."""
	try:
		import types
		recs = [r for r in _loaded_plugins() if r["events"].get(event)]
		if not recs:
			return
		data = types.MappingProxyType(dict(_payload_fields(payload), event=event, time=time.strftime("%Y-%m-%d %H:%M:%S")))
		for rec in recs:
			for f in rec["events"][event]:
				_plugin_call(rec, "event " + event, f, data)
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
	recs = [r for r in _loaded_plugins() if r["hooks"]]
	if not recs:
		return deny, allow
	tool = data.get("tool_name", "")
	inp = types.MappingProxyType(dict(data.get("tool_input", {}) or {}))
	ro = types.MappingProxyType(dict(data))
	for rec in recs:
		for f in rec["hooks"]:
			d = _plugin_decision(_plugin_call(rec, "hook_check", f, tool, inp, ro))
			if d:
				(deny if d[0] == "deny" else allow).append("%s: %s" % (rec["name"], d[1] or d[0]))
	return deny, allow


def _prompt_text(r):
	"""on_prompt return value -> text ("" for nothing): a string as is (trailing newlines removed), a list joined with newlines."""
	if r is None:
		return ""
	if isinstance(r, str):
		return r.rstrip("\r\n") if r.strip() else ""
	if isinstance(r, (list, tuple)):
		return "\n".join(_as_lines(r))
	return ""


def _read_hook_json():
	"""The hook's JSON object from stdin, or None (bad JSON, not an object)."""
	try:
		data = json.load(sys.stdin)
	except Exception:
		return None
	return data if isinstance(data, dict) else None


def plugin_hook_event(event, data):
	"""10.1.0: fire plugin event EVENT with the hook JSON fields as payload ("event"/"time" are set by plugin_event)."""
	plugin_event(event, **{k: v for k, v in data.items() if isinstance(k, str) and k not in ("event", "time")})


def _command_rows():
	"""Rows of all running processes (/proc on Linux, `ps` on macOS), or [] on Windows or where the table is unavailable."""
	if not PC.cwd_known():	# no process command-line scan on Windows
		return []
	try:
		return proc_rows()
	except Exception:
		return []


def agent_live_signs(e, window):
	"""Reasons an agent registered as E is still working although its status file is quiet: a registered live process of its owner or
	naming the agent, a process whose command line names its job folder (`tools/<job>/`, `agents/<job>`) or the status file
	(not the process of another project with a job of the same name), or a file
	under tools/<job>/ (or named in its status file) changed within WINDOW seconds. Empty list = no sign of life."""
	name = e.get("agent") or ""
	stem = os.path.splitext(os.path.basename(e.get("status") or ""))[0]
	jobs = [j for j in {name, stem} if j]
	signs = []
	for p in read_procs():
		if p.get("kind") == "agent" or p.get("ended") or not proc_alive(p):
			continue
		blob = "%s %s %s" % (p.get("what") or "", p.get("log") or "", p.get("status") or "")
		if any(j in blob for j in jobs) or (e.get("status") and e["status"] == p.get("status")):
			signs.append("registered process pid %s" % p.get("pid"))
	needles = ["tools/%s/" % j for j in jobs] + ["agents/%s" % j for j in jobs] + ([e["status"]] if e.get("status") else [])
	if needles:
		folders = None
		for row in _command_rows():
			line = row["cmd"]
			if any(n in line for n in needles) and not any(w in line for w in ("master.py", "ps -axo")):
				folders = folders or own_folders([os.path.expanduser(e[k]) for k in ("work_dir", "workdir", "cache") if isinstance(e.get(k), str) and e[k]])
				if PC.row_in_folders(row, folders) is False:
					continue
				signs.append("running command: %s" % line.strip()[:80])
				break
	now = time.time()
	for key in ("transcript", "output", "log", "cache", "workdir", "work_dir"):
		path = e.get(key)
		try:
			if isinstance(path, str) and path:
				path = os.path.expanduser(path)
				t = os.path.getmtime(path if os.path.isabs(path) else os.path.join(PROJECT, path))
				if now - t < window:
					signs.append("%s changed %d min ago" % (key, (now - t) // 60))
		except (OSError, ValueError):
			pass
	try:
		for t, path in recent_files(e, 1):
			if now - t < window:
				signs.append("file changed %d min ago: %s" % ((now - t) // 60, path))
	except Exception:
		pass
	return signs


def agents_stalled(minutes=None):
	"""Watchdog: [(agent, why, key)] for RUNNING agents with no status file for MINUTES (default TOOLING["watchdog_minutes"], else task_loop stall_seconds, 1200 s) since
	registration, or whose status file has no new line for MINUTES. A quiet status file is NOT reported while the agent shows live signs
	(agent_live_signs: running processes, recently changed work files) until TOOLING["watchdog_live_minutes"] (default 60) have passed.
	key changes when the status file changes."""
	if minutes is None:
		minutes = TOOLING.get("watchdog_minutes") or (CONFIG.get("task_loop") or {}).get("stall_seconds", 1200) / 60.0
	minutes = float(minutes)
	live_limit = max(float(TOOLING.get("watchdog_live_minutes", 60)), minutes)
	now = time.time()
	out = []
	for e in read_procs():
		if e.get("kind") != "agent" or e.get("archived") or agent_state(e) != "RUNNING":
			continue
		try:
			since = time.mktime(time.strptime(e.get("added", ""), "%Y-%m-%d %H:%M:%S"))
		except Exception:
			continue
		sp = status_abspath(e.get("status"))
		if sp and os.path.exists(sp):
			mt = os.path.getmtime(sp)
			if now - mt >= minutes * 60:
				live = agent_live_signs(e, minutes * 60)
				if live and now - mt < live_limit * 60:
					continue
				why = "status file has no new line for %d min" % ((now - mt) // 60)
				out.append((e["agent"], why, "%s@%d" % (e["agent"], mt)))
		elif now - since >= minutes * 60:
			out.append((e["agent"], "no status file %d min after start" % ((now - since) // 60), "%s@none" % e["agent"]))
	return out


def watchdog_lines(minutes=None, mark=True):
	"""T80: one line per stalled agent, each only ONCE per state (STATE/watchdog.json); for the master's prompt hook / task-loop push."""
	path = os.path.join(STATE, "watchdog.json")
	try:
		forward_done_reports()	# finished agents: report to the current master once
	except Exception:
		pass
	stalled = agents_stalled(minutes)
	lines = []

	def update(seen):
		"""Collect the stalled agents not announced yet (and record them when MARK)."""
		fresh = {}
		for agent, why, key in stalled:
			if key not in seen:
				fresh[key] = time.time()
				lines.append("WATCHDOG: agent %s: %s -> check it (master.py status-all)" % (agent, why))
		if fresh and mark:
			seen.update(fresh)
			return dict(sorted(seen.items(), key=lambda kv: kv[1])[-200:])
		return None
	sf = PC.state_files()
	try:
		if mark:
			locked_json_update(path, update, wait=sf.HOOK_WAIT)
		else:
			update(sf.read_json(path, {}, dict))
	except sf.LockTimeout:
		pass	# nothing was recorded: the next call announces it
	except Exception:
		if not lines:	# state dir unwritable: still report
			update(sf.read_json(path, {}, dict))
	return lines


def question_reminders(data):
	"""Return pending reply commands only to a verified master, never to a sub-agent."""
	try:
		if not data.get("agent_id") and (read_lock() or {}).get("name") and not master_blocks(session_pid()):
			return _submod("ledger").pending_questions()
	except Exception:
		pass
	return []


def _context_hook(kind, hook_event, first_arg, data, protocol=None, extra=None):
	"""Run every loaded plugin's KIND callbacks (func(FIRST_ARG, data)); emit EXTRA texts plus the joined plugin texts in PROTOCOL's
	native format (default: providers.default_protocol())."""
	import types
	protocol = protocol or P.default_protocol()
	recs = [r for r in _loaded_plugins() if r[kind]]
	texts = [t for t in (extra or []) if t]
	if kind in ("prompt", "session"):
		texts.extend(question_reminders(data))
	if kind == "prompt":	# T80: stalled-agent watchdog, only for the verified master session
		try:
			if not master_blocks(session_pid()):
				texts.extend(watchdog_lines())
		except Exception:
			pass
	if not recs:
		P.emit_context_injection(protocol, hook_event, "\n".join(texts) if texts else None)
		return
	ro = types.MappingProxyType(dict(data))
	for rec in recs:
		for f in rec[kind]:
			t = _prompt_text(_plugin_call(rec, "on_" + {"prompt": "prompt", "session": "session_start"}[kind], f, first_arg, ro))
			if t:
				texts.append(t)
	P.emit_context_injection(protocol, hook_event, "\n".join(texts) if texts else None)


def hook_beat_path(sid):
	"""Path of the heartbeat file (its mtime counts) the prompt and post hooks of host session SID leave in the state folder."""
	return os.path.join(STATE, "hook-beats", re.sub(r"[^\w-]", "_", str(sid or "default"))[:80])


def _hook_beat(sid):
	"""Refresh the heartbeat of host session SID, at most once per minute (else only one stat call); never raises."""
	path = hook_beat_path(sid)
	try:
		if not 0 <= time.time() - os.stat(path).st_mtime < 60:
			os.utime(path)
	except OSError:
		try:
			os.makedirs(os.path.dirname(path), exist_ok=True)
			open(path, "a").close()
		except OSError:
			pass


def prompt_hook():
	"""10.1.0 / 10.4.0: UserPromptSubmit / PreInvocation hook. Runs plugin on_prompt callbacks and emits native context."""
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	_hook_beat(data.get("session_id"))
	if P.repeat_invocation(proto, raw):	# a repeated per-turn call within one turn
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", None)
		return 0
	extra = [resume_master(data)]	# before anything that elects a new master
	reasons = guard_reasons(data)
	if reasons:
		extra.append(_submod("precompact_guard").critical_text(reasons, "prompt"))
	_context_hook("prompt", data.get("hook_event_name") or "UserPromptSubmit", data.get("prompt") if isinstance(data.get("prompt"), str) else "", data, protocol=proto, extra=extra)
	return 0


def session_hook():
	"""10.1.0 / 10.4.0: SessionStart hook. Fires session_start plugin event + on_session_start callbacks.

	A restarted master session gets its role back first (resume_master). With source `compact` the master state is added back
	(compaction_reinject_text) for the master session.
	"""
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	source = data.get("source") if isinstance(data.get("source"), str) else ""
	extra = [resume_master(data)]	# before anything that elects a new master
	if PROJECTS and not data.get("agent_id") and not os.environ.get("SESSION_MASTER_PROJECT_ID"):
		extra.append(PROJECTS.handovers(HANDOVER))
	plugin_hook_event("session_start", data)
	if source == "compact" and not data.get("agent_id"):
		try:
			extra.append(compaction_reinject_text(data))
		except Exception:
			pass
	_context_hook("session", "SessionStart", source, data, protocol=proto, extra=extra)
	return 0


def _running_agents():
	"""Return [{agent, status, what}] of the registered sub-agents that are RUNNING now."""
	out = []
	for e in read_procs():
		if e.get("kind") == "agent" and not e.get("archived") and agent_state(e) == "RUNNING":
			out.append({"agent": e.get("agent"), "status": e.get("status"), "what": str(e.get("what") or "")[:80]})
	return out


def compaction_snapshot(data):
	"""Return (is_master, snapshot) for the session of hook payload DATA: master lock facts, running agents, handover, context."""
	lock = read_lock() or {}
	is_master = bool(lock.get("name")) and not lock_unreadable(lock) and not master_blocks(session_pid())
	tp = os.path.expanduser(str(data.get("transcript_path") or ""))
	ctx = P.last_context_tokens(tp, main_only=True) if tp and os.path.isfile(tp) else 0
	snap = {"session_id": str(data.get("session_id") or ""), "trigger": data.get("trigger") or "", "master": lock.get("name"),
	        "pid": lock.get("pid"), "fence": lock.get("fence_token"), "agents": _running_agents(), "handover": HANDOVER,
	        "context": ctx, "provider": lock.get("provider") or ""}
	if is_master:
		snap["master_questions"] = question_reminders(data)
	return is_master, snap


def compaction_reinject_text(data):
	"""Return the state text for a session that just compacted (SessionStart source `compact`), or None for a non-master session.

	Re-checks the lock live: the role is reported KEPT only when this session still owns the master lock; the agent list is the
	live registry, and agents that finished since the PreCompact snapshot are named.
	"""
	T = _submod("context_tuning")
	snap = T.read_snapshot(STATE)
	sid = str(data.get("session_id") or "")
	own_snap = bool(snap) and snap.get("pending") and str(snap.get("session_id") or "") == sid
	lock = read_lock() or {}
	blocks = master_blocks(session_pid())
	if lock.get("name") and not lock_unreadable(lock) and not blocks:
		line = ("Master role: KEPT. This session is still MASTER `%s` (lock verified: pid %s, fence #%s)."
		        % (lock["name"], lock.get("pid"), lock.get("fence_token")))
	elif own_snap:
		line = ("Master role: NOT CONFIRMED (lock now: %s). Do not write master-only files; run `python3 -I %s/master.py who` and "
		        "`claim` again only if no other master is alive." % (blocks or "no live master", KIT_REL))
	else:
		return None
	text = T.reinject_text(snap if own_snap else {"handover": HANDOVER}, line, _running_agents(), KIT_REL)
	if own_snap:
		T.mark_reinjected(STATE, P.write_atomic)
	T.log_compaction(STATE, {"event": "reinject", "session_id": sid, "via": "session_start"})
	return text


def guard_reasons(data):
	"""10.10.0: why the master's handover/memory is stale while the context is over the soft limit (list, [] = fine, fails open)."""
	try:
		G = _submod("precompact_guard")
		tp = os.path.expanduser(str(data.get("transcript_path") or ""))
		if not tp or not os.path.isfile(tp):
			return []
		lim = P.context_limits(P.provider_of_transcript(tp), CONFIG, P.saved_settings(STATE, CONFIG), model=P.last_model(tp) or None, state=STATE)
		return G.stale_reasons(PROJECT, STATE, CONFIG, HANDOVER, data, lim["master_soft"],
		                       lambda path: P.last_context_tokens(path, main_only=True), since_of=P.context_over_since)
	except Exception:
		return []


def _compaction_event(name, proto, data):
	"""PreCompact / PreCompress / PostCompact of the main session: snapshot + summary instructions, or record the finished compaction.

	PreCompact writes the snapshot only for the master session and prints the summary instructions (Claude Code uses a
	PreCompact hook's stdout as instructions for the summary; Codex ignores plain stdout; Gemini CLI's PreCompress is advisory).
	"""
	T = _submod("context_tuning")
	sid = str(data.get("session_id") or "")
	if name in ("PreCompact", "PreCompress"):
		is_master, snap = compaction_snapshot(data)
		T.log_compaction(STATE, {"event": "pre", "session_id": sid, "trigger": snap["trigger"], "context": snap["context"],
		                         "master": is_master})
		if is_master:
			T.write_snapshot(STATE, snap, P.write_atomic)
			if name == "PreCompact" and P.protocol_has(proto, "precompact"):
				print(T.summary_instructions(snap))
		return
	T.log_compaction(STATE, {"event": "post", "session_id": sid, "trigger": data.get("trigger") or ""})
	snap = T.read_snapshot(STATE)
	if snap.get("pending") and str(snap.get("session_id") or "") == sid:
		snap["post_ts"] = time.time()
		P.write_atomic(os.path.join(STATE, T.SNAPSHOT_FILE), json.dumps(snap, indent=1))


def _record_native_stop(data):
	"""Record a stop attempt for a known native agent without closing its registration."""
	agent_id = P.hook_agent_id(data)
	pid = session_pid() if agent_id else None
	if not pid:
		return
	with open(GUARD, "a+") as guard:
		lock_ex(guard, PC.state_files().HOOK_WAIT)
		rows = read_procs()
		entry = next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("by") == "agent-hook"
		              and e.get("agent_id") == agent_id and e.get("pid") == pid), None)
		if entry and not (entry.get("done") or entry.get("archived") or entry.get("ended")):
			entry["native_stop"] = {"time": time.time(), "transcript": data.get("agent_transcript_path")}
			write_procs(rows)


def event_hook():
	"""Observe lifecycle events in HOOK_EVENT_NAMES.

	PreCompact / PreCompress / PostCompact of the main session (no agent_id) also run the compaction safety (_compaction_event).
	SubagentStop records a possible end, since another hook may keep the native agent running.
	"""
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	name = str(data.get("hook_event_name", ""))
	ev = HOOK_EVENT_NAMES.get(name)
	if ev:
		plugin_hook_event(ev, data)
	if name == "SubagentStop":
		try:
			_record_native_stop(data)
		except Exception:
			pass
	if name == "PreCompact" and P.protocol_has(proto, "precompact") and not data.get("agent_id"):
		reasons = guard_reasons(data)	# 10.10.0: no compaction before the handover is rewritten
		if reasons:
			print(json.dumps({"decision": "block", "reason": _submod("precompact_guard").critical_text(reasons)}))
			return 0
	if name in ("PreCompact", "PreCompress", "PostCompact") and not data.get("agent_id"):
		try:
			_compaction_event(name, proto, data)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)
	return 0


def _tool_output_bytes(data, raw):
	"""Estimate byte size of a PostToolUse tool response across Claude and Antigravity payloads."""
	for src in (data, raw):
		if not isinstance(src, dict):
			continue
		for k in ("tool_response", "toolResponse", "tool_result", "toolResult", "response", "output", "result"):
			v = src.get(k)
			if v is None:
				continue
			if isinstance(v, str):
				return len(v.encode("utf-8", "replace"))
			try:
				return len(json.dumps(v).encode("utf-8", "replace"))
			except Exception:
				return len(str(v))
	return 0


def _agent_draft_nudge(data, raw):
	"""Warn a sub-agent once after roughly 20k tokens of read output without a recorded edit."""
	agent = P.hook_agent_id(data) or P.transcript_agent_id(str(data.get("transcript_path") or ""))
	exempt = CONFIG.get("brief_hook_exempt_types", P.DEFAULT_EXEMPT_AGENT_TYPES)
	if not agent or str(data.get("agent_type")) in (exempt if isinstance(exempt, (list, tuple)) else P.DEFAULT_EXEMPT_AGENT_TYPES):
		return None
	tool = data.get("tool_name")
	wrote = tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch")
	if wrote:
		paths = _edit_paths(data)
		status_dir = PC.path_key(os.path.realpath(os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))))
		if paths and all(PC.path_key(path).startswith(status_dir.rstrip("/") + "/") for path in paths):
			return None	# required status check-ins do not count as a draft
	if not wrote and tool not in ("Read", "Grep", "Glob", "Bash", "WebFetch", "WebSearch"):
		return None
	response = data.get("tool_response")
	if isinstance(response, dict) and (response.get("is_error") or response.get("success") is False):
		return None
	size = 0 if wrote else _tool_output_bytes(data, raw)
	if not wrote and not size:
		return None
	key = str(data.get("session_id") or "") + "/" + agent
	threshold = 80000	# approximate four UTF-8 bytes per token
	sf = PC.state_files()

	def record(state):
		"""Accumulate read bytes while the agent has neither edited nor been warned."""
		before = P.safe_int(state.get(key), 0)
		if before < 0 or before >= threshold:
			return None
		state[key] = -1 if wrote else before + size
		return state

	try:
		state = sf.update_json(os.path.join(STATE, "agent-draft.json"), record, wait=sf.HOOK_WAIT, fsync=False)
	except OSError:
		return None
	if state and state[key] >= threshold:
		return ("SAVE AN EARLY DRAFT: You have read about %s tokens of tool output without an edit. "
		        "Save a draft of your deliverable or findings before reading further." % format(state[key] // 4, ","))
	return None


def _maybe_auto_reindex(tool, tool_input):
	"""Opt-in debounced background re-index of doc-search.py / code-search.py after Edit/Write."""
	ar = CONFIG.get("auto_reindex")
	if not ar or (isinstance(ar, dict) and ar.get("enabled") is False):
		return
	if tool not in ("Edit", "Write"):
		return
	fp = (tool_input or {}).get("file_path") or (tool_input or {}).get("Path") or ""
	if not fp:
		return
	cooldown = int(ar.get("cooldown_seconds", 30)) if isinstance(ar, dict) else 30
	is_doc = fp.lower().endswith((".md", ".txt", ".rst", ".adoc"))
	script = os.path.join(KIT_DIR, "doc-search.py" if is_doc else "code-search.py")
	if not os.path.isfile(script):
		return
	stamp_path = os.path.join(STATE, "auto-reindex.json")
	key = "doc" if is_doc else "code"
	scope = []
	if PROJECTS:
		target = PROJECTS.of(fp)
		if not target:
			return
		key += ":" + target
		scope = ["--project", target]
	now = time.time()
	due = []

	def stamp(st):
		"""Record the index time unless the cooldown has not passed."""
		if now - float(st.get(key) or 0) < cooldown:
			return None
		st[key] = now
		due.append(True)
		return st
	try:
		locked_json_update(stamp_path, stamp, wait=PC.state_files().HOOK_WAIT)
	except Exception:
		return
	if not due:
		return
	try:
		subprocess.Popen([sys.executable, "-I", script, "index", *scope], cwd=PROJECT, **detach_kwargs(),
		                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	except Exception:
		pass


def post_hook():
	"""Run PostToolUse callbacks, agent draft and large-output nudges, and optional auto-reindex."""
	import types
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	_hook_beat(data.get("session_id"))
	tool = data.get("tool_name", "")
	ti = data.get("tool_input", {})
	recs = [r for r in _loaded_plugins() if r["post"]]
	if recs:
		inp = types.MappingProxyType(dict(ti) if isinstance(ti, dict) else {})
		ro = types.MappingProxyType(dict(data))
		for rec in recs:
			for f in rec["post"]:
				_plugin_call(rec, "on_post_tool", f, tool, inp, ro)

	if PROJECTS:
		for path in _edit_paths(data):
			_maybe_auto_reindex("Edit", {"file_path": path})
	else:
		_maybe_auto_reindex(tool, ti)

	# Large-output token nudge (enabled by default; disable via "large_output_guard": {"enabled": false})
	lg = CONFIG.get("large_output_guard")
	lg_enabled = (lg.get("enabled", True) is not False) if isinstance(lg, dict) else (lg is not False)
	lg_bytes = int(lg.get("threshold_bytes", 16384)) if isinstance(lg, dict) else 16384
	nudges = [_agent_draft_nudge(data, raw)]
	if lg_enabled and tool in ("Bash", "Read") and lg_bytes > 0:
		out_sz = _tool_output_bytes(data, raw)
		if out_sz >= lg_bytes:
			kb = out_sz / 1024.0
			if tool == "Bash":
				nudges.append(f"LARGE OUTPUT ({kb:.0f} KB from Bash): consider a `--compact` wrapper script or piping through head/grep to save context tokens.")
			else:
				nudges.append(f"LARGE OUTPUT ({kb:.0f} KB from Read): consider `code-search.py` / `doc-search.py` or narrower line ranges to save context tokens.")
	nudge = "\n".join(filter(None, nudges))
	if nudge:
		if P.protocol_has(proto, "queued_nudges"):
			P.queue_nudge(proto, STATE, data.get("session_id") or "default", nudge)
			P.emit_post_tool_noop(proto)
		else:
			P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", nudge)
	else:
		P.emit_post_tool_noop(proto)
	return 0


def plugin_command(cmd, args):
	"""Run a plugin command; False when CMD is not one."""
	if cmd in BUILTIN_COMMANDS:
		return False
	load_plugins()
	c = _PLUGIN_CMDS.get(cmd)
	if not c:
		return False
	if len(args) < c["min_args"]:
		sys.stderr.write("usage: master.py %s %s\n  missing arguments (plugin %s)\n" % (cmd, c["args"], c["rec"]["name"]))
		sys.exit(2)
	try:
		rc = c["func"](list(args))
	except SystemExit:
		raise
	except Exception as ex:
		print("plugin %s: command %s failed: %s" % (c["rec"]["name"], cmd, _oneline(ex)), file=sys.stderr)
		sys.exit(1)
	if isinstance(rc, int) and not isinstance(rc, bool) and rc:
		sys.exit(rc)
	return True


KNOWN_PLUGIN_COMMANDS = {"improvements": "master_notes", "q-request": "master_notes", "q-requests": "master_notes",
                         "q-promote": "master_notes", "q-dismiss": "master_notes"}	# example-plugin commands the kit knows by name


def known_plugin_command_notice(cmd):
	"""Return "<cmd>: provided by plugin <name>, not installed" when CMD belongs to a known example plugin that did not load, else None."""
	name = KNOWN_PLUGIN_COMMANDS.get(cmd)
	if not name or cmd in BUILTIN_COMMANDS or cmd in _PLUGIN_CMDS:
		return None
	return "%s: provided by plugin %s, not installed (copy examples/plugins/%s.py to the plugins folder)" % (cmd, name, name)


def plugins_cmd(check=False):
	"""`plugins [--check]`: one line per plugin (state, version, what it registered). --check: exit 1 when a plugin failed, was
	skipped or had a registration refused (loads and registers the plugins, runs none of their commands or callbacks)."""
	recs = load_plugins()
	dirs = plugin_dirs()
	rp = os.path.realpath(PROJECT)
	print("plugin API %s; folders: %s" % (PLUGIN_API_VERSION, ", ".join(
		"%s%s" % (PC.posix_path(os.path.relpath(os.path.realpath(d), rp)) if _under(os.path.realpath(d), rp) else d,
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
	n_err = plugin_error_count()
	if n_err:
		print("plugin callback failures logged: %d (STATE/plugin-errors.jsonl)" % n_err)
	if check:
		print("plugins --check: %s" % ("OK" if not bad else "%d problem(s)" % bad))
		return 1 if bad else 0
	return 0



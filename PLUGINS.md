# Plugins: developing and adopting

A plugin is a Python file that adds a project's own features beside an unmodified `master.py`: commands, lines printed by `claim` and `status`, handlers for lifecycle events, extra pitfall lines in briefs, and allow/deny decisions in the PreToolUse hook. The project keeps `master.py` identical to the kit copy, so a kit upgrade is a plain copy.

Contents: 1 Purpose and trust model, 2 Quick start, 3 Folder layout, 4 Developing a plugin, 5 Worked examples, 6 Testing a plugin, 7 Adopting plugins in an existing project, 8 Upgrading the kit, 9 Troubleshooting, 10 Best practices.

All commands below run from the project root as `python3 -I session-master-kit/master.py ...` (written `master.py ...` in the text).

## 1. Purpose and trust model

- **Purpose.** Project-specific behaviour (a deploy gate, a keep-awake process, an activity log, an extra claim warning, a project pitfall in every brief) lives in `session-master-kit/plugins/*.py`. `master.py` stays untouched.
- **Trust.** A plugin is local project code. It runs inside the `master.py` Python process with the same permissions as `master.py` itself. The kit never downloads, fetches or updates plugins; only files in the configured folders or `files` list are loaded. Review a plugin like any other script of the repository.
- **Isolation.** A plugin that fails to load is reported in one line and skipped. An exception inside a callback is reported in one line and never changes the result of the command that triggered it. `master.py` keeps working with a broken plugin.

## 2. Quick start

1. Create the plugins folder and copy an example into it:
   ```
   mkdir -p session-master-kit/plugins
   cp <kit>/examples/plugins/deploy_gate.py session-master-kit/plugins/
   ```
2. Enable and configure it in `session-master-kit/session-master.json` (all keys optional; without `"enabled"` every plugin in the folder loads):
   ```json
   "plugins": {"enabled": ["deploy_gate"], "deploy_gate": {"folders": ["dist"]}}
   ```
   Disable a plugin without deleting it: `"disabled": ["deploy_gate"]`.
3. List what loaded:
   ```
   python3 -I session-master-kit/master.py plugins
   ```
   Expected: `LOADED   deploy_gate 1.0.0 | commands: deploy-gate; claim: 1; status: 1; brief: 1; hook: 1 | Deploy gate: ...`
4. Check that every plugin loads (exit 0 = all fine, exit 1 = each problem listed):
   ```
   python3 -I session-master-kit/master.py plugins --check
   ```
5. Run the plugin's command:
   ```
   python3 -I session-master-kit/master.py deploy-gate status
   ```
   Plugin commands are also listed at the end of `master.py --help`.

Hook checks (`hook_check`) work through the existing `master.py hook` PreToolUse entry of `settings.hooks.example.json`; no new hook entry is needed. That entry's matcher is `Edit|Write|MultiEdit|Bash`, so a `hook_check` only sees those tools unless the matcher is extended.

## 3. Folder layout

```
<project>/
  session-master-kit/
    master.py, VERSION, ...         # kit files: replaced as a whole by a kit upgrade
    plugins/                        # default plugins folder; not part of the kit, never overwritten by an upgrade
      deploy_gate.py
      my_feature.py
      _helpers.py                   # names starting with "_" are not loaded as plugins
    session-master.json             # "plugins": {...}
~/.cache/claude-master/<project folder name>/     # state dir (env CLAUDE_MASTER_DIR overrides)
  plugins/<plugin>/                 # per-plugin state: api.state_path(NAME) files and plugin.log (api.log)
<kit>/examples/plugins/             # example plugins, not loaded until copied
  deploy_gate.py, keep_awake.py, activity_log.py
```

Config keys in `session-master-kit/session-master.json`, object `"plugins"`:

| Key | Meaning |
|---|---|
| `"dirs"` | list of plugin folders, relative to the project; replaces the default `session-master-kit/plugins` |
| `"files"` | list of single plugin files (relative to the project), loaded in addition to the folders |
| `"enabled"` | optional list; when present only these plugins load, the others show as `DISABLED` |
| `"disabled"` | list of plugins that are never imported (shown as `DISABLED`) |
| `"<plugin name>"` | that plugin's own config section, read with `api.config()` |

`dirs`, `files`, `enabled`, `disabled` are reserved and cannot be plugin names. The plugin name is the file name without `.py`; it must match `[A-Za-z][A-Za-z0-9_]*`.

## 4. Developing a plugin

### 4.1 Minimal skeleton

```python
"""Release notes: master.py release-note TEXT."""
version = "1.0.0"
requires = ">=9.10"

def register(api):
	def note(args):
		with open(api.state_path("notes.txt"), "a") as f:
			f.write(" ".join(args) + "\n")
		print("noted")
	api.command("release-note", note, help="append a release note", args="TEXT", min_args=1)
	api.on("t_done", lambda p: api.log("task done", p["id"], p["title"]))
```

Module-level metadata (all optional):

| Name | Meaning |
|---|---|
| docstring | its first line (up to 120 characters) is shown by `plugins` |
| `version` | plugin version string (falls back to `__version__`, then `?`); shown by `plugins` |
| `requires` | plugin API requirement, e.g. `">=9.10"` or `">=9.10, <10"` (section 4.9) |
| `register(api)` | required; called once per process after the module is imported |

`register` only registers. If it raises (or calls `sys.exit`), the plugin is `FAILED` and nothing it registered stays registered. Tabs are the kit's indentation; any consistent indentation works.

### 4.2 API reference

`api` is a `PluginAPI` object. Registration calls are only valid inside `register`.

| Call | Signature of `func` | When called | Return value, errors |
|---|---|---|---|
| `api.command(name, func, help="", args="", min_args=0)` | `func(args_list)` | `master.py NAME ARGS...` | `func` returns the exit code (None = 0; a non-zero int exits with it). `api.command` returns True, or False when refused (warning, plugin still loads): invalid name (lower-case letters, digits, `-`), a built-in command name, a name already taken by another plugin or by this plugin, `func` not callable. Fewer than `min_args` arguments: one usage line, exit 2. Exception in `func`: one stderr line `plugin NAME: command X failed: ...`, exit 1 |
| `api.on_claim(func)` | `func()` | `claim` | returns a string or a list of lines (empty/None = nothing); printed with the prefix `[plugin name] ` |
| `api.on_status(func)` | `func()` | `status` and `status-all` | same as `on_claim` |
| `api.brief_pitfalls(func)` | `func(job, model, board)` | `brief JOB` | string or list of lines, appended to the PITFALLS block (after `tooling.pitfalls`), no prefix |
| `api.hook_check(func)` | `func(tool_name, tool_input, data)` | `master.py hook` (PreToolUse), before the built-in checks | decision, see 4.4 |
| `api.on(event, func)` | `func(payload)` | after the action of `event` succeeded | return value ignored. An unknown event name raises `ValueError` (plugin `FAILED`); a non-callable `func` raises `TypeError` |
| `api.config(section=None)` | - | any time | copy of `"plugins": {section: {...}}` (default section: the plugin's own name); `{}` when missing or not an object. Changes to the copy do not persist |
| `api.state_path(name)` | - | any time | path `<state dir>/plugins/<plugin>/<basename of name>`; the folder is created |
| `api.log(*parts)` | - | any time | appends a timestamped line to `<state dir>/plugins/<plugin>/plugin.log`; write errors are swallowed |

Attributes: `api.name` (plugin name), `api.version` (plugin API version, `9.10.0`), `api.kit_version` (the kit `VERSION`), `api.project_dir`, `api.state_dir`, `api.platform` (`sys.platform`).

`on_claim`, `on_status`, `brief_pitfalls`, `hook_check` may be registered several times per plugin; all callbacks run, in registration order, plugins in name order. A callback that is not callable raises `TypeError` at registration (plugin `FAILED`).

### 4.3 Events

`api.on(event, func)` accepts exactly these events (`PLUGIN_EVENTS`). The payload is a read-only mapping (assignment raises `TypeError`); copy it with `dict(payload)` to store it. Every payload has `event` and `time` (`YYYY-MM-DD HH:MM:SS`) next to the fields below.

| Event | Fired by | Payload fields |
|---|---|---|
| `agent_add` | `agent-add`, `brief` (registration), `agent-hook` | `agent`, `owner`, `what`, `status`, `agent_id`, `replaced` |
| `agent_done` | `agent-done` | `agent`, `tokens`, `model`, `kind` |
| `proc_add` | `proc-add` | `pid`, `owner`, `what`, `log`, `status` |
| `proc_end` | `proc-wait` (a process ended, an agent stopped running or its status file says DONE) | `kind` (`proc` or `agent`), `pid`, `agent`, `owner`, `what`, `state`, `status`, `log` or `final` |
| `q_add` | `q-add` | `id`, `title`, `board`, `where`, `asked`, `text`, `default`, `supersedes` |
| `q_answer` | `q-answer` | `id`, `title`, `date`, `text` |
| `t_add` | `t-add` | `id`, `title`, `source`, `added`, `text` |
| `t_done` | `t-done` | `id`, `title`, `date`, `text` |
| `handover_check` | `claim`, `procs`, `handover-age` | `file`, `minutes`, `tracked`, `untracked`, `stale` |

Some fields can be None (for example `tokens` when unknown). Use `payload.get("field")` for fields you do not control.

### 4.4 hook_check decisions

`func(tool_name, tool_input, data)` receives the tool name (`Edit`, `Write`, `MultiEdit`, `Bash`, ... as configured by the hook matcher), `tool_input` (read-only mapping, e.g. `file_path` or `command`) and `data` (the whole PreToolUse JSON, read-only). It returns:

| Return | Meaning |
|---|---|
| `None` | no opinion |
| `("deny", reason)` | block this tool call |
| `("allow", reason)` | allow it without a permission prompt |
| `{"decision": "deny" or "allow", "reason": "..."}` | same as the tuples |
| a bare string `"deny"` / `"allow"` | decision without a reason |

Anything else is ignored. Rules:
- Any `deny` blocks: `master.py hook` prints `BLOCKED (plugin): <plugin>: <reason>` to stderr and exits 2. A deny applies to every session, master or not. Deny wins over allow.
- Plugin decisions run before the built-in master-lock checks. If no plugin denies and the built-in checks pass, the allow decisions print the PreToolUse JSON with `permissionDecision: "allow"`, which skips the permission prompt. Use `allow` only for narrowly matched calls.
- An exception in `hook_check` is reported on stderr and counts as no decision (the call is not blocked by the plugin).
- A hook has about 10 seconds (`timeout` in `settings.hooks.example.json`): keep it fast.

### 4.5 brief_pitfalls, on_claim, on_status

```python
api.brief_pitfalls(lambda job, model, board: "Never write under dist/ (the master opens the gate).")
api.on_claim(lambda: ["gate: closed", "next release: Friday"])   # printed as "[my_feature] gate: closed", ...
api.on_status(lambda: None)                                        # None or "" prints nothing
```

`board` and `model` can be empty strings; do not assume they are set.

### 4.6 Config sections, state path, log

- Config: `"plugins": {"my_feature": {"folders": ["dist"]}}` is read with `api.config()`, normally once in `register`. Every `master.py` call is a new process that reads the config file again.
- State: use `api.state_path("name")` for flags, JSON and logs. It lives in the state dir, not in the repository, and survives kit upgrades. Do not write into the plugins folder.
- Log: `api.log(...)` for a few diagnostic lines per action.

### 4.7 Error isolation

| Situation | Result |
|---|---|
| exception or `SystemExit` while importing or in `register` | `plugin NAME: failed: <error>` on stderr of every command (not on `hook`, `agent-hook`, `stop-hook`); `FAILED` in `plugins`; nothing of it registered |
| `requires` does not match | `SKIPPED`, nothing registered |
| refused `api.command` | `WARNING` in `plugins`; counts as a problem for `plugins --check`; the rest of the plugin loads |
| exception in `on_claim`, `on_status`, `brief_pitfalls`, event callback | one stderr line `plugin NAME: ... failed: ...`; the command carries on |
| exception in a command `func` | one stderr line, exit 1 |

### 4.8 Load order and discovery

- Folders from `dirs` (default `session-master-kit/plugins`) are scanned for `*.py` (sorted), then the `files` entries are added.
- Files whose name starts with `_` are skipped (helper modules).
- Plugins load in name order, once per process. The first plugin (by name) that registers a command name keeps it.
- Two files with the same plugin name: the first is loaded, the second is `FAILED` as `duplicate plugin name`.
- Plugins are imported with `python3 -I` (isolated mode): the plugin folder is not on `sys.path`. A plugin that imports a helper module adds its own folder to `sys.path` first. No `__pycache__` is written into the plugins folder.
- `MASTER_NO_PLUGINS=1` in the environment loads no plugin at all (one command to rule plugins out while debugging).
- Stay stdlib-only and OS-neutral like `master.py`; check `api.platform` for OS-specific paths.

### 4.9 API versioning and requires

The plugin API version is `api.version` (currently `9.10.0`) and follows the kit versioning: MINOR releases only add to the API, a MAJOR release may change it (the CHANGELOG lists what to adapt). `requires` is a comma-separated list of clauses with the operators `>=`, `>`, `<=`, `<`, `==`, `!=` and a version of one to three numbers; a bare version means `>=`. A malformed clause makes the plugin `FAILED` (`bad requires clause`). Declare the lowest API version your plugin needs, e.g. `requires = ">=9.10"`.

## 5. Worked examples

The three examples in `examples/plugins/` cover the main hooks. Read the files; the key parts follow.

### 5.1 deploy_gate: hook_check + command + claim/status line + pitfall

Config: `"plugins": {"deploy_gate": {"folders": ["dist", "release"]}}`. While the gate is closed, writes under those folders are denied.

```python
def register(api):
	cfg = api.config()
	folders = [f.strip("/\\") for f in cfg.get("folders", []) if f and f.strip("/\\")]
	flag = api.state_path("open")          # the gate is "open" while this file exists

	def check(tool, tool_input, data):
		if not folders or is_open():
			return None
		if tool in _FILE_TOOLS:
			f = under(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
			if f:
				return ("deny", "deploy gate closed: writes under %s/ need `master.py deploy-gate open`" % f)
		...
	api.hook_check(check)
	api.command("deploy-gate", command, help="open, close or show the deploy gate", args="[open|close|status]")
	api.on_claim(claim_line)
	api.on_status(claim_line)
	api.brief_pitfalls(pitfall)
```

Points: the state is one flag file under `api.state_path`, so every `master.py` process sees the same gate; `under()` compares `realpath` values so symlinked temp folders compare equal; the deny reason tells the agent exactly which command opens the gate; `claim_line` returns None while the gate is closed (nothing printed).

### 5.2 keep_awake: command + on(event) + status line + external process

Config: `"plugins": {"keep_awake": {"minutes": 60, "on_events": ["agent_add", "proc_add"]}}`.

```python
def register(api):
	cfg = api.config()
	default_minutes = float(cfg.get("minutes", 60))
	path = api.state_path("keep-awake.json")      # {"pid", "until"}
	...
	def on_event(payload):
		start(default_minutes)

	api.command("keep-awake", command, help="keep the machine awake for MINUTES (default from config), stop, status",
	            args="[MINUTES|stop|status]")
	api.on_claim(status_line)
	api.on_status(status_line)
	for ev in cfg.get("on_events", ["agent_add", "proc_add"]):
		api.on(ev, on_event)
```

Points: the event list comes from config, so `"on_events": []` turns the automatic extension off; the helper process is started detached and its pid is stored in the state file; on a system without a keep-awake tool the command prints `unsupported` and does nothing.

### 5.3 activity_log: many events, one handler, state file with a size cap

Config: `"plugins": {"activity_log": {"max_lines": 2000, "events": ["agent_add", "agent_done"]}}` (`events` omitted = all events).

```python
def register(api):
	cfg = api.config()
	wanted = [e for e in (cfg.get("events") or EVENTS) if e in EVENTS]
	path = api.state_path("events.jsonl")

	def record(payload):
		with open(path, "a", encoding="utf-8") as f:
			f.write(json.dumps(dict(payload), ensure_ascii=False, default=str) + "\n")
		... # keep the newest max_lines lines
	for ev in wanted:
		api.on(ev, record)
	api.command("activity", command, help="newest lifecycle events (default 20)", args="[N]")
	api.on_claim(on_claim)      # "N event(s) since the previous claim"
	api.on_status(on_status)
```

Points: `dict(payload)` copies the read-only mapping before JSON encoding; unknown event names from the config are filtered out before `api.on` (an unknown name would fail the plugin); `on_claim` stores a mark file with `api.state_path` to count events since the previous claim.

## 6. Testing a plugin

The kit's tests (`tests/test-kit-plugins.py`, `tests/test-kit-plugins-e2e.py`) use real `python3 -I master.py` calls in a temporary project; nothing is mocked. The recipe:

1. Create a temp directory with a project folder (`.claude/`, `docs/agent-status/`), copy the kit's `session-master-kit/` into it (or `master.py install`), put the plugin under `session-master-kit/plugins/`.
2. Use a temp state dir so the real one is untouched: environment `CLAUDE_PROJECT_DIR` (project), `CLAUDE_MASTER_DIR` (state dir), `CLAUDE_SESSION_PID` (any live pid, e.g. the test's own), `MASTER_NO_CAFFEINE=1`, `MASTER_NO_STATS=1`; remove `MASTER_NO_PLUGINS` from the environment.
3. Call `master.py` with `subprocess` and assert on exit code, stdout and stderr.
4. For `hook_check`, pipe a PreToolUse JSON into `master.py hook`: exit 2 and `BLOCKED (plugin)` on stderr = denied; exit 0 = not denied; stdout containing `permissionDecision` = allowed.

Test template:

```python
import json, os, shutil, subprocess, sys, tempfile

KIT = sys.argv[1]                       # kit folder
T = tempfile.mkdtemp(prefix="plugtest-")
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
shutil.copytree(os.path.join(KIT, "tools", "session-master"), os.path.join(P, "tools", "session-master"),
                ignore=shutil.ignore_patterns("__pycache__"))
PD = os.path.join(P, "tools", "session-master", "plugins")
os.makedirs(PD)
shutil.copy("my_feature.py", PD)        # the plugin under test
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"),
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
ENV.pop("MASTER_NO_PLUGINS", None)
M = os.path.join(P, "tools", "session-master", "master.py")
fails = 0

def run(*args, stdin=None):
	r = subprocess.run([sys.executable, "-I", M] + list(args), input=stdin.encode() if stdin else None,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

def ok(cond, what):
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	fails += 0 if cond else 1

rc, out, err = run("plugins", "--check")
ok(rc == 0 and "plugins --check: OK" in out, "plugin loads")
rc, out, err = run("release-note", "first")
ok(rc == 0 and "noted" in out, "command runs")
pre = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": os.path.join(P, "dist", "x")}})
rc, out, err = run("hook", stdin=pre)
ok(rc == 2 and "BLOCKED (plugin)" in err, "hook denies")
sys.exit(1 if fails else 0)
```

Adjust the three last checks to your plugin. To test a callback event, run the command that fires it (for example `t-add --title Ship "ship the build"` or `agent-add --from NAME JOB WHAT --status docs/agent-status/JOB.md`; set `MASTER_QUESTIONS_FILE` and `MASTER_TASKS_FILE` to temp files as `tests/test-kit-plugins.py` does) and read the plugin's state file. `plugins --check` in CI catches load errors without running any plugin code besides `register`.

## 7. Adopting plugins in an existing project

For a project whose `master.py` was edited locally (own commands, extra claim warnings, extra hook checks) the goal is: unmodified `master.py` + the same behaviour from plugins.

Checklist:
1. **Diff the fork against the kit.** `diff -u <kit>/session-master-kit/master.py <fork folder>/master.py` (or `git diff` against the commit that installed the kit). Write each change down as one line.
2. **Map each change to a hook** (table below).
3. **Move one change at a time** into a file in `session-master-kit/plugins/`. Keep the command's name and arguments the same as in the fork, so scripts and docs that call it keep working.
4. **After each move:** `master.py plugins --check`, then the project's own tests or a manual run of the moved command, comparing its output with the fork's.
5. **When every change is moved:** replace `session-master-kit/master.py` (and the other kit files) with the kit copy, unmodified; run `plugins --check` and the tests again.
6. A change that no hook can express is a feature request for the kit, not a reason to edit `master.py` again.

### Migrating a forked master.py to plugins: mapping table

| Local change in master.py | Plugin API |
|---|---|
| new subcommand (`elif cmd == "x"`) | `api.command("x", func, help, args, min_args)` |
| extra lines or warnings printed by `claim` | `api.on_claim(func)` |
| extra lines in `status` / `status-all` | `api.on_status(func)` |
| code added after `agent-add`, `agent-done`, `proc-add`, `proc-wait`, `q-add`, `q-answer`, `t-add`, `t-done`, handover check | `api.on(event, func)` (events in 4.3) |
| extra pitfall lines in briefs | `api.brief_pitfalls(func)` (or the config key `tooling.pitfalls` for fixed lines) |
| extra allow/deny rules in `hook` | `api.hook_check(func)` |
| own state or flag files | `api.state_path(name)` |
| own config keys | `"plugins": {"<plugin>": {...}}` + `api.config()` |
| own debug output | `api.log(...)` |

Notes for the move:
- A fork's `hook` rule becomes a `hook_check` that returns `("deny", reason)`; copy the reason text so agents see the same message.
- A fork's global variable or file in the state dir becomes `api.state_path(...)`.
- If a fork command has the name of a later built-in command, the built-in wins and the plugin command is refused (`WARNING`); give the plugin command a new name and update its callers.

## 8. Upgrading the kit with plugins installed

- Run `python3 -I <new kit>/session-master-kit/master.py install <project>` (10.0.0; it replaces the kit files, both `VERSION` files included). The `plugins/` folder is not part of the kit and stays as it is.
- Run `master.py plugins --check` after every upgrade. A plugin whose `requires` does not match the new `api.version` is `SKIPPED` with a message; the other plugins keep working.
- A new built-in command with the same name as a plugin command takes precedence; the plugin command is refused with a warning (`plugins --check` exits 1) and needs a new name.
- MINOR kit releases only add to the plugin API; read the CHANGELOG of a MAJOR release for changes to adapt.

## 9. Troubleshooting

| Message or symptom | Cause and fix |
|---|---|
| `plugin NAME: failed: <error>` on stderr, `FAILED` in `plugins` | the file raised while loading: syntax error, import error, exception in `register`, no `register(api)` function, unknown event name, invalid or reserved plugin name, duplicate name. Fix the file, run `plugins --check`. `master.py` works without the plugin meanwhile |
| `plugin NAME: command 'x' refused: ...`, `WARNING` in `plugins` | the name is a built-in command, was registered earlier by another plugin (name order), or is not lower-case letters/digits/`-`. Rename the plugin command |
| `skipped: requires ..., plugin API is ...`, `SKIPPED` | `requires` does not match `api.version`. Upgrade the kit or adapt the plugin and its `requires` |
| `bad requires clause` | `requires` is not of the form `>=9.10` / `>=9.10, <10` |
| `DISABLED` | name in `"disabled"`, or `"enabled"` exists and does not list it |
| nothing listed | wrong folder: the first line of `plugins` shows the folders and `(missing)`; or `MASTER_NO_PLUGINS=1` is set; or the file name starts with `_` |
| `plugin NAME: event X failed: ...`, `on_claim failed`, `hook_check failed` | an exception in a callback. The command itself still worked. Fix the plugin |
| a tool call is blocked: `BLOCKED (plugin): NAME: reason` | a `hook_check` of that plugin denied it; the reason names the plugin. Test it with `MASTER_NO_PLUGINS=1` to rule the plugin in or out. A deny applies to every session |
| a plugin allow skips a prompt you wanted | `allow` decisions print `permissionDecision: "allow"`; narrow the match or return None |
| a hook check never fires | the PreToolUse matcher in `settings.json` does not include that tool (default: `Edit|Write|MultiEdit|Bash`), or the `master.py hook` entry is missing |
| module not found inside a plugin | `python3 -I` does not put the plugin folder on `sys.path`; add it before the import |
| config change has no effect | check the JSON syntax of `session-master-kit/session-master.json` and that the section name equals the plugin name |

First debugging steps: `master.py plugins` (state and registrations per plugin), `MASTER_NO_PLUGINS=1 master.py <command>` (does the problem go away?), the plugin's `plugin.log` in `<state dir>/plugins/<plugin>/`.

## 10. Best practices

- **Fast callbacks.** Plugins load in every `master.py` process, including hooks that run before every tool call. Keep imports light, do no scanning of big folders, no sleeps.
- **No network.** No downloads and no remote calls from a callback; a hook that waits on a network blocks the tool call.
- **Idempotent state.** Commands and event callbacks can run twice or concurrently (several sessions). Write state atomically (write a temp file, then `os.replace`), tolerate a missing or half-written file (see `read()` in `keep_awake.py` and `activity_log.py`), and never assume an earlier callback ran.
- **One plugin per feature.** Small files with one concern are easier to enable, disable and review.
- **Narrow decisions.** `deny` with a reason that names the fix; `allow` only for exact, harmless matches.
- **Namespaced commands.** Use a project-specific command name so a future built-in does not collide.
- **Stdlib only, OS-neutral.** Same rules as `master.py`; use `api.platform` for platform differences and `os.path` for paths.
- **Declare `requires` and `version`.** They show in `plugins` and make upgrades visible.
- **Test with `plugins --check`** in the project's CI or test script.

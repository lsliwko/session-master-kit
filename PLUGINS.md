# Plugins: developing and adopting

A plugin is a Python file that adds a project's own features beside an unmodified `master.py`: commands, lines printed by `claim` and `status`, handlers for lifecycle events and Claude Code hook events, text added to the session context (user prompt, session start), extra pitfall lines in briefs, allow/deny decisions in the PreToolUse hook, and kit actions (inbox post, numbered question or task, registered process, after-demo queue, lock, private SQLite database, desktop notification). The project keeps `master.py` identical to the kit copy, so installing a newer kit is a plain copy.

**Plugins never start agents.** The API has no call that starts a Claude agent or session; a plugin that needs work done asks the master with `api.post` or `api.ask`.

Contents: 1 Purpose and trust model, 2 Quick start, 3 Folder layout, 4 Developing a plugin, 5 Worked examples, 6 Testing a plugin, 7 Adopting plugins in an existing project, 8 Installing a newer kit with plugins, 9 Troubleshooting, 10 Best practices, 11 Hook entries, 12 Actions and storage, 13 Data in events, 14 Master notes and sub-agent question requests, 15 Host telemetry, 16 Search index keeper. The kit manual is [INSTRUCTIONS.md](INSTRUCTIONS.md).

To write a first plugin, start with section 2. Before installing a newer kit, read section 8. Plugin API 11 plugins that use `loop_tick` also need [periodic plugin work](#55-periodic-plugin-work).

All commands below run from the project root as `python3 -I session-master-kit/master.py ...` (written `master.py ...` in the text).

## 1. Purpose and trust model

- **Purpose.** Project-specific behaviour (a deploy gate, a keep-awake process, an activity log, an extra claim warning, a project pitfall in every brief) lives in `session-master-kit/plugins/*.py`. `master.py` stays untouched.
- **Trust.** A plugin is local project code. It runs inside the `master.py` Python process with the same permissions as `master.py` itself. Only files in the configured folders or `files` list are loaded. Upgrades replace an enabled `task_progress.py` at its standard path with the shipped copy, including local edits, and the installer prints a warning (see [section 8](#8-installing-a-newer-kit-with-plugins)). Review a plugin like any other script of the repository.
- **Isolation.** A plugin that fails to load is reported in one line and skipped. An exception inside a callback is reported in one line and never changes the result of the command that triggered it. `master.py` keeps working with a broken plugin.

## 2. Quick start

1. Create the plugins folder and copy an example into it:
   ```
   mkdir -p session-master-kit/plugins
   cp <kit>/examples/plugins/deploy_gate.py session-master-kit/plugins/
   ```
2. Enable and configure it in `session-master-kit/session-master-config.json` (all keys optional; without `"enabled"` every plugin in the folder loads):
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

Hook checks (`hook_check`) work through the existing `master.py hook` PreToolUse entry of `examples/hooks/claude.settings.hooks.example.json`; no new hook entry is needed. That entry's matcher is `Edit|Write|MultiEdit|Bash`, so a `hook_check` only sees those tools unless the matcher is extended.

## 3. Folder layout

```
<project>/
  session-master-kit/
    master.py, VERSION, ...         # kit files: replaced as a whole by `master.py install`
    plugins/                        # project plugins including the optional task progress plugin
      deploy_gate.py
      my_feature.py
      _helpers.py                   # names starting with "_" are not loaded as plugins
    session-master-config.json             # "plugins": {...}
~/.cache/claude-master/<project folder name>/     # state dir (override with SESSION_MASTER_DIR, legacy alias CLAUDE_MASTER_DIR)
  plugins/<plugin>/                 # per-plugin state: api.state_path(NAME) files and plugin.log (api.log)
<kit>/examples/plugins/             # example plugins, not loaded until copied
  deploy_gate.py, keep_awake.py, activity_log.py, task_progress.py, disk_space_guard.py, cloud_guard.py, master_notes.py,
  fast_handover.py, host_telemetry.py, provider_quota_plugin.py, rag_index.py
```

Config keys in `session-master-kit/session-master-config.json`, object `"plugins"`:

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
requires = ">=10.0"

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
| `requires` | plugin API requirement, e.g. `">=10.0"` or `">=10.0, <11"` (section 4.9) |
| `register(api)` | required; called once per process after the module is imported |

`register` only registers. If it raises (or calls `sys.exit`), the plugin is `FAILED` and nothing it registered stays registered. Tabs are the kit's indentation; any consistent indentation works.

### 4.2 API reference

`api` is a `PluginAPI` object. Registration calls are only valid inside `register`.

| Call | Signature of `func` | When called | Return value, errors |
|---|---|---|---|
| `api.command(name, func, help="", args="", min_args=0)` | `func(args_list)` | `master.py NAME ARGS...` | `func` returns the exit code (None = 0; a non-zero int exits with it). `api.command` returns True, or False when refused (warning, plugin still loads): invalid name (lower-case letters, digits, `-`), a built-in command name, a name already taken by another plugin or by this plugin, `func` not callable. Fewer than `min_args` arguments: one usage line, exit 2. See [Error isolation](#47-error-isolation) for exceptions in `func`. |
| `api.on_claim(func)` | `func()` | `claim` | returns a string or a list of lines (empty/None = nothing); printed with the prefix `[plugin name] ` |
| `api.on_status(func)` | `func()` | `status` and `status-all` | same as `on_claim` |
| `api.brief_pitfalls(func)` | `func(job, model, board)` | `brief JOB` | string or list of lines, appended to the PITFALLS block (after `tooling.pitfalls`), no prefix |
| `api.hook_check(func)` | `func(tool_name, tool_input, data)` | `master.py hook` (PreToolUse), before the built-in checks | decision, see 4.4 |
| `api.on_prompt(func)` | `func(prompt, data)` | `master.py prompt-hook` (UserPromptSubmit) | None, a string or a list of lines: added to the session context for this prompt (section 11) |
| `api.on_session_start(func)` | `func(source, data)` | `master.py session-hook` (SessionStart; `source` = `startup`, `resume`, `clear`, `compact`) | same as `on_prompt`, added as SessionStart context |
| `api.on_post_tool(func)` | `func(tool_name, tool_input, data)` | `master.py post-hook` (PostToolUse) for the tools of that entry's matcher; `data["tool_response"]` holds the result | return value ignored (observe only) |
| `api.on(event, func)` | `func(payload)` | after the action of `event` succeeds | For events other than `loop_tick`. The host ignores the return value. An unknown event raises `ValueError`. A non-callable `func` raises `TypeError`. See section 4.3 for built-in and custom events. |
| `api.on("loop_tick", func, interval_seconds=N)` | `func(payload)` | on the first eligible task-loop tick, then when the interval has elapsed | Required positive whole seconds. See [periodic plugin work](#55-periodic-plugin-work). |
| `api.service(name, check, start=None, stop=None, used=None, managed=True)` | `check()`, `start(env)`, `stop()`, `used()` | `claim`, `handover-start`, SessionStart after a compaction or resume, every task-loop minute, `procs` and `status-all` | Adds a [service of the master](INSTRUCTIONS.md#services-of-the-master). `check` returns `{"state": "alive" \| "dead" \| "unknown" \| "stopped" \| "foreign", "pid": N, "owner": {...}, "detail": "..."}`; `stopped` = stopped on purpose, `foreign` = served by another project's master. `start(env)` must start the program detached with `env` (per-session variables removed, `SESSION_MASTER_SERVICE_OWNER` added; store the owner in the program's record and return it from `check`) and raise on failure; `stop()` stops it for a restart; `used()` says whether the project uses it (default True). `managed=False` only shows and verifies it. Returns the service, or None when refused (warning): invalid name (lower-case letters, digits, `-`), a kit service name (`dashboard`, `index-watch`) or a `check` that is not callable. A `start`, `stop` or `used` that is not callable raises `TypeError`. |
| `api.emit(event, payload=None, **fields)` | - | any time after `register` | fires the custom event `plugin.<this plugin>.<event>` (event: lower-case letters, digits, `_`; else `ValueError`) to every `api.on` subscriber, payload rules of section 13; returns the number of callbacks called. Nested emits deeper than 5 are dropped |
| `api.post(text)` | - | any time | post to the master inbox as `plugin:<name>`; post number or None (section 12) |
| `api.ask(title, text, options=None, default=None)` | - | any time | numbered question (`q-add`), options rendered `(a) ... (b) ...`; Q number, or None when refused (non-master session; use the optional master_notes q-request command for reviewable sub-agent requests) |
| `api.task(title, text)` | - | any time | numbered task (`t-add`, source `plugin:<name>`); T number or None |
| `api.spawn(argv, what, log_path=None)` | - | any time | starts the list `argv` detached (no shell), registered like `proc-add`; pid or None. Never for agents |
| `api.after_demo(cmd)` | - | any time | queues `cmd` like `master.py after-demo`; queue number or None (empty or leading `-` refused) |
| `api.lock(name, timeout=10.0)` | - | any time | context manager, cross-process lock file in the plugin's state folder; yields True (held) or False (timeout) |
| `api.sqlite(name)` | - | any time | `sqlite3` connection to the plugin's private database `<state dir>/plugins/<plugin>/<name>` (WAL, section 12) |
| `api.notify(text, title=None)` | - | any time | writes the message to `plugin.log`; always False (no desktop notification) |
| `api.run(args, timeout=10, cwd=None, env=None)` | - | any time | runs a short command (list, no shell), kills its process group on timeout; dict `{rc, stdout, stderr, timed_out, ok, error, stdout_path, stderr_path}` (section 12) |
| `api.config(section=None)` | - | any time | copy of `"plugins": {section: {...}}` (default section: the plugin's own name); `{}` when missing or not an object. Changes to the copy do not persist |
| `api.state_path(name)` | - | any time | path `<state dir>/plugins/<plugin>/<basename of name>`; the folder is created |
| `api.log(*parts)` | - | any time | appends a timestamped line to `<state dir>/plugins/<plugin>/plugin.log`; write errors are swallowed |

Attributes: `api.name` (plugin name), `api.version` (plugin API version, `11.0.0`), `api.kit_version` (the kit `VERSION`), `api.project_dir`, `api.state_dir`, `api.platform` (`sys.platform`).

`on_claim`, `on_status`, `brief_pitfalls`, `hook_check`, `on_prompt`, `on_session_start`, `on_post_tool` may be registered several times per plugin; all callbacks run, in registration order, plugins in name order. A callback that is not callable raises `TypeError` at registration (plugin `FAILED`).

### 4.3 Events

This is the complete list of plugin events and context callbacks. Only `loop_tick` requires the `interval_seconds` keyword. All other events reject it. `api.on` accepts the events of `PLUGIN_EVENTS` (rows with an `api.on` name) and custom `plugin.<plugin>.<event>` names. The payload is a read-only mapping (assignment raises `TypeError`); copy it with `dict(payload)` to store it. Every `api.on` payload has `event` and `time` (`YYYY-MM-DD HH:MM:SS`) next to the fields below. Fields ending in `_path` are absolute file paths, each with a `_size` field (bytes, None when the file is missing); see section 13.

Effect: **observe** = return value ignored; **context** = returned text is added to the session context; **decision** = can deny or allow the tool call.

| Event / callback | When it fires | Payload fields (`*_path` = file path, `*_size` added) | Effect | Example use |
|---|---|---|---|---|
| `agent_add` | `agent-add`, `brief` (registration), `agent-hook` | `agent`, `owner`, `what`, `status` (as given), `agent_id`, `replaced`, `status_path`; `tasks` (task numbers) only when linked | observe | start a keep-awake process |
| `agent_done` | once per agent, by the first that ends it: `agent-done`, its final STATUS line (seen by `procs`, `status-all`, `proc-wait`) or `archive`; not for an ORPHANED agent or one in the HANDOFF state. When `agent-done` brings the first token count after an event without one, the event is sent once more with `update` | `agent`, `tokens`, `model`, `kind` (None when not known yet), `ledger_path` (token ledger), `reason` (`agent-done`, `status file`, `archived`); `tasks` only when linked; `update` (true) only on the token update | observe | add a line to the agent's status file |
| `proc_add` | `proc-add`, `api.spawn` | `pid`, `owner`, `what`, `log`, `status`, `log_path`, `status_path` | observe | keep-awake while long jobs run |
| `proc_end` | `proc-wait` (a process ended, an agent stopped running or its status file says DONE) | `kind` (`proc` or `agent`), `pid`, `agent`, `owner`, `what`, `state`, `status`, `log` or `final`, `status_path`, `log_path` | observe | notify the user, tail the log |
| `q_add` | `q-add`, `api.ask` | `id`, `title`, `board`, `where`, `asked`, `text`, `default`, `supersedes`, `questions_path`, `ledger_path` (ledger mode) | observe | mirror questions to a chat channel |
| `q_asked` | `q-asked` | `id`, `title`, `date`, `questions_path`, `ledger_path` | observe | count how often a question was asked |
| `q_answer` | `q-answer` | `id`, `title`, `date`, `text`, `questions_path`, `ledger_path` | observe | apply a config change chosen by the answer |
| `t_add` | `t-add`, `api.task` | `id`, `title`, `source`, `added`, `text`, `tasks_path`, `ledger_path` | observe | mirror tasks to an issue tracker |
| `t_status` | `t-status` | `id`, `title`, `date`, `text`, `tasks_path`, `ledger_path` | observe | start/pause task timers (`task_progress`) |
| `t_done` | `t-done` | `id`, `title`, `date`, `text`, `tasks_path`, `ledger_path` | observe | release-note line |
| `t_tokens` | `agent-done` of an agent linked to tasks, `t-tokens` (one event per task) | `id`, `title`, `tokens`, `seconds` (this share, None when unknown), `total`, `total_seconds` (task totals so far), `agents` (distinct agents on the task), `split` (tasks sharing the count), `agent`, `model`, `model_id`, `kind`, `note`, `tasks_path`, `ledger_path` | observe | budget warning when a task passes a limit |
| `ledger_event` | `t-set`, `t-redo`, `t-spend`, `t-wait`, `t-link`, `t-size`, `t-check`, `q-cost`, `q-rule`, the size flags of `agent-done` | `kind` (`t`/`q`), `id`, `type` (ledger event name: `set`, `rework`, `spend`, `wait`, `link`, `size`, `check`, `cost`, `rule`), `fields` (JSON of the event fields), `tasks_path` or `questions_path`, `ledger_path` | observe | spend alarm, mirror checks to CI |
| `handover_check` | `claim`, `procs`, `handover-age` | `file`, `handover_path`, `minutes`, `tracked`, `untracked`, `stale` | observe | warn when the handover is stale |
| `master_claim` | `claim` (after the lock is written) | `name`, `pid`, `previous_master`, `older_sessions` (names), `lock_path`, `inbox_path` | observe | log master changes, notify |
| `loop_tick` | The first eligible round that reaches maintenance and each round when the callback is due | `now` (epoch seconds) | observe | check a work queue |
| `inbox_post` | `post`, `api.post` | `n`, `sender`, `text`, `master`, `inbox_path` | observe | desktop notification for a new post |
| `brief_written` | `brief JOB` (skeleton file written) | `job`, `model`, `board`, `placeholders`, `brief_path` | observe | lint the brief file |
| `after_demo_queued` | `after-demo`, `api.after_demo` | `id`, `command`, `pid`, `owner`, `position`, `log_path`, `queue_path` | observe | show the queue length |
| `after_demo_done` | the detached after-demo watcher, after a queued command ended | `id`, `command`, `rc`, `owner`, `log_path`, `done_path` | observe | notify on a failed (rc != 0) command |
| `stop` | `stop-hook` (Stop), before the built-in reminder | Claude Code hook fields: `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `stop_hook_active`, ... | observe | session activity log |
| `session_start` | `session-hook` (SessionStart) | hook fields incl. `source`, `transcript_path` | observe | record session starts |
| `subagent_stop` | `event-hook` (SubagentStop) | hook fields incl. `stop_hook_active`, `transcript_path` | observe | check a finished agent's status file |
| `pre_compact` | `event-hook` (PreCompact; Gemini CLI: PreCompress) | hook fields incl. `trigger` (`manual`/`auto`), `custom_instructions`, `transcript_path` | observe | copy the transcript before compaction |
| `post_compact` | `event-hook` (PostCompact: Claude Code, Codex) | hook fields incl. `trigger`, `compact_summary` (Claude Code), `transcript_path` | observe | log the summary size |
| `notification` | `event-hook` (Notification) | hook fields incl. `message`, `transcript_path` | observe | forward permission/idle notices |
| `session_end` | `event-hook` (SessionEnd) | hook fields incl. `reason`, `transcript_path` | observe | clean up the session's temp files |
| `plugin.<plugin>.<event>` | `api.emit` of that plugin | the emitter's fields (section 13 rules) | observe | plugin-to-plugin signals |
| `on_prompt` callback | `prompt-hook` (UserPromptSubmit) | `func(prompt, data)`; `data` = hook fields incl. `transcript_path` | context | context-size warning, reminders |
| `on_session_start` callback | `session-hook` (SessionStart) | `func(source, data)` | context | inject the current task list |
| `on_post_tool` callback | `post-hook` (PostToolUse) | `func(tool_name, tool_input, data)`; `data["tool_response"]`, `tool_use_id` | observe | log finished tool calls |
| `hook_check` callback | `hook` (PreToolUse) | `func(tool_name, tool_input, data)` | decision | write gates (4.4) |
| `on_claim` / `on_status` / `brief_pitfalls` callbacks | `claim` / `status`, `status-all` / `brief` | see 4.5 | printed lines | extra warnings, pitfalls |

Some fields can be None (for example `tokens` when unknown). Use `payload.get("field")` for fields you do not control. The Claude Code hook fields are passed as Claude Code sends them (a key named `event` or `time` is replaced by the kit's own).

Not offered: an event that starts an agent (plugins never start agents), a "handover written" event (the kit does not write the handover; `handover_check` reports its age).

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
- A hook has about 10 seconds (`timeout` in `examples/hooks/claude.settings.hooks.example.json`): keep it fast.

### 4.5 brief_pitfalls, on_claim, on_status

```python
api.brief_pitfalls(lambda job, model, board: "Never write under dist/ (the master opens the gate).")
api.on_claim(lambda: ["gate: closed", "next release: Friday"])   # printed as "[my_feature] gate: closed", ...
api.on_status(lambda: None)                                        # None or "" prints nothing
```

`board` and `model` can be empty strings; do not assume they are set.

### 4.6 Config sections, state path, log

- Config: `"plugins": {"my_feature": {"folders": ["dist"]}}` is read with `api.config()`, normally once in `register`. Every `master.py` call is a new process that reads the config file again.
- State: use `api.state_path("name")` for flags, JSON and logs. It lives in the state dir, not in the repository, and survives a kit install. Do not write into the plugins folder.
- Log: `api.log(...)` for a few diagnostic lines per action.

### 4.7 Error isolation

| Situation | Result |
|---|---|
| exception or `SystemExit` while importing or in `register` | `plugin NAME: failed: <error>` on stderr of every command (not on `hook`, `agent-hook`, `stop-hook`); `FAILED` in `plugins`; nothing of it registered |
| `requires` does not match | `SKIPPED`, nothing registered |
| refused `api.command` | `WARNING` in `plugins`; counts as a problem for `plugins --check`; the rest of the plugin loads |
| exception in `on_claim`, `on_status`, `brief_pitfalls`, event callback | one stderr line `plugin NAME: ... failed: ...`; the command carries on |
| `KitError` from a kit library call in a command `func` | the CLI prints the diagnostic on stderr if present and exits with the error's `code` |
| other exception in a command `func` | one stderr line `plugin NAME: command X failed: ...`, exit 1 |

### 4.8 Load order and discovery

- Folders from `dirs` (default `session-master-kit/plugins`) are scanned for `*.py` (sorted), then the `files` entries are added.
- Files whose name starts with `_` are skipped (helper modules).
- Plugins load in name order, once per process. The first plugin (by name) that registers a command name keeps it.
- Two files with the same plugin name: the first is loaded, the second is `FAILED` as `duplicate plugin name`.
- Plugins are imported with `python3 -I` (isolated mode): the plugin folder is not on `sys.path`. A plugin that imports a helper module adds its own folder to `sys.path` first. Nothing is written into the plugins folder: no `__pycache__`; the compiled code of plugins in `session-master-kit/plugins/` is kept in `session-master-kit/.state/pycache/`. A changed plugin file takes effect at the next start.
- `MASTER_NO_PLUGINS=1` in the environment loads no plugin at all (one command to rule plugins out while debugging).
- Stay stdlib-only and OS-neutral like `master.py`; check `api.platform` for OS-specific paths.

### 4.9 API versioning and requires

The plugin API version is `api.version` (currently `11.0.0`). Declare `requires = ">=11.0"` for `loop_tick` with `interval_seconds`. A plugin that uses `on_prompt`, `on_session_start`, `on_post_tool`, the actions of section 12 or an event introduced with them declares `requires = ">=10.1"`; one that subscribes to `t_tokens` or `ledger_event` declares `requires = ">=10.2"`. A new major plugin API version can change existing calls. `requires` is a comma-separated list of clauses with the operators `>=`, `>`, `<=`, `<`, `==`, `!=` and a version of one to three numbers; a bare version means `>=`. A malformed clause makes the plugin `FAILED` (`bad requires clause`). Declare the lowest API version your plugin needs, e.g. `requires = ">=10.0"`.

## 5. Worked examples

These examples from `examples/plugins/` cover the main hooks. Read the files; the key parts follow.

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

### 5.4 task_progress: the task loop (`on_prompt`, `on_stop`, `task-loop run`)

`examples/plugins/task_progress.py` pushes the master when runnable work waits. Prompts, stops and the background loop build start and wait hints from the task ledger, the progress database, file claims and the agent registry (`procs.json`). The start hint lists ready tasks in priority order. Start them in independent copies or on disjoint claimed files. A positive project or machine cap reduces available slots. Wait hints name each task and its blocker, and do not block the Stop hook. A finished agent (status file ends with `STATUS: DONE|FAILED|PARTIAL`) whose linked task is still open and idle is reported once. An open task (not done, paused or pre-release) with at least one linked agent (registry `tasks`, the progress writer `t-est --by`, or the job name in the ledger status or note) and no running or orphaned linked agent gets `T<n>: all agents done (...): t-done, t-prerelease or start the next step.` in every prompt and, once per stop gap, in the stop hook; the background loop posts it with the usual repeat backoff. It is never reported as stalled, and `t-est N --state blocked|review` silences it for a task kept open on purpose. Unread master-inbox posts (the master's own excluded) add one line, `inbox: N unread post(s) #a-#b from ...`, to the stop text (the main context hook shows it at the prompt), so posts from the background loop, the watchdog or the dashboard reach the master without a manual `master.py inbox`. Invalid `task_loop` settings fall back to the defaults below.

| Key | Default | Meaning |
|---|---|---|
| `max_parallel` | 0 | no project cap when zero or omitted. A positive number limits running agents in this project |
| `stop_gap_seconds` | 30 | the same Stop-hook text is not repeated within this time (`stop_hook_active` still ends the chain) |
| `inbox_gap_seconds` | 120 | the same background-loop inbox post is not repeated within this time |
| `interval_seconds` | 30 | background-loop cycle |
| `stall_seconds` | 1200 | an active task without update for this long is reported as stalled |
| `unhandled_answer_seconds` | 600 | age at which an unhandled answer gets an inbox reminder. An unread original post suppresses reminders. A reminder can repeat after six hours |
| `require_quota` | true | the loop pushes only with a fresh local quota snapshot (provider cache file, or `provider-quotas.json` under 300 s old) above `block_below_pct`. `false`: a provider without a snapshot (Claude Code keeps no local quota percentage) runs unless its local transcripts show an active rate limit; a fresh snapshot still decides |

### 5.5 Periodic plugin work

Plugin API 11 gives every `loop_tick` callback its own interval. Each registration must pass `interval_seconds`, and a registration without it fails to load. To check a queue every five minutes, save this example as `session-master-kit/plugins/queue_monitor.py` and run `python3 -I session-master-kit/master.py plugins --check`.

```python
requires = ">=11.0"

def register(api):
    def check_queue(event):
        api.log("Queue check", event["now"])

    api.on("loop_tick", check_queue, interval_seconds=300)
```

- **Migration.** Add `interval_seconds` to every `loop_tick` registration. Use a positive integer from 1 through 9007199254740991. Missing values, booleans, strings and fractions fail plugin registration. Use `interval_seconds=1` for a callback that should run on every ordinary round.
- **Timing.** The first eligible tick can run the callback immediately. The host counts elapsed time from the start of each attempt, including failures, using a monotonic clock. A 45-second interval on a 30-second loop runs about every 60 seconds. Restarting the loop resets the timer. Store a completion record with `api.state_path` if repeating an action after a restart would be harmful.
- **Dashboard.** Under **Open tasks → Task Loop → Special conditions**, this callback has source `plugin: queue_monitor`. Disable it or change its interval there. A registered row stays in the list while the plugin is loaded. To remove the callback, remove the registration and restart the loop.
- **Identity.** The host uses the plugin name and function name, here `plugin:queue_monitor:check_queue`. Repeated function names receive suffixes such as `:2` in registration order. Use distinct, stable function names so overrides keep applying to the intended callbacks.

## 6. Testing a plugin

The kit's tests (`tests/default/test-kit-plugins.py`, `tests/default/test-kit-plugins-e2e.py`) use real `python3 -I master.py` calls in a temporary project; nothing is mocked. The recipe:

1. Create a temp directory with a project folder (`.claude/`, `docs/agent-status/`), copy the kit's `session-master-kit/` into it (or `master.py install`), put the plugin under `session-master-kit/plugins/`.
2. Set `SESSION_MASTER_PROJECT_DIR` to the temporary project, `SESSION_MASTER_DIR` to a temporary state directory and `SESSION_MASTER_PID` to the test process ID. Set `MASTER_NO_CAFFEINE=1` and `MASTER_NO_STATS=1`. Remove `MASTER_NO_PLUGINS` from the environment.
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
shutil.copytree(os.path.join(KIT, "session-master-kit"), os.path.join(P, "session-master-kit"),
                ignore=shutil.ignore_patterns("__pycache__"))
PD = os.path.join(P, "session-master-kit", "plugins")
os.makedirs(PD)
shutil.copy("my_feature.py", PD)        # the plugin under test
ENV = dict(os.environ, SESSION_MASTER_PROJECT_DIR=P, SESSION_MASTER_DIR=os.path.join(T, "state"),
           SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
ENV.pop("MASTER_NO_PLUGINS", None)
M = os.path.join(P, "session-master-kit", "master.py")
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

Adjust the three last checks to your plugin. To test a callback event, run the command that fires it (for example `t-add --title Ship "ship the build"` or `agent-add --from NAME JOB WHAT --status docs/agent-status/JOB.md`; set `MASTER_QUESTIONS_FILE` and `MASTER_TASKS_FILE` to temp files as `tests/default/test-kit-plugins.py` does) and read the plugin's state file. `plugins --check` in CI catches load errors without running any plugin code besides `register`.

## 7. Adopting plugins in an existing project

A project whose `master.py` was edited locally (own commands, extra claim warnings, extra hook checks) can move each change into a plugin: the goal is an unmodified `master.py` with the same behaviour from plugins.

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

## 8. Installing a newer kit with plugins

- **Upgrading from before 13.0.0?** Stop the dashboard and task loop before installation and restart them with the upgraded kit. The installer converts the ledger automatically. Earlier versions cannot read the converted ledger. See the [13.0.0 upgrade notes](CHANGELOG.md#1300---2026-12-19).
- Preview with `python3 -I <new kit>/session-master-kit/master.py install <project> --dry-run`. The plugin report skips exact matches and identifies missing configured plugins, missing optional examples, project-only files, outdated copies and local edits. Use the printed `--diff` command to review readable files.
- `claim` compares project files with the SHA-256 hashes saved in `plugin-examples.json` in the target state folder. An outdated copy still matches an earlier shipped example. An unknown baseline calls for manual comparison. Only a successful install from a checkout with examples refreshes the hashes. The drift report is read-only for plugin files.
- **Save local edits before upgrading.** If enabled, a differing `session-master-kit/plugins/task_progress.py` at the standard path is replaced with the shipped copy even when the ledger is current. This includes local edits. The installer warns before and after replacement and retains no backup after success. It preserves other project plugins, `briefs/` and the project configuration.
- Run `python3 -I <new kit>/session-master-kit/master.py install <project>`. Reapply needed customizations. For plugin API 11, migrate every `loop_tick` subscription to [explicit interval registration](#55-periodic-plugin-work).
- The [compatibility layer](ARCHITECTURE.md#compatibility) also forwards legacy `master.py` attributes for reads, assignments and patching. `plugins` and `plugins --check` report `M.name`, `master.name` and `main.name` references to forwarded or unknown names. These `NOTE` lines leave the exit code unchanged. Use `api.*` for new plugins.
- Run `master.py plugins --check` after every install. A plugin whose `requires` does not match the new `api.version` is `SKIPPED` with a message; the other plugins keep working.
- A new built-in command with the same name as a plugin command takes precedence; the plugin command is refused with a warning (`plugins --check` exits 1) and needs a new name.
- Check the plugin API version with `master.py plugin-api`. It is versioned separately from the kit.

## 9. Troubleshooting

| Message or symptom | Cause and fix |
|---|---|
| `plugin NAME: failed: <error>` on stderr, `FAILED` in `plugins` | the file raised while loading: syntax error, import error, exception in `register`, no `register(api)` function, unknown event name, invalid or reserved plugin name, duplicate name. Fix the file, run `plugins --check`. `master.py` works without the plugin meanwhile |
| `plugin NAME: command 'x' refused: ...`, `WARNING` in `plugins` | the name is a built-in command, was registered earlier by another plugin (name order), or is not lower-case letters/digits/`-`. Rename the plugin command |
| `skipped: requires ..., plugin API is ...`, `SKIPPED` | `requires` does not match `api.version`. Upgrade the kit or adapt the plugin and its `requires` |
| `bad requires clause` | `requires` is not of the form `>=10.0` / `>=10.0, <11` |
| `DISABLED` | name in `"disabled"`, or `"enabled"` exists and does not list it |
| nothing listed | wrong folder: the first line of `plugins` shows the folders and `(missing)`; or `MASTER_NO_PLUGINS=1` is set; or the file name starts with `_` |
| `plugin NAME: event X failed: ...`, `on_claim failed`, `hook_check failed` | an exception in a callback. The command itself still worked. Fix the plugin |
| a hook returns no decision and stderr is empty | Check `<state_dir>/hook-errors.log` for an unexpected failure in the hook handler. Each entry gives the UTC time, hook name and exception type. A busy or unwritable log can leave gaps. |
| a tool call is blocked: `BLOCKED (plugin): NAME: reason` | a `hook_check` of that plugin denied it; the reason names the plugin. Test it with `MASTER_NO_PLUGINS=1` to rule the plugin in or out. A deny applies to every session |
| a plugin allow skips a prompt you wanted | `allow` decisions print `permissionDecision: "allow"`; narrow the match or return None |
| a hook check never fires | the PreToolUse matcher in `settings.json` does not include that tool (default: `Edit\|Write\|MultiEdit\|Bash`), or the `master.py hook` entry is missing |
| module not found inside a plugin | `python3 -I` does not put the plugin folder on `sys.path`; add it before the import |
| config change has no effect | check the JSON syntax of `session-master-kit/session-master-config.json` and that the section name equals the plugin name |

First debugging steps: `master.py plugins` (state and registrations per plugin), `MASTER_NO_PLUGINS=1 master.py <command>` (does the problem go away?), the plugin's `plugin.log` in `<state dir>/plugins/<plugin>/`.

## 10. Best practices

- **Fast callbacks.** Plugins load in every `master.py` process, including hooks that run before every tool call. Keep imports light, do no scanning of big folders, no sleeps.
- **No network.** No downloads and no remote calls from a callback; a hook that waits on a network blocks the tool call.
- **Idempotent state.** Commands and event callbacks can run twice or concurrently (several sessions). Write state atomically (`platform_compat.state_files()`: `write_json`, or `update_json(path, fn, hook=True)` for a locked read-modify-write), tolerate a missing or half-written file (see `read()` in `keep_awake.py` and `activity_log.py`), and never assume an earlier callback ran.
- **One plugin per feature.** Small files with one concern are easier to enable, disable and review.
- **Narrow decisions.** `deny` with a reason that names the fix; `allow` only for exact, harmless matches.
- **Namespaced commands.** Use a project-specific command name so a future built-in does not collide.
- **Stdlib only, OS-neutral.** Same rules as `master.py`; use `api.platform` for platform differences and `os.path` for paths.
- **Declare `requires` and `version`.** They show in `plugins` and make upgrades visible.
- **Test with `plugins --check`** in the project's CI or test script.

## 11. Hook entries

The plugin callbacks and Claude Code events run only when the matching hook entry is in `.claude/settings.json`. Copy only missing entries you need from `examples/hooks/claude.settings.plugin-hooks.example.json` (Windows: `examples/hooks/claude.settings.plugin-hooks.windows.example.json`). The standard hook template already runs `master.py session-hook` on `SessionStart`. Skip that entry if present.

| Hook event | Entry command | Runs | Output |
|---|---|---|---|
| UserPromptSubmit | `master.py prompt-hook` | `on_prompt` callbacks | `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": TEXT}}` when any callback returned text, else nothing |
| SessionStart | `master.py session-hook` | `session_start` event, then `on_session_start` callbacks | same JSON with `"hookEventName": "SessionStart"` |
| PostToolUse | `master.py post-hook` | `on_post_tool` callbacks for the tools of the entry's `matcher` | nothing |
| SubagentStop, PreCompact, PostCompact, Notification, SessionEnd | `master.py event-hook` (one command for all; the event is read from `hook_event_name`) | the events `subagent_stop`, `pre_compact`, `post_compact`, `notification`, `session_end` | nothing (PreCompact of the master session: the compaction summary instructions, INSTRUCTIONS.md "Context limits and compaction") |
| Stop | existing `master.py stop-hook` | `stop` event, then the built-in reminder | unchanged |
| PreToolUse | existing `master.py hook` | `hook_check` callbacks | unchanged |

Rules:
- **Text joining.** A context callback returns None (nothing), a string (used as is, trailing newlines removed; blank = nothing) or a list of lines (blank lines dropped, joined with newlines). The texts of all callbacks are joined with newlines, plugins in name order, callbacks in registration order. No plugin prefix is added.
- **Fail open.** These hook commands always exit 0. Bad or non-object JSON on stdin = no output. An exception in a callback prints one stderr line (`plugin NAME: on_prompt failed: ...`) and the other callbacks still run. `MASTER_NO_PLUGINS=1` = no output.
- **Speed.** Every entry starts one Python process per event (`post-hook` once per matched tool call). Keep the matcher narrow and callbacks fast (about 10 seconds `timeout`).
- **Matcher.** `post-hook` sees only the tools of its entry's `matcher` (example: `Edit|Write|MultiEdit|Bash`). The existing `master.py agent-hook` entry for `Agent` stays separate.

Example: a context warning on every user prompt.

```python
"""Transcript-size warning."""
import os
version = "1.0.0"
requires = ">=10.1"

def register(api):
	limit = int(api.config().get("bytes", 5000000))
	def warn(prompt, data):
		path = data.get("transcript_path") or ""     # callbacks get the raw hook fields (no *_size added)
		size = os.path.getsize(path) if os.path.isfile(path) else 0
		return None if size < limit else "Transcript is large: suggest a new session."
	api.on_prompt(warn)
```

## 12. Actions and storage

Actions run the same code as the CLI command. The plugin host suppresses console output and records the outcome in `plugin.log`. A refusal or error returns None (False for `notify`). Callback failures record the plugin, hook and exception category. Keep secrets out of explicit `api.log` and `api.notify` messages.

| Call | Same as | Returns | Notes |
|---|---|---|---|
| `api.post(text)` | `master.py post --from plugin:<name> TEXT` | post number | works from any session; the inbox survives master changes |
| `api.ask(title, text, options=None, default=None)` | `master.py q-add --title T [--default D] TEXT` | Q number | `options` (list) appended as `(a) ... (b) ...`; `default` = a letter (`"a"`) or text. Master-only: from a non-master session (a live master that is not this session) the CLI rule `BLOCKED (master lock)` applies and the call returns None (logged); use `api.post` for reports or master_notes q-request for reviewable numbered-question requests |
| `api.task(title, text)` | `master.py t-add --title T --source plugin:<name> TEXT` | T number | master-only like `ask` |
| `api.spawn(argv, what, log_path=None)` | `proc-add` of a detached process | pid | `argv` is a list (no shell). Output goes to the plugin state folder (default `state_path("spawn.log")`). Register external filenames in `plugins.<name>.spawn_logs` as a list of absolute or project-relative paths. Owner is the live master or `plugin:<name>`. Never for agents. |
| `api.after_demo(cmd)` | `master.py after-demo CMD` | queue number | refused (None): empty command or one starting with `-` |
| `api.lock(name, timeout=10.0)` | - | context manager yielding True/False | lock file `<state dir>/plugins/<plugin>/<name>.lock`, kit lock helpers (flock; Windows `msvcrt.locking`). False after `timeout` seconds: the block still runs, check the value |
| `api.sqlite(name)` | - | `sqlite3.Connection` | see below |
| `api.notify(text, title=None)` | - | `False` | logs the message to the plugin's `plugin.log` without a desktop popup |
| `api.run(args, timeout=10, cwd=None, env=None)` | - | dict | see below |

### api.run(args, timeout=10, cwd=None, env=None)

- **No shell.** `args` is a list of strings; a string (or anything else) is refused: `ok` False, `error` set, nothing runs. `cwd` defaults to the project; `env` entries are added to the current environment.
- **Timeout.** After `timeout` seconds (default 10) the process group is killed (POSIX: new session + `killpg`; Windows: new process group + `taskkill /T /F`); `timed_out` True.
- **Result** (a plain dict) includes `rc`, `stdout`, `stderr`, `stdout_path`, `stderr_path`, `timed_out`, `ok` and `error`. Each stream retains its first 1 MiB, with an overflow marker. Text over 4096 characters is shortened and the capture saved to `<state dir>/plugins/<plugin>/run-*.txt`. These files can contain sensitive output. Log maintenance keeps the newest 100 per plugin and every capture from the last hour.
- **Never raises.** A missing program, bad `cwd` or any other error gives `ok` False with `error`.
- **Logged.** One line per call in `plugin.log` and an optional JSON line with `ts`, `tool` (`plugin:<name>`), `shape`, `rc`, `ok`, `timed_out` and `seconds`. Set `plugin_command_log` to its destination. Relative paths start at the project, `~` expands and `YYYY-MM-DD` becomes the date.
- **Which call.** Short commands: `api.run`. Long ones: `api.spawn` (detached, registered, visible in `procs`). Never raw `subprocess` in hook callbacks: a hook has about 10 seconds and a hanging child blocks the tool call.

```python
r = api.run(["git", "status", "--porcelain"], timeout=5)
if r["ok"] and r["stdout"].strip():
	api.log("uncommitted files", len(r["stdout"].splitlines()))
```

```python
with api.lock("export", timeout=5) as held:
	if held:
		do_export()
n = api.ask("Deploy target", "Where should the nightly build go?", options=["staging", "production"], default="a")
```

### api.sqlite(name)

- **Private per plugin.** The file is `<state dir>/plugins/<plugin>/<basename of name>` (folder created, `state_path` rules). Never open the kit's own state (registry, inbox, ledger, lock) with it; those stay plain files.
- **Multi-process setup.** `journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, autocommit (`isolation_level=None`). Group writes as `db.execute("BEGIN IMMEDIATE")` ... `db.execute("COMMIT")`; several `master.py` processes (hooks of several sessions) can write at the same time.
- **One connection per plugin and name per process**, cached; closed at process exit.
- **Errors** raise `sqlite3.Error`; inside a callback an unhandled one is caught like any callback error (one stderr line, never blocks a hook).
- **No large blobs.** Store large data in files (`api.state_path`) and keep paths in the database (section 13).

```python
def register(api):
	def record(p):
		db = api.sqlite("events.db")
		db.execute("CREATE TABLE IF NOT EXISTS ev (time TEXT, event TEXT, agent TEXT)")
		db.execute("INSERT INTO ev VALUES (?, ?, ?)", (p["time"], p["event"], p.get("agent")))
	api.on("agent_done", record)
```

## 13. Data in events

- **Delivery.** Payloads are delivered in-process as read-only mappings of small JSON-safe fields (strings, numbers, booleans, None, short lists).
- **Large data by file path, never inline.** In `api.on` payloads a field ending in `_path` holds an absolute path (relative paths given by the kit or by `api.emit` are made absolute against the project). Next to each `*_path` the kit adds `*_size` (bytes; None when the file does not exist), unless the producer set it. Examples: `status_path`, `brief_path`, `log_path`, `questions_path`, `tasks_path`, `ledger_path`, `inbox_path`, `lock_path`, `done_path`, and Claude Code's `transcript_path` in hook events.
- **Ownership.** The file belongs to its producer. Plugins read it and never modify it; they tolerate a missing file and a file that is still growing (read what is there, check `*_size`).
- **Cap.** A string field longer than 4096 characters is cut to 4096 and ends with `...[truncated N chars; full data: the *_path field(s) of this event]`. Read the full data from the event's `*_path` field.
- **Plugin to plugin.** Custom events (`api.emit`) follow the same rules: put large data in a file under `api.state_path(...)` and emit its path in a `*_path` field. Shared state between plugins lives in `api.state_path` files or a plugin's `api.sqlite` database.

```python
def register(api):
	def done(p):
		path = p.get("status_path")
		if path and p.get("status_size"):
			with open(path, encoding="utf-8", errors="replace") as f:
				last = f.read().splitlines()[-1:]
			api.log("finished", p["agent"], last)
	api.on("proc_end", done)
	api.command("export", lambda args: api.emit("exported", report_path=api.state_path("report.json")))
```


## 14. Master notes and sub-agent question requests

The optional example plugin `examples/plugins/master_notes.py` adds a cross-provider workflow without changing the protected question/task ledger or `master.py`. Copy it to `session-master-kit/plugins/master_notes.py`, then run `python3 -I session-master-kit/master.py plugins --check`.

- A sub-agent submits `master.py q-request --title T --text QUESTION --provider P --from JOB [--model M] [--option X ...] [--default a]`. The request is recorded in shared plugin state and posted to the master inbox. The agent does not call the master-only `q-add`.
- The master reviews requests with `master.py q-requests`, then promotes one with `master.py q-promote QREQ-ID` or records a dismissal reason with `master.py q-dismiss QREQ-ID --reason TEXT`. Promotion creates the numbered question through `api.ask`; the request stays linked to the resulting Q number. Promotion and dismissal require a verified master; explicit labels alone cannot authorize a write.
- `master.py improvements add|list|next|show|comment|start|done|block|reopen|task|queue` maintains an append-only ledger at `docs/master-improvement-ledger.jsonl`. Add records include provider, readable provider label, master session, model, fence token, identity-verification state, kind, priority, detailed context, evidence and recommendation. Lifecycle events preserve the original note and record the acting master identity.

Only the verified master writes improvement events; sub-agents can still submit question requests. The live dashboard shows creation times and a **Comment** button on each active note. A comment appends a timestamped instruction without changing the status. The equivalent command is `master.py improvements comment MI-0001 --text "Check the Windows build"`.

Record fixes as bug notes with evidence and the linked task; related defects can be grouped. When the master is idle, `master.py improvements queue` creates numbered tasks for actionable unlinked notes, oldest first. Each task includes details, recommendations and existing comments. Repeating the command skips linked notes; blocked notes wait until reopened. Pick up the resulting tasks with `master.py t-list` and record the outcome. The queue never executes comment text as a shell command.

## 15. Host telemetry

Copy `examples/plugins/host_telemetry.py` into `session-master-kit/plugins/` and run `python3 -I session-master-kit/master.py plugins --check`. Use `master.py host-telemetry record` for a manual sample or `master.py host-telemetry --json --limit 20` for a timeline. Claims record the fence. Start, resume, end and post-tool observations depend on host hooks. Silence cannot establish a crash or authorize takeover.

The plugin hashes exposed identities. It stores no prompts, code or process arguments. On each write it trims the project SQLite history to 30 days and 1,000 events. Post-tool events are limited to one per minute per identity. On Linux and macOS, opt in with `SESSION_MASTER_HEALTH_SAMPLES=1` for lifetime CPU percentage and resident bytes when the host supplies a process ID.

## 16. Search index keeper

Copy `examples/plugins/rag_index.py` into `session-master-kit/plugins/` and enable it in the configuration: `"plugins": {"rag_index": {"enabled": true, "every": 10}}`. The plugin runs `index-watch.py start --every N` on `claim`, at session start and on every prompt (a no-op while the watcher runs; errors are swallowed) so the code and docs search indexes are refreshed in the background every N seconds. It adds no context text. Stop for good: `"enabled": false`, then `python3 -I session-master-kit/index-watch.py stop`. Status: `index-watch.py status`.

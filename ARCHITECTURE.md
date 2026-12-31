# Architecture

Keywords: modules, layers, smk package, state files, ledger, code layout

Session Master Kit runs on Python 3.12+ with the standard library on macOS, Linux and Windows.
Commands and hooks share files and can run without a server. The [dashboard](DASHBOARD-API.md) is optional.

This page describes the code layout for contributors. To install and use the kit, start with [INSTRUCTIONS.md](INSTRUCTIONS.md).
To extend a project without changing kit code, see [PLUGINS.md](PLUGINS.md).

## Repository

Install [session-master-kit/](session-master-kit/) into a project with [`master.py install PROJECT`](INSTRUCTIONS.md#install-into-a-project).
The checkout also contains [examples](examples/), [benchmarks](benchmark/), the [smoke](tests/smoke/),
[default](tests/default/) and [integration](tests/integration/) test packs, and [kit checkout commands](INSTRUCTIONS.md#kit-checkout-commands).

## The kit folder

Paths below are relative to `session-master-kit/`. [`kit_loader.py`](session-master-kit/kit_loader.py) makes
`smk` importable under `python3 -I` and caches compiled code in the kit's [side folder](INSTRUCTIONS.md#side-files), outside the project.

| Path | Purpose |
|---|---|
| `master.py` | Master commands and hooks |
| `kit_cli.py` | Helper for the task, dashboard and update scripts in the checkout |
| `dashboard.py`, `assets/v2/` | HTTP server entry point and browser assets |
| `code-search.py`, `doc-search.py`, `index-watch.py` | Index queries and background indexing |
| `providers/`, `templates/` | Provider compatibility entries and templates for hooks, rules, briefs and handover |
| `plugins/`, `briefs/`, `session-master-config.json` | Upgrades preserve project files except the enabled `plugins/task_progress.py` at its standard path. The installer replaces differing copies, including local edits, and keeps no backup after success |

## Layers

The [import test](tests/default/test-kit-imports.py) assigns every kit module a level.
Top-level names remain available to scripts, hooks and plugins. Most use `smk.base.entry` to load the implementation.
The master and ledger facades and scripts that need the original module globals run package code in the starter's namespace.
This preserves injected values, assignments and the path of the calling script. The installer copies the package first.
`kit_loader.py` boots the package, `git_guard.py` is copied alone and `quotes-check.py` also runs without a kit.
Provider adapters and the registry live together in `smk/providers/`. Utilities in `tools/` use the CLI layer and their bundled plugins use the plugin host layer.

| Level | Packages under [`smk/`](session-master-kit/smk/) | Responsibilities |
|---|---|---|
| 10 | `cli` | Command dispatch and help |
| 9 | `hooks`, `dashboard` | Hook handlers and HTTP service |
| 8 | `install` | Setup, migration, self-test and recovery |
| 7.5 | `gate`, `pluginhost` | Read-only command service, plugin loading and compatibility |
| 7 | `upkeep`, `jobqueue` | Maintenance, archiving, recurring tasks, machine and agent start queues |
| 6 | `agents` | Agent registry, briefs, launch and results |
| 5 | `copies`, `usage`, `search` | Copy and merge, reports and quotas, indexes and helper model |
| 4 | `session` | `agent_asks`, Project context, master lock, leases, inbox, file locks and handover |
| 3 | `ledger` | Task and question events, replay, views, history and token totals |
| 2 | `providers`, `readers` | Provider registry and shared services, language and data readers |
| 1 | `project` | Folder selection, JSON5 configuration, project registry, stored project names, settings per project and `Project` record |
| 0 | `base` | Platform operations, safe file writes, timestamps, command errors, module loading and callbacks |

Modules import from their own package or a lower layer. The import test checks syntax trees and the module inventory below.
It resolves legacy file targets to their layers and checks named host lookups against the registered callbacks.
Existing upward and sideways dependencies are listed by caller and target in the test.
Commands and hooks import optional dependencies at the point of use. `smk.base.binding.for_master` shares
the imported module with callers of the original master API. A replaced loader or another master in the same
process retains its own instance. `smk.ledger.access.current` binds the host before reading ledger settings.

Entry files register callbacks for work that requires a higher layer. `smk/cli/master_entry.py` registers plugin callbacks
with `smk.base.signals`. `smk/ledger/legacy.py` registers a resolver with `smk.ledger.host` for access to the active project's
settings, locks and events.

`smk.base.timefmt` handles local registry timestamps and UTC session statistics. An explicit offset takes precedence.
Library code raises `smk.base.errors.KitError` with a numeric status and an optional diagnostic.
The CLI and entry scripts print the diagnostic when present and exit with that status.

<details>
<summary>Module inventory</summary>

`smk/` and each package below contain `__init__.py`. The table lists the other Python files without the `.py` suffix.

| Package | Modules |
|---|---|
| `agents` | `agent_context`, `agent_messages`, `agent_run`, `brief_files`, `briefs`, `chain`, `closing`, `demos`, `devices`, `external`, `hard_rules`, `hints`, `job_results`, `job_temps`, `launch`, `listening`, `mailbox`, `native`, `overview`, `prompt_order`, `registry`, `results`, `review_run`, `reviewers`, `state`, `status_files`, `test_changes`, `unregistered`, `workdirs`, `workflows` |
| `base` | `binding`, `bounds`, `choices`, `entry`, `errors`, `facts_cache`, `flat`, `identity`, `local_rows`, `once`, `platform_compat`, `platform_optimise`, `reuse`, `sandbox`, `search_ops`, `side_files`, `signals`, `state_files`, `task_waits`, `timefmt`, `tree_changes`, `versions` |
| `cli` | `agent_commands`, `build_stale`, `checks`, `claim`, `compact`, `context_tune`, `daily_check`, `finish`, `helptext`, `item_commands`, `kit_cli`, `kit_commands`, `mail_commands`, `main`, `master_entry`, `options`, `queue_waiter`, `session_commands`, `session_procs`, `status`, `table`, `text_guard`, `todo_open` |
| `copies` | `copies`, `job_patch`, `joining`, `merge`, `merge_memory`, `patches` |
| `dashboard` | `actions_add`, `actions_core`, `actions_questions`, `actions_tasks`, `api_actions`, `api_core`, `api_panels`, `api_reads`, `api_routes`, `api_views`, `backup_notice`, `command_apply`, `embedding_queue`, `embedding_sources`, `forward`, `hook_api`, `hook_apply`, `hook_notice`, `kit_update`, `machine`, `metrics_hourly`, `metrics_output`, `metrics_runs`, `metrics_sqlite`, `metrics_sqlite_paths`, `metrics_usage_rows`, `metrics_windows`, `names`, `ownership`, `panel_clock`, `projects_panel`, `provider_limits`, `question_search`, `queue_api`, `questions`, `receipts`, `render`, `restart`, `review_allowance`, `revision`, `server`, `server_v3`, `service`, `settings`, `shared`, `snapshot`, `snapshot_cache`, `snapshot_live`, `snapshot_parts`, `task_dialog`, `task_tokens`, `tasks`, `tool_notice` |
| `gate` | `people`, `search`, `serve`, `shield` |
| `hooks` | `after_tool`, `agent`, `agent_brief`, `before_tool`, `codex_patch`, `common`, `context_cap`, `edit_paths`, `end_by_name`, `entry`, `events`, `hook_client`, `main_context`, `precompact_guard`, `prompt`, `reread_guard`, `served`, `session_start`, `statusline`, `stop`, `syntax_check`, `write_gate` |
| `install` | `favicon`, `install_check`, `installer`, `kit_files`, `ledger_upgrade`, `master_hooks`, `retired`, `scaffold` |
| `jobqueue` | `agent`, `agent_care`, `agent_job`, `cli`, `estimate`, `machine_runs`, `metrics`, `plan`, `queue_text`, `sampler`, `service`, `starts`, `store`, `waiters` |
| `ledger` | `access`, `api`, `append`, `archive`, `busy`, `chat`, `database`, `entries`, `field_cmds`, `format`, `history`, `host`, `imports`, `item_facts`, `items`, `legacy`, `merge`, `merge_view`, `notices`, `outcomes`, `places`, `progress`, `project_history`, `project_lines`, `query_views`, `question_cmds`, `question_paths`, `question_pictures`, `question_review`, `question_topics`, `question_wire`, `records`, `replay`, `revisions`, `script_actions`, `seen`, `similar`, `stats`, `statuses`, `store`, `task_cmds`, `task_trace`, `timing`, `token_sums`, `topic_files`, `views`, `wire` |
| `pluginhost` | `drift`, `facade`, `loader`, `names` |
| `project` | `agent_env`, `config`, `folders`, `names`, `record`, `registry`, `settings` |
| `providers` | `aider`, `base`, `claude`, `cline`, `compact_advice`, `compat`, `copilot`, `cursor`, `detection`, `discovery`, `environment`, `facade`, `files`, `gemini`, `gpt`, `kimi`, `kiro`, `limits`, `models`, `ollama`, `opencode`, `protocol`, `registry`, `transcripts`, `view`, `windsurf` |
| `readers` | `base`, `c`, `cfamily`, `cmake`, `cmdfile`, `cpp`, `csharp`, `css`, `dart`, `data`, `declared`, `docker`, `elixir`, `generic`, `go`, `gradle`, `graphql`, `groovy`, `haskell`, `htmltags`, `java`, `java_receivers`, `javascript`, `jsondata`, `kotlin`, `line`, `lua`, `make`, `mapping`, `markdown`, `markup`, `perl`, `php`, `plain`, `powershell`, `props`, `protobuf`, `python`, `python_receivers`, `r`, `ruby`, `rust`, `scala`, `scan`, `shell`, `sql`, `swift`, `syntax`, `terraform`, `typescript`, `yaml` |
| `search` | `calls`, `catalog`, `code_search`, `copy_index`, `data_index`, `doc_consolidate`, `doc_exclusions`, `doc_hybrid`, `doc_keywords`, `doc_search`, `file_words`, `grep_hint`, `grep_words`, `helper_llm`, `ignored`, `index_use`, `index_watch`, `ledger_turns`, `log_config`, `log_index`, `log_readers`, `log_search`, `log_words`, `method_tree`, `moved`, `paths`, `places`, `queries`, `rg_ignore`, `scan_pool`, `smk_scan_worker`, `vector_share`, `walked` |
| `session` | `agent_asks`, `agent_commands`, `batching`, `chats`, `detach`, `disk_guard`, `docs_first`, `file_locks`, `git_commit`, `git_gate`, `git_repos`, `guarded`, `handover`, `home`, `hook_calls`, `identity`, `inbox`, `keepawake`, `leases`, `listener`, `locking`, `master_lock`, `moot`, `note_check`, `observations`, `processes`, `running`, `script_runs`, `self_compact`, `server_client`, `server_guard`, `services`, `shared_queue`, `shell_commands`, `tier_notice`, `work_zone`, `write_places` |
| `upkeep` | `agent_completion`, `archiver`, `backup_index`, `batch`, `batch_check`, `batch_fit`, `batch_review`, `batch_run`, `disk_use`, `doc_consolidate`, `facts`, `feedback_ledger`, `findings`, `handover_render`, `ignored_values`, `job_done`, `maintenance`, `maintenance_files`, `maintenance_indexes`, `next_version`, `nudges`, `perf`, `query`, `question_topics`, `recurring_nudges`, `side_cleanup`, `system_optimisations` |
| `usage` | `agent_metadata`, `cache_ttl`, `context_tuning`, `model_feedback`, `model_quality`, `provider_quota`, `provider_self_test`, `reporting`, `run_history`, `session_roles`, `session_stats` |

</details>

## How a command runs

1. Running `master.py t-add --title "Review" "Check the draft"` installs the loader. During CLI startup, `smk.session.home` loads the provider registry and calls `smk.project.build(KIT_DIR)`.
2. `smk.cli.main` looks up the built-in command in [`table.py`](session-master-kit/smk/cli/table.py). Each row names the handler, usage, help and options. Plugins register commands separately in `smk.pluginhost.loader.PLUGIN_CMDS`. Built-in names are reserved.
3. `smk.cli.item_commands.cmd_t_add` calls `smk.ledger.task_cmds.t_add` through `smk.ledger.access`. In ledger mode, `smk.ledger.append` assigns the task ID under lock and atomically replaces the ledger with the new event included. The handler then refreshes the task view.

## Process ownership

`smk.session.identity` reads fresh process start tokens through `smk.base.platform_compat`.
The index watcher serializes transitions on its state lock. Dashboard parents hold a single
transition lock across port selection and readiness. Each launched server reports its generation,
process identity, server ID, project and bound port through a private file. Only the lock holder
publishes the accepted record. A retired server compares its generation before cleanup or restart.

`server` and `dashboard` start the server under `smk/session/server_guard.py`: one guard per state folder starts it as its child and again after a crash (at most 3 in a row; a run of 10 minutes resets the count). A server that restarts itself does so as without a guard (the old one serves until the new one is ready); the guard then watches the new one, and a server that replaced one of an earlier version starts its own guard. On macOS and Linux the guard is started through `launchctl` or `systemd-run --user` so that it does not inherit the caller's niceness; on Windows the server gets the high priority class.

## Foreground agent jobs

`smk/agents/agent_run.py` holds a per-job lock across launch and queued follow-ups. `smk/agents/launch.py` resolves task links and kind tiers, checks working-copy paths and quota, and imports earlier session metadata. The launcher writes the run ID and owner under the registry lock before spawning the worker. Later updates must match that run ID. What differs between hosts (default runtime, ground rule lines, settings of a job in an added project's folder, files of an earlier launcher, quota refusals) is asked of the provider object; the launcher compares no provider names.

`smk/agents/state.py` resolves a registry attempt for the CLI, dashboard, watchdog and task loop. The worker PID and start time identify execution. The owner and launcher identify responsibility. `smk/session/observations.py` maintains short-lived heartbeat and wait files keyed by job and run ID. The leased task loop writes a fenced verification snapshot in the task progress plugin's state folder. Readers never refresh the stamp.

`smk/providers/base.py` defines the foreground provider contract. Adapters declare the startup protocol, session key and output files, resolve the executable and sandbox, and build the launch and resume arguments. `smk/providers/gpt.py` reads the Codex startup header and command log. `smk/providers/gemini.py` validates each JSON response, checks conversation identity and combines usage across attempts. Both use the process group operations in `smk/base/platform_compat.py`. A monotonic deadline covers worker startup and execution, including automatic continuations.

The launcher stages the exit record in the registry before appending it to history. Recovery checks the run ID before retrying an interrupted append. Each invocation appends one row to `agent-runs.jsonl` under the registry lock. With the record, `smk/agents/test_changes.py` warns when a `*.patch` of the run deletes an existing test or takes assert lines or test cases out of it and no brief of the job (`brief*.md`, `brief_path`) names it. A queued follow-up receives a new run ID and keeps the session ID. After the queue drains, the launcher releases its claim and passes successful final records to `smk/agents/results.py`. This path leaves the work folder available for inspection and resume.

## Context overrun: coding and reviews

A coding agent keeps its state in files (brief, changed code, tests), so its successor reads them and goes on. A reviewer's state, what it has read and compared, exists only in its context: a summary drops the detail that later comparisons need, and nothing shows the loss. So:

- Review limit (role `review`, default `max`) and bounds of a joint review (changes, KB of diff, files).
- `smk/agents/review_run.py`: no pass after a compaction or an end at the limit (`Provider.review_overrun`, unknown is not clean); a joint review is queued again in two parts.
- Faults go to `faults.md` as found; it outlives the context.
- One trial, two runs per case, window and brief changed together: of 10 planted faults that need wider context, runs that were compacted once found 4 and 4, runs with the larger window 7 and 7.

## Providers and hooks

`kit_loader.providers(KIT_DIR)` loads `providers/__init__.py` once per kit folder per process.
This entry exposes the registry in `smk/providers/`. Each adapter imports `Provider` from `.base`
and uses `self.P` to access shared helpers. Imports of `providers.<id>` and `smk.providers.<id>`
share a module. The registry still runs files at `providers/<id>.py` for older extensions.
A second kit folder uses relative imports in its own provider package.
The adapter files in `smk/providers/` are `aider.py`, `claude.py`, `cline.py`, `copilot.py`, `cursor.py`, `gemini.py`,
`gpt.py`, `kimi.py`, `kiro.py`, `ollama.py`, `opencode.py` and `windsurf.py`.

For hook commands without extra arguments, `master.py` uses its `HOOKS` map and a short lock timeout.
Handlers fail open on internal exceptions. The `hook` handler retries during installation and can still deny a tool request.
The optional `*-hook.py` scripts and `statusline.py` delegate to `smk/hooks/`.

The `hook` handler reads a shell command once, with `smk/session/shell_commands.py`: every simple command with its words, redirects and folder,
also those inside other texts. `write_places.shell_writes()` turns them into the paths that are written, and `smk/hooks/end_by_name.py` looks for
processes ended by name. New commands that write files belong into `write_places.py`, whose lists every guard uses.

`smk/providers/protocol.py` normalizes hook session IDs before provider-specific tool fields. The first populated key in
`session_id`, `codex_session_id`, `sessionId`, `conversationId`, `conversation_id`, `trajectory_id` supplies `session_id`.
Command auditing uses the same lookup. Hooks can use the canonical key for session-scoped state; provider fields are retained.

`smk/hooks/entry.py` records unexpected failures in `<state_dir>/hook-errors.log`. Each line contains only
the UTC time, hook name and exception type. The log starts over when the next entry would exceed 64 KiB.
If the lock is busy or the log is unwritable, the hook skips the entry without waiting for the lock.

## Dashboard

In `smk/dashboard/`, `server.py` serves HTTP and [`api_routes.py`](session-master-kit/smk/dashboard/api_routes.py)
routes v2 requests to handlers in `api_reads.py`, `api_actions.py` and related modules. Snapshots combine cached data with live updates.
Actions can run master commands such as `t-pause` or call [`smk.ledger.api`](session-master-kit/smk/ledger/api.py)
in a child process. `names.py` and `forward.py` map names from `dashboard.py`, `dashboard_metrics.py`,
`dashboard_render.py` and `dashboard_api_v2.py` to their implementations.

`smk/agents/native.py` matches native children for the dashboard and periodic task verification using the provider method `native_agent_jobs(project_dir, now=None)`.

`smk/agents/workflows.py` follows the workflow runs of the master session from their transcript folder (provider methods `workflow_dir`, `workflow_usage` and `session_alive` hold what belongs to the host), reads each file from where it stopped, and books the tokens of ended runs.
The Codex, Claude Code and Antigravity adapters read recent transcripts and logs to report each child's identity and state.
Other providers return `None`. Discovery leaves the registry, scheduling and worker capacity unchanged. The
[REST API](DASHBOARD-API.md) describes the matching rules and read limits.

The dashboard process is also the SMK server: [`server_v3.py`](session-master-kit/smk/dashboard/server_v3.py) serves `/api/v3`
(key in `<state>/server.key`) and runs forwarded `master.py` write commands one at a time as children (`SMK_SERVER_CHILD=1`,
request id in `SMK_REQUEST_ID`, stamped into every event). [`smk.session.server_client`](session-master-kit/smk/session/server_client.py)
is the client side: `enabled()` picks the write commands, `forward()` sends them, and an unreachable server queues the request in
`<state>/server-waiting/`, which the server takes in at its next start. Readers use the ledger database read-only.

Hooks are clients of the same server. The host settings call `hook.sh NAME` (or `hook.cmd NAME`); the launcher posts the
input and environment to `/api/v3/hook` with curl, using `<state>/server.curl` (first line `# pid N`, then the URL and key header).
[`smk/dashboard/hook_api.py`](session-master-kit/smk/dashboard/hook_api.py) keeps one hook process
(`master.py hook-server FD`, [`smk/hooks/served.py`](session-master-kit/smk/hooks/served.py)) that has the hook modules loaded and
forks one child per call over a Unix socket pair (Windows: one child process per call). The server keeps its copy of the child's end until the hook process has said that the socket arrived, has ended, or one second has passed (counted in the 4.5 seconds that a call has until the child's first message): macOS can shut down the receiving side of a socket that its sender closes while it is still on the way. The hook process records the environment
variables that its modules read while they are imported, such as the selected project. A caller with other values gets a hook process
started with those values (at most 6 are kept), so no call runs with the values of the server or of another caller. The same holds
for the project folders: when a configured folder is a link that now leads elsewhere, the hook process that resolved it before ends. Results are
kept 300 s per request id, input hash and project, so a retried call runs once. The environment travels as zero-terminated entries, so
a value of several lines stays one value; a call without a readable environment is refused and never runs with the server's own.
The hook process is started in the zone `UTC0` and each child takes its caller's zone: on macOS a process that had loaded a zone file
would leave its forked children reading that file again at every local time conversion.
[`hook_client.py`](session-master-kit/hook_client.py) runs [the fallback client](session-master-kit/smk/hooks/hook_client.py) when curl or the
server is missing: it starts the server, retries, then runs guards here, queues record-keeping hooks in the waiting folder and
answers nothing for the rest. `HOOKS`, `GUARDS` and `QUEUED` in [`smk/session/hook_calls.py`](session-master-kit/smk/session/hook_calls.py) are the one table of hook names.

## State

The [state folder](INSTRUCTIONS.md#project-and-state-folder) defaults to `~/.cache/claude-master/<project folder name>/`.
It holds the master lock, inbox and agent registry. A new claim advances the fencing token used to reject stale writes.
The [ledger](INSTRUCTIONS.md#ledger) defaults to `docs/ledger.jsonl` in the project (a first install [puts it below `docs/tasks/`](INSTRUCTIONS.md#ledger)). Each accepted command writes one ordered JSON object.
`put` contains the complete replacement values of the records that changed. For example, an answer updates the question summary
and adds a turn. A handling receipt names that turn. Task dependencies, progress and run measurements have independent keys.

Line version 3 uses `schema: 1` on each replacement. The reader preserves version 2 values. A task and its initial
`T7/body` share a revision. Subsequent revisions reuse the body until the text changes. Dependencies are typed objects.
The cache and snapshots retain the raw values and their revision numbers. Views join task text, restore omitted null
progress fields and derive identifiers from keys. A prompt reference such as `Q8/1@10` identifies a turn and its last
replacement revision. A chosen ID belongs to that version. Attachments and scripts use SHA-256 digests.
Unknown versions block writes. Stop all older processes before updating because the SQLite format number stays unchanged.

Writers validate permissions and current revisions under the project lock before appending to the active file. At 4 MiB the next
writer seals the segment in `ledger.jsonl.history/` and verifies a snapshot before starting the next segment. Keep this folder
with the ledger. The reader loads the latest verified snapshot, then replays the remaining lines. Missing or invalid snapshots
can be rebuilt from the ordered JSONL segments. Older question turns stay out of the snapshot; a `.past` file beside it holds them,
bound to the snapshot by checksum, and otherwise they are read from the sealed segments when first needed. Readers in one process
share one restore while the ledger files are unchanged; a writer restores afresh under the lock and publishes from that restore.
Archiving a closed item changes its visibility without removing its history.

`smk/ledger/database.py` keeps a SQLite index of the project ledger in `.smk/db/` of the home (`<hash>.sqlite`; `ledger-store/` of the state folder when that cannot be used). The text
ledger is the truth and the index can be rebuilt from it at any time. Only the table `claims` (file claims, `session/file_locks.py`)
exists nowhere else: a rebuild carries it over, deleting the file by hand drops the claims. A writer appends the line to the active file and flushes it to
disk, then commits the event and its state to the database, then returns. Readers leave out a last line without a line end that is
no whole revision (an append in progress); after a crash the next writer moves such a line to `<database>.cut-TIME`. Events the
database lacks are imported by the next writer and replayed in memory by readers. A missing, unreadable, older or other-schema
database is rebuilt from the file by the next writer. When the file lacks or changed an event the database holds, commands stop and
name the event; a last saved event cut short on disk is completed from the database. The database uses the rollback journal, so
read commands and dry runs create, rebuild or change nothing.
A process keeps the last state it read. A newer one is that state plus the events saved since; the whole database is read again after a
rebuild (`meta.build`), a seal, another last event, events that were only in the file, or a changed old question turn. A writer's
(`fresh`) state is a copy of it that takes each value when it is first read; a process that keeps no state reads one for the writer.

`smk/ledger/project_history.py` keeps a copy of the history in every project folder (`tooling.project_history`, default off). It is
called by `revisions.publish` after the ledger and the database are saved, under the same lock. Each copy gets the lines of its own
project: whole ledger lines, the own part of a revision of several projects, and a note when an entry moves to another project. The
mark `<hash>.copies.json` beside the database holds the last copied revision and the stat of every file; while it fits, a write only
appends, otherwise all copies are compared with the ledger and missing lines are added. A copy with a line that the ledger does
not explain or that never belonged to its project is reported and left alone. The copies are never read as a source, except by
`ledger-copies --restore`. What the lines of a copy mean is in `project_lines.py`. With the same setting
`smk/ledger/views.py` writes the task and question lists once per project (`_split`, `_write_added`). `smk/ledger/places.py` answers
where a list of the home is (`q_path`, `t_path`, `import_list`) and whether a missing ledger must be restored first (`lost_ledger`);
`smk/project/folders.py` `list_places` gives the place in any project.

Facts (`smk/upkeep/facts.py`): the task loop (`smk/upkeep/maintenance.py`) collects them from the files of the state folder and writes each as a revision `op: fact` with `revisions.publish`. What the ledger holds is read from the ledger. A fact is known by its source (`_ident`), never by a digest of its text; `facts-seen.json` holds those names and the places the sources are read to. `state-rebuild` writes the files back.

## Where to add things

| Extension | Implementation |
|---|---|
| [Provider](INSTRUCTIONS.md#how-to-add-a-provider) | Add `smk/providers/<id>.py` and register the ID in `PROVIDERS` in [`registry.py`](session-master-kit/smk/providers/registry.py) |
| [Built-in reader](INSTRUCTIONS.md#how-to-add-a-reader) | Add a module in `smk/readers/` and its instance to `READERS` in [`__init__.py`](session-master-kit/smk/readers/__init__.py) |
| Built-in command | Add a handler, a row in `smk/cli/table.py` and help in `smk/cli/helptext.py` |
| Hook behavior | Edit the event handler in `smk/hooks/` |
| Project-specific behavior | Register a [plugin](PLUGINS.md) through `PluginAPI` |
| Platform support | Add operations to [`smk/base/platform_compat.py`](session-master-kit/smk/base/platform_compat.py) |

## Compatibility

Keep existing entry paths in scripts and hook settings. `smk/` is internal. `smk.base.entry` loads moved modules for
files such as `archiver.py` and `index-watch.py`. For 11.9 plugins,
`smk.pluginhost.facade` forwards legacy `master.py` names. [`plugins --check`](PLUGINS.md#8-installing-a-newer-kit-with-plugins)
reports legacy and unknown names.

`installer.py` delegates to `smk.install.installer`. Updates copy the package before the loader and write `VERSION` last.
The installer compares retired files with [release hashes](session-master-kit/smk/install/retired.py), temporarily saves matching files
for [automatic recovery](INSTRUCTIONS.md#self-test-and-recovery) and reports local edits.

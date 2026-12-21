# Architecture

Session Master Kit runs on Python 3.8+ with the standard library on macOS, Linux and Windows.
Commands and hooks share files and can run without a server. The [dashboard](DASHBOARD-API.md) and
[search server](INSTRUCTIONS.md#mcp-server) are optional.

This page describes the code layout for contributors. To install and use the kit, start with [INSTRUCTIONS.md](INSTRUCTIONS.md).
To extend a project without changing kit code, see [PLUGINS.md](PLUGINS.md).

## Repository

Install [session-master-kit/](session-master-kit/) into a project with [`master.py install PROJECT`](INSTRUCTIONS.md#install-into-a-project).
The checkout also contains [examples](examples/), [benchmarks](benchmark/), the [smoke](tests/smoke/),
[default](tests/default/) and [integration](tests/integration/) test packs, and [command shortcuts](INSTRUCTIONS.md#root-folder-scripts).

## The kit folder

Paths below are relative to `session-master-kit/`. [`kit_loader.py`](session-master-kit/kit_loader.py) makes
`smk` importable under `python3 -I` and caches compiled code in `.state/pycache/`.

| Path | Purpose |
|---|---|
| `master.py` | Master commands and hooks |
| `kit_cli.py` | Helper for the task, dashboard and update scripts in the checkout |
| `dashboard.py`, `assets/v2/` | HTTP server entry point and browser assets |
| `code-search.py`, `doc-search.py`, `index-watch.py`, `search-mcp.py` | Index queries, background indexing and MCP |
| `providers/`, `templates/` | Provider implementations and templates for hooks, rules, briefs and handover |
| `plugins/`, `briefs/`, `session-master-config.json` | Upgrades preserve project files except the enabled `plugins/task_progress.py` at its standard path. The installer replaces differing copies, including local edits, and keeps no backup after success |

## Layers

The [import test](tests/default/test-kit-imports.py) assigns each package a level.

| Level | Packages under [`smk/`](session-master-kit/smk/) | Responsibilities |
|---|---|---|
| 7 | `cli`, `hooks`, `dashboard`, `install` | Command dispatch and help, hook handlers, HTTP service, setup, migration, self-test and recovery |
| 6 | `upkeep`, `pluginhost` | Maintenance, archiving, recurring tasks, plugin loading and compatibility |
| 5 | `agents`, `copies`, `usage`, `search`, `workers` | Agent registry and briefs, copy and merge, reports and quotas, indexes and helper model, test worker supervision |
| 4 | `session` | Project context, master lock, leases, inbox, file locks and handover |
| 3 | `ledger` | Task and question events, replay, views, history and token totals |
| 2 | `providers`, `readers` | Provider registry and shared services, language and data readers |
| 1 | `project` | Folder selection, JSON5 configuration, project registry and `Project` record |
| 0 | `base` | Platform operations, safe file writes, timestamps, command errors, module loading and callbacks |

Modules import from their own package or a lower layer. The import test checks syntax trees and the module inventory below.
Named service calls through the compatibility loader can cross package boundaries at the same level. The test resolves
legacy file targets to their layers and checks named host lookups against the registered callback dependencies.

Entry files register callbacks for work that requires a higher layer. `master.py` registers plugin callbacks
with `smk.base.signals`. `ledger.py` registers a resolver with `smk.ledger.host` for access to the active project's
settings, locks and events.

`smk.base.timefmt` handles local registry timestamps and UTC session statistics. An explicit offset takes precedence.
Library code raises `smk.base.errors.KitError` with a numeric status and an optional diagnostic.
The CLI and entry scripts print the diagnostic when present and exit with that status.

<details>
<summary>Module inventory</summary>

`smk/` and each package below contain `__init__.py`. The table lists the other Python files without the `.py` suffix.

| Package | Modules |
|---|---|
| `agents` | `briefs`, `closing`, `demos`, `devices`, `external`, `hints`, `launch`, `native`, `overview`, `registry`, `results`, `state`, `status_files`, `unregistered`, `workdirs` |
| `base` | `entry`, `errors`, `flat`, `platform_compat`, `signals`, `state_files`, `task_waits`, `timefmt` |
| `cli` | `agent_commands`, `checks`, `claim`, `compact`, `context_tune`, `helptext`, `item_commands`, `kit_commands`, `main`, `options`, `session_commands`, `status`, `table` |
| `copies` | `copies`, `merge`, `patches` |
| `dashboard` | `actions_add`, `actions_core`, `actions_questions`, `actions_tasks`, `api_actions`, `api_core`, `api_panels`, `api_reads`, `api_routes`, `api_views`, `doc_benchmark`, `embedding_queue`, `embedding_sources`, `forward`, `index`, `kit_update`, `machine`, `metrics_hourly`, `metrics_output`, `metrics_runs`, `metrics_sqlite`, `metrics_usage_rows`, `metrics_windows`, `names`, `ownership`, `provider_limits`, `question_search`, `questions`, `render`, `restart`, `server`, `service`, `settings`, `shared`, `snapshot`, `snapshot_cache`, `snapshot_live`, `snapshot_parts`, `task_dialog`, `task_tokens`, `tasks` |
| `hooks` | `after_tool`, `agent`, `agent_brief`, `before_tool`, `codex_patch`, `common`, `context_cap`, `entry`, `events`, `main_context`, `prompt`, `reread_guard`, `session_start`, `statusline`, `stop`, `write_gate` |
| `install` | `favicon`, `install_check`, `installer`, `ledger_upgrade`, `master_hooks`, `retired` |
| `ledger` | `api`, `append`, `archive`, `chat`, `entries`, `fact_cache`, `field_cmds`, `format`, `history`, `host`, `imports`, `item_facts`, `places`, `progress`, `question_cmds`, `records`, `replay`, `revisions`, `stats`, `store`, `task_cmds`, `timing`, `token_sums`, `views` |
| `pluginhost` | `drift`, `facade`, `loader`, `names` |
| `project` | `config`, `folders`, `record`, `registry` |
| `providers` | `compact_advice`, `detection`, `discovery`, `environment`, `facade`, `files`, `limits`, `models`, `protocol`, `registry`, `transcripts`, `view` |
| `readers` | `base`, `c`, `cfamily`, `cmake`, `cmdfile`, `cpp`, `csharp`, `css`, `dart`, `data`, `declared`, `docker`, `elixir`, `generic`, `go`, `gradle`, `graphql`, `groovy`, `haskell`, `htmltags`, `java`, `javascript`, `jsondata`, `kotlin`, `line`, `lua`, `make`, `mapping`, `markdown`, `markup`, `perl`, `php`, `plain`, `powershell`, `props`, `protobuf`, `python`, `r`, `ruby`, `rust`, `scala`, `scan`, `shell`, `sql`, `swift`, `syntax`, `terraform`, `typescript`, `yaml` |
| `search` | `catalog`, `code_search`, `data_index`, `doc_consolidate`, `doc_exclusions`, `doc_feedback`, `doc_hybrid`, `doc_search`, `helper_llm`, `index_use`, `index_watch`, `paths`, `queries`, `search_mcp` |
| `session` | `file_locks`, `git_gate`, `guarded`, `handover`, `home`, `identity`, `inbox`, `keepawake`, `leases`, `locking`, `master_lock`, `observations`, `processes`, `running`, `services`, `tier_notice` |
| `upkeep` | `agent_completion`, `archiver`, `artifacts`, `doc_consolidate`, `maintenance`, `maintenance_files`, `maintenance_indexes`, `nudges`, `recurring_nudges`, `work_sweep` |
| `usage` | `command_audit`, `context_tuning`, `model_feedback`, `model_quality`, `provider_quota`, `reporting`, `session_stats` |
| `workers` | `cli`, `controller`, `records`, `runner` |

</details>

## How a command runs

1. Running `master.py t-add --title "Review" "Check the draft"` installs the loader. During CLI startup, `smk.session.home` loads the provider registry and calls `smk.project.build(KIT_DIR)`.
2. `smk.cli.main` looks up the built-in command in [`table.py`](session-master-kit/smk/cli/table.py). Each row names the handler, usage, help and options. Plugins register commands separately in `smk.pluginhost.loader.PLUGIN_CMDS`. Built-in names are reserved.
3. `smk.cli.item_commands.cmd_t_add` calls `smk.ledger.task_cmds.t_add` through `ledger.py`. In ledger mode, `smk.ledger.append` assigns the task ID under lock and atomically replaces the ledger with the new event included. The handler then refreshes the task view.

## Process ownership

`smk.session.identity` reads fresh process start tokens through `smk.base.platform_compat`.
The index watcher serializes transitions on its state lock. Dashboard parents hold a single
transition lock across port selection and readiness. Each launched server reports its generation,
process identity, server ID, project and bound port through a private file. Only the lock holder
publishes the accepted record. A retired server compares its generation before cleanup or restart.

## Foreground agent jobs

`agent_run.py` holds a per-job lock across launch and queued follow-ups. `smk/agents/launch.py` resolves task links and kind tiers, checks working-copy paths and quota, and imports earlier session metadata. The launcher writes the run ID and owner under the registry lock before spawning the worker. Later updates must match that run ID.

`smk/agents/state.py` resolves a registry attempt for the CLI, dashboard, watchdog and task loop. The worker PID and start time identify execution. The owner and launcher identify responsibility. `smk/session/observations.py` maintains short-lived heartbeat and wait files keyed by job and run ID. The leased task loop writes a fenced verification snapshot in the task progress plugin's state folder. Readers never refresh the stamp.

`providers/base.py` defines the foreground provider contract. Adapters declare the startup protocol, session key and output files, resolve the executable and sandbox, and build the launch and resume arguments. `providers/gpt.py` reads the Codex startup header and command log. `providers/gemini.py` validates each JSON response, checks conversation identity and combines usage across attempts. Both use the process group operations in `smk/base/platform_compat.py`. A monotonic deadline covers worker startup and execution, including automatic continuations.

The launcher stages the exit record in the registry before appending it to history. Recovery checks the run ID before retrying an interrupted append. Each invocation appends one row to `agent-runs.jsonl` under the registry lock. A queued follow-up receives a new run ID and keeps the session ID. After the queue drains, the launcher releases its claim and passes successful final records to `smk/agents/results.py`. This path leaves the work folder available for inspection and resume.

## Providers and hooks

`kit_loader.providers(KIT_DIR)` loads `providers/__init__.py` once per kit folder per process.
It exposes the registry from `smk/providers/`. The registry loads `providers/base.py` and each
`providers/<id>.py` by path. Provider instances use `self.P` to access shared helpers.
The adapter files in `providers/` are `aider.py`, `claude.py`, `cline.py`, `copilot.py`, `cursor.py`, `gemini.py`,
`gpt.py`, `kimi.py`, `kiro.py`, `ollama.py`, `opencode.py` and `windsurf.py`.

For hook commands without extra arguments, `master.py` uses its `HOOKS` map and a short lock timeout.
Handlers fail open on internal exceptions. The `hook` handler retries during installation and can still deny a tool request.
The optional `*-hook.py` scripts and `statusline.py` delegate to `smk/hooks/`.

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
`dashboard_render.py`, `dashboard_api_v2.py` and `dashboard_index.py` to their implementations.

`smk/agents/native.py` matches native children for the dashboard and periodic task verification using the provider method `native_agent_jobs(project_dir, now=None)`.
The Codex, Claude Code and Antigravity adapters read recent transcripts and logs to report each child's identity and state.
Other providers return `None`. Discovery leaves the registry, scheduling and worker capacity unchanged. The
[REST API](DASHBOARD-API.md) describes the matching rules and read limits.

Question details and answer submissions share a temporary SQLite cache of facts derived from the ledger.
Each dashboard server creates its own private directory on demand, preferring a RAM-backed `/dev/shm`
and falling back to the system temporary directory. It keeps SQLite's default page cache and removes the
directory at shutdown. The answer writer receives read-only access through stdin. Reuse requires matching
ledger path, active bytes, verified history and latest snapshot. A miss or unavailable cache falls back to
the ledger. Writers still check the current revision under lock before publishing.

## State

The [state folder](INSTRUCTIONS.md#project-and-state-folder) defaults to `~/.cache/claude-master/<project folder name>/`.
It holds the master lock, inbox and agent registry. A new claim advances the fencing token used to reject stale writes.
The [ledger](INSTRUCTIONS.md#ledger) defaults to `docs/ledger.jsonl` in the project. Each accepted command writes one ordered JSON object.
`put` contains the complete replacement values of the records that changed. For example, an answer updates the question summary
and adds a turn. A handling receipt names that turn. Task dependencies, progress and run measurements have independent keys.

Writers validate permissions and current revisions under the project lock before replacing the active file. At 4 MiB the next
writer seals the segment in `ledger.jsonl.history/` and verifies a snapshot before starting the next segment. Keep this folder
with the ledger. The reader loads the latest verified snapshot, then replays the remaining lines. Missing or invalid snapshots
can be rebuilt from the ordered JSONL segments. Older question turns stay out of the snapshot; a `.past` file beside it holds them,
bound to the snapshot by checksum, and otherwise they are read from the sealed segments when first needed. Readers in one process
share one restore while the ledger files are unchanged; a writer restores afresh under the lock and publishes from that restore.
Archiving a closed item changes its visibility without removing its history.

## Where to add things

| Extension | Implementation |
|---|---|
| [Provider](INSTRUCTIONS.md#how-to-add-a-provider) | Add `providers/<id>.py` and register the ID in `PROVIDERS` in [`registry.py`](session-master-kit/smk/providers/registry.py) |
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

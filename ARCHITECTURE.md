# Architecture

Session Master Kit separates the session that decides what to do from the process that saves a change. The **master** owns the work plan. A local server runs selected write commands in order. The **ledger** keeps the history when the session and server both exit.

```text
 Coding host             Local server                     Project
 ┌─────────────┐        ┌──────────────────┐
 │ master.py   │───────►│ command runner   │──┐
 │ host hooks  │───────►│ hook handlers    │  │    ┌─────────────────┐
 └─────────────┘        │                  │  ├───►│ ledger writes   │
 Browser ──────────────►│ dashboard API    │──┘    └────────┬────────┘
                        └──────────────────┘                │
                                             append JSONL → update SQLite
```

The browser can close while work continues. To see what survives a restart, follow a task from the command line to disk.

## How a command runs

In a session that holds the master lock, the request for CSV export in the [README](README.md#how-it-works) might start here.

```sh
python3 -I session-master-kit/master.py t-add --title "CSV export" "Export the current report as CSV"
```

1. **Resolve the command.** [master.py](session-master-kit/master.py) loads the installed package. The [command table](session-master-kit/smk/cli/table.py) maps `t-add` to its handler and defines its usage.
2. **Route the write.** The [client](session-master-kit/smk/session/server_client.py) sends the request to `POST /api/v3/run`. The [server](session-master-kit/smk/dashboard/server_v3.py) runs one forwarded command at a time in a child process. A retry carries the same request ID so the ledger can detect a repeated write.
3. **Allocate a task.** The [task handler](session-master-kit/smk/ledger/task_cmds.py) builds the request. Under the write lock, [append.py](session-master-kit/smk/ledger/append.py) checks ownership and assigns the next task number.
4. **Save and display.** The writer appends a revision to the ledger and flushes it to disk before committing the SQLite transaction. The handler then refreshes the Markdown task list. Edit the task through the CLI or dashboard. A later refresh can replace hand edits to the list.

If the client cannot reach or start the server, it can leave the request in `server-waiting/` in the state folder. A queued request still needs to run. Check the task list after the server restarts before submitting a new request.

## What survives a restart

A fresh installation keeps task and question history in `docs/tasks/ledger.jsonl`. Each line records a revision. When the active file reaches 4 MiB, the next write seals the segment. Keep `ledger.jsonl.history/` with the active file. [Replay](session-master-kit/smk/ledger/revisions.py) can start from a verified snapshot and apply the remaining revisions.

The [SQLite index](session-master-kit/smk/ledger/database.py) holds the current values and the events that produced them. The order of writes determines how recovery works.

- **A process stops after the file flush.** Readers replay missing revisions in memory. The next writer imports them into SQLite.
- **The final line is incomplete.** Readers skip an unfinished revision. If the fragment matches the start of the last committed revision, the writer can complete it from SQLite.
- **A saved revision differs between the two stores.** The kit reports the conflict and stops. Check the named revision before restoring a backup.

Agent file claims live only in SQLite. A normal rebuild preserves them. Deleting the database by hand loses them.

## Session ownership and parallel work

The [master lock](session-master-kit/smk/session/master_lock.py) records the host process ID, its start time and a counter that advances on each claim. The counter lets the kit reject writes from a previous owner. If the kit cannot verify the old process, it leaves the lock in place.

The state folder holds the lock, inbox and agent registry. A successor reads the [handover and inbox](INSTRUCTIONS.md#master-lock-inbox-and-handover) to find pending decisions. The task history supplies the original request and later changes.

A [brief](INSTRUCTIONS.md#briefs) ties a job to its tasks. Agents can edit [separate copies](INSTRUCTIONS.md#parallel-working-copies) in parallel. For a patch handover, the kit records the starting files and checks that applying the patch reproduces the working tree. A changed base or missing patch blocks the handover.

## Dashboard

[dashboard.py](session-master-kit/dashboard.py) serves the browser and the local command service on loopback. The [route table](session-master-kit/smk/dashboard/api_routes.py) maps browser requests under `/api/v2` to panel reads and actions. The [API reference](DASHBOARD-API.md) describes the payloads. A writer process that the server starts ahead of time saves your answers.

Host hooks use `/api/v3/hook`. If the server remains unavailable, the [fallback client](session-master-kit/smk/hooks/hook_client.py) runs guards locally and queues selected recording hooks. A guard needs to answer before the host acts. A usage record can wait.

## Layers

The implementation lives in [smk/](session-master-kit/smk/). Modules generally import within their package or from a lower layer. The [import check](tests/default/test-kit-imports.py) lists exceptions.

| Where to start | Responsibility |
|---|---|
| `cli`, `hooks`, `dashboard` | Translate commands, host events and HTTP requests. |
| `agents`, `jobqueue`, `copies` | Prepare work, schedule jobs and integrate results. |
| `session`, `ledger` | Check ownership and record changes. |
| `providers`, `readers` | Adapt a [coding host](INSTRUCTIONS.md#how-to-add-a-provider) or [file format](INSTRUCTIONS.md#how-to-add-a-reader). |
| `project`, `base` | Resolve settings and paths, lock files and handle platform differences. |

## Compatibility

Scripts and hook settings can keep using the installed entry points. The [plugin compatibility layer](session-master-kit/smk/pluginhost/facade.py) forwards legacy names from `master.py`. Use [plugins](PLUGINS.md) for project rules and commands. Run `master.py plugins --check` to identify references to forwarded or unknown names.

The [installer](session-master-kit/smk/install/installer.py) writes the package before its entry points and updates `VERSION` last. If the default self-test fails, it attempts to restore the previous installation and reports files it could not recover.

<details>
<summary>Module inventory</summary>

`smk/` and each package below contain `__init__.py`. The table lists the other Python files without the `.py` suffix.

| Package | Modules |
|---|---|
| `agents` | `agent_context`, `agent_messages`, `agent_run`, `brief_files`, `briefs`, `chain`, `closing`, `demos`, `devices`, `external`, `hard_rules`, `hints`, `job_results`, `job_temps`, `launch`, `listening`, `mailbox`, `native`, `overview`, `prompt_order`, `registry`, `results`, `review_run`, `reviewers`, `state`, `status_files`, `test_changes`, `unregistered`, `workdirs`, `workflows` |
| `base` | `binding`, `bounds`, `choices`, `decmpfs`, `entry`, `errors`, `facts_cache`, `flat`, `identity`, `local_rows`, `once`, `platform_compat`, `platform_optimise`, `reuse`, `sandbox`, `search_ops`, `side_files`, `signals`, `state_files`, `suspension`, `task_waits`, `timefmt`, `tree_changes`, `trigger_words`, `versions` |
| `cli` | `agent_commands`, `build_stale`, `checks`, `claim`, `compact`, `compression`, `context_tune`, `daily_check`, `emergency`, `emergency_jobs`, `finish`, `helptext`, `item_commands`, `kit_cli`, `kit_commands`, `mail_commands`, `main`, `master_entry`, `options`, `queue_waiter`, `recovery`, `said`, `service_control`, `session_commands`, `session_procs`, `status`, `table`, `text_guard`, `todo_open` |
| `copies` | `copies`, `job_patch`, `joining`, `merge`, `merge_memory`, `patches` |
| `dashboard` | `actions_add`, `actions_core`, `actions_questions`, `actions_tasks`, `api_actions`, `api_core`, `api_panels`, `api_loop`, `api_reads`, `api_routes`, `api_views`, `backup_notice`, `command_apply`, `compression_notice`, `embedding_queue`, `embedding_sources`, `forward`, `hook_api`, `hook_apply`, `hook_notice`, `kit_update`, `machine`, `metrics_hourly`, `metrics_output`, `metrics_runs`, `metrics_sqlite`, `metrics_sqlite_paths`, `metrics_usage_rows`, `metrics_windows`, `names`, `ownership`, `panel_clock`, `projects_panel`, `provider_limits`, `question_search`, `queue_api`, `questions`, `receipts`, `render`, `repository_size`, `restart`, `review_allowance`, `revision`, `server`, `server_v3`, `service`, `settings`, `shared`, `snapshot`, `snapshot_cache`, `snapshot_live`, `snapshot_parts`, `task_dialog`, `task_tokens`, `tasks`, `tool_notice` |
| `gate` | `people`, `search`, `serve`, `shield` |
| `hooks` | `after_tool`, `agent`, `agent_brief`, `before_tool`, `codex_patch`, `common`, `context_cap`, `copilot_worker`, `edit_paths`, `end_by_name`, `entry`, `events`, `hook_client`, `main_context`, `precompact_guard`, `prompt`, `reread_guard`, `served`, `session_start`, `statusline`, `stop`, `syntax_check`, `write_gate` |
| `install` | `favicon`, `install_check`, `installer`, `kit_files`, `ledger_upgrade`, `master_hooks`, `retired`, `scaffold` |
| `jobqueue` | `agent`, `agent_care`, `agent_job`, `cli`, `estimate`, `machine_runs`, `metrics`, `plan`, `queue_text`, `sampler`, `service`, `starts`, `store`, `waiters` |
| `ledger` | `access`, `api`, `append`, `archive`, `busy`, `chat`, `database`, `entries`, `field_cmds`, `format`, `history`, `host`, `imports`, `item_facts`, `items`, `legacy`, `merge`, `merge_view`, `notices`, `outcomes`, `places`, `progress`, `project_history`, `project_lines`, `query_views`, `question_cmds`, `question_paths`, `question_pictures`, `question_review`, `question_topics`, `question_wire`, `records`, `replay`, `revisions`, `script_actions`, `seen`, `similar`, `stats`, `statuses`, `store`, `task_cmds`, `task_trace`, `timing`, `token_sums`, `topic_files`, `views`, `wire` |
| `pluginhost` | `drift`, `facade`, `loader`, `names` |
| `project` | `agent_env`, `config`, `folders`, `masking`, `names`, `record`, `registry`, `settings` |
| `providers` | `aider`, `base`, `claude`, `cline`, `compact_advice`, `compat`, `copilot`, `cursor`, `detection`, `discovery`, `environment`, `facade`, `files`, `gemini`, `gpt`, `kimi`, `kiro`, `limits`, `models`, `ollama`, `opencode`, `protocol`, `registry`, `transcripts`, `view`, `windsurf` |
| `readers` | `base`, `c`, `cfamily`, `cmake`, `cmdfile`, `cpp`, `csharp`, `css`, `dart`, `data`, `declared`, `docker`, `elixir`, `generic`, `go`, `gradle`, `graphql`, `groovy`, `haskell`, `htmltags`, `java`, `java_receivers`, `javascript`, `jsondata`, `kotlin`, `line`, `lua`, `make`, `mapping`, `markdown`, `markup`, `perl`, `php`, `plain`, `powershell`, `props`, `protobuf`, `python`, `python_receivers`, `r`, `ruby`, `rust`, `scala`, `scan`, `shell`, `sql`, `swift`, `syntax`, `terraform`, `typescript`, `yaml` |
| `search` | `calls`, `catalog`, `code_search`, `copy_index`, `data_index`, `doc_consolidate`, `doc_exclusions`, `doc_hybrid`, `doc_keywords`, `doc_search`, `file_words`, `grep_hint`, `grep_words`, `helper_llm`, `ignored`, `index_use`, `index_watch`, `ledger_turns`, `log_config`, `log_index`, `log_readers`, `log_search`, `log_words`, `method_tree`, `moved`, `paths`, `places`, `queries`, `rg_ignore`, `scan_pool`, `smk_scan_worker`, `vector_share`, `walked` |
| `session` | `agent_asks`, `agent_commands`, `batching`, `chats`, `detach`, `disk_guard`, `docs_first`, `file_locks`, `git_commit`, `git_gate`, `git_repos`, `guarded`, `handover`, `home`, `hook_calls`, `identity`, `inbox`, `keepawake`, `leases`, `listener`, `locking`, `master_lock`, `moot`, `note_check`, `observations`, `processes`, `running`, `script_runs`, `self_compact`, `server_client`, `server_guard`, `services`, `shared_queue`, `shell_commands`, `tier_notice`, `work_zone`, `write_places` |
| `upkeep` | `agent_completion`, `archiver`, `backup_index`, `batch`, `batch_check`, `batch_fit`, `batch_review`, `batch_run`, `crontab`, `disk_use`, `doc_consolidate`, `facts`, `feedback_ledger`, `findings`, `handover_render`, `ignored_values`, `job_done`, `maintenance`, `maintenance_files`, `maintenance_indexes`, `next_version`, `nudges`, `perf`, `query`, `question_topics`, `recurring_day`, `recurring_nudges`, `side_cleanup`, `system_optimisations` |
| `usage` | `agent_metadata`, `cache_ttl`, `context_tuning`, `model_feedback`, `model_quality`, `provider_quota`, `provider_self_test`, `reporting`, `run_history`, `session_roles`, `session_stats` |

</details>

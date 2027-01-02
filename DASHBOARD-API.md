# Dashboard REST API v2

Keywords: HTTP, JSON, endpoints, /api/v2, server, port

The dashboard server (`session-master-kit/dashboard.py`, `http://127.0.0.1:PORT`) serves a versioned JSON API under
`/api/v2` and a page that is a thin client of it, served at `/v2/dashboard`; `/`, `/index.html` and `/v2` answer `302` to that address, and the assets stay under `/v2/assets/`. `/api/server-id` (a liveness probe used by the
`dashboard` command) and the favicon stay; every other path answers `404`.

See the [dashboard architecture](ARCHITECTURE.md#dashboard), [route table](session-master-kit/smk/dashboard/api_routes.py) and [v2 contract tests](tests/default/test-kit-dashboard-v2.py).

## Project selection

Without an explicit port, the launcher checks for a running local dashboard, then a verified shared dashboard listing this installation, before trying the project's last bound port or the first free port from 8765. The [migration instructions](INSTRUCTIONS.md#several-projects-on-one-machine) cover projects with independent `home` entries.

`GET /meta` returns `machine_home` (the serving installation ID) and `machine_projects` (installation IDs mapped to full names). With multiple installations, `projects` also includes these `machine:` IDs alongside local keys. Use IDs from the latest response. A unique folder name is accepted as a shortcut when it does not conflict with a local key. Missing or ambiguous projects return HTTP 400.

For another installation, use `GET /panels?ids=context,tasks,questions&project=ID`, `GET /panels/context?project=ID`, `GET /tasks?project=ID` or `GET /questions?project=ID`. These read-only summaries include the selected lock's `master`, ledger text and status in `open`, up to 20 tasks in `recent_done` and previous or author-started questions in `other`. Detail reads and writes by number stay with the owning installation. An unscoped request uses the serving ledger. The following filters apply within that ledger.

With a list of project names, `GET /meta` includes `project_names` (`[{name, key, folder, aliases}]`, home first): filters and forms use these names. The `project` parameter takes a name, alias or key. Task and question reads filter by the stored label (without one, by the stored project ID); other reads filter by folder, take `key`, and refuse a name whose `folder` is false. A refusal names the known projects.

With a local registry, `GET /meta` includes `projects`, a map of project IDs to
display names. The existing `project_key` still identifies the dashboard instance.
With `project_name` configured, `project` uses that name and `default_project`
gives the default label for dashboard task and question creation.
Use `?project=KEY` on panels, tasks, questions, inbox and usage reads. Omitting it
selects the whole instance. Inbox filtering preserves global post numbers and
does not move the cursor. Task and question writes accept the key in the existing
`project` field. Use `project_id` for routing. Legacy coordination records default to
`home`. Runs without an identifiable project appear only in All projects. Usage
and model outcomes are filtered before grouping, including both usage charts.
The dashboard page itself reads panels without `project` and filters them (see below);
it sends `project` for a question search and for the dialogs that read on a click (inbox, SQLite database detail and consolidations).
SQLite summary and database detail reads include shared databases and the selected
project's code and documentation indexes. For each RAG tool and route, the SQLite
panel computes read counts, yield and timing over the latest 1,024 successful
reads in the selected scope. Empty results count as reads. Failed requests and
index-only events do not use a slot. Index reuse and last refresh use all
retained index checks.

The top bar sets `layout.opts[panel].project` on every project-aware panel,
including hidden panels. The saved view uses an empty string for All projects
and a SHA-256 digest for a project ID. Mixed is derived from differing panel
choices when the view loads or changes. Provider quotas and self-improvement
notes are shared. Context filters sub-agents and inbox posts while keeping the
master gauge visible. Without a registry, Tasks and Questions use local labels.

## Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v2` |
| Success (read) | `200 {"ok": true, "data": ..., "version": "<etag>"}` with header `ETag: <etag>` for JSON data; question pictures and file previews send raw content |
| Success (write) | `200`, `201` (created) or `202` (accepted) `{"ok": true, "data": ...}` |
| Error | `{"ok": false, "error": {"code": "<code>", "message": "<text>"}}`; file preview path refusals use plain text |
| Conditional read | `If-None-Match: <etag>` -> `304` without a body when the data has not changed |
| Write body | JSON object, at most 16384 bytes (`PATCH /task-loop/nudges`: what 200 full reminders take), `Content-Type: application/json`; an empty body counts as `{}` |
| Connections | 16 concurrent ordinary requests and 11 reserved places, 10 s idle timeout and 20 s read budget. Excess connections close before dispatch. |
| JSON responses | Up to 16 MiB after encoding. Ask for fewer panels or items if the response is too large. |
| Query | At most 16384 characters and 100 fields. |
| Host | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` (else `403`; DNS-rebinding guard) |
| Write Origin | when sent on a write request, `Origin` must be this server (else `403`) |
| Protected actions | `POST /server/*`, `/kit/upgrade`, `/context/ask-master`, `/context/skip-smk`, `/hooks/preview`, `/hooks/apply`, `/tools/preview`, `/tools/apply`, `/git-setting`, `/sqlite/ask-master`, `/sqlite/leftovers/ask-master`, `/sqlite/embeddings/rebuild`, `/sqlite/consolidations/run`, `/queue/action`, note comments and opening a question path need `Origin` = this server and `server_id` from `GET /meta` in the body |
| Caching | every answer carries `Cache-Control: no-store` |

Error codes and statuses:

| Status | Code | When |
|---|---|---|
| 400 | `bad_request` | invalid id, JSON, query value or unknown body key |
| 403 | `forbidden` | foreign Host or Origin, server control without the dashboard origin |
| 404 | `not_found` | unknown resource, task, question, provider, panel, agent or database |
| 405 | `method_not_allowed` | known path, other method; `Allow` header lists the methods |
| 408 | `timeout` | request body read timed out |
| 409 | `busy` | another consolidation check is running |
| 409 | `conflict` | stale `version` or `server_id`, task not open (or open, for `reopen`), or server restarting |
| 413 | `too_large` | body over the limit of the route |
| 415 | `unsupported_media_type` | non-empty body without `Content-Type: application/json` |
| 422 | `unprocessable` | the action was refused by its validation (empty title, blank answer, ...) |
| 500 | `internal_error` | unexpected failure. Match the reference with the local dashboard log. |
| 500 | `ledger_error` | the ledger file and its database disagree. The message names the event and the fix; paths are relative to the project, state paths start with `<state>/`. |
| 503 | `busy` | a write could not acquire a lock and saved nothing. Send it again. |
| 409 | `outcome_unknown` | the request id was recorded without an answer, or its record may have been dropped: reload and check the latest items before sending again |
| 503 | `unavailable` | a question save could not be confirmed, a helper command could not run (restart startup check, comment command) or a JSON response is over 16 MiB |

Question saves wait up to 8 seconds for each lock. If the 20-second writer deadline expires without confirmation, keep the draft and check the latest questions before sending again. Never retry automatically. Once the ledger confirms the save, the response keeps its normal success status even if the inbox or view update fails. An inbox failure is named in the response with the saved question number. The exported lists are written after the response: when that fails, it is tried once more; a second failure is only logged, and the next change of a question or task writes them again.

## Reads

If another operation holds the inbox lock, dashboard snapshots return `null` for `inbox_unread` on master and agent rows. Treat this as unavailable. Task rows remain available. Recurring question schedules that need the inbox report `recurring_error` until a later snapshot can read it.

| Method and path | Data |
|---|---|
| `GET /meta` | page bootstrap: `perf_log` (the page sends measurements to `POST /perf`), `project`, `project_key`, `kit_version`, `server_id`, `page_version`, `restart_error`, `repository_url`, `refresh_seconds`, `providers` `[{id, label}]` (provider registry order), `panels` `[{id, title}]`, `usage_ranges` `[{id, label}]`, `task_categories`, `task_priorities`, `task_outcomes`, `quota_windows`, `complexity_levels`, `has_task_progress`, `last_failed_start` (`{log, line}` of the newest failed server start after which none succeeded, else `null`) |
| `GET /revision` | has anything changed: `revision` (text; also in `GET /panels`) changes with every ledger change other than run records and with the question topics; with `server_id`, `page_version`, `restart_error`. Reads no snapshot. A page that was not used for 60 s reads its panels every 15 s and asks this in between |
| `GET /view-settings` | saved project view preferences (`theme`, `layout`), or `{}` if none |
| `GET /task-loop/nudges` | Effective project reminders as `{rows: [{id, kind, source, text, enabled, seconds, timing, title?, min_seconds?, cron?}]}`. The kind is `reminder`, `task` or `special`. A fixed trigger or window has `seconds: null`. `min_seconds` is the lowest interval of a schedule from `task_loop.recurring` (300). The reply also has `max_seconds`, the longest interval. |
| `GET /task-loop/cron?line=...` | A crontab line in words and its next three runs: `{words, next}`, or `{error}` with the reason. |
| `GET /task-loop/today` | The scheduled tasks of today: `{today: [{id, title, ts, time, state, task, more}]}` |
| `GET /panels?ids=a,b&known=a=<v>,b=<v>` | aggregate read: `{generated_at, server_id, page_version, restart_error, panels: {spec: {version, data}}}`; a panel whose `known` version is current comes back as `{version, unchanged: true}` without data. The version of `tasks` leaves out what only the clock moves (elapsed and remaining texts of running tasks, heartbeat age, next recurring dates, time of the last verification): an unchanged `tasks` panel carries these under `clock` and the page puts them into the rows it holds. Default `ids`: every panel but `usage`. A request for live panels only (`context`, `tasks`, `questions`, `processes`, `locks`) answers without the session statistics: the context token figures are the last recorded ones. A full read within 2 s reuses the live part. The page asks for the live panels first, then for the rest plus `context` |
| `GET /panels/{spec}` | one panel's data; `providers:strip` is the Providers data without usage statistics (for the strip at the top) |
| `GET /panels/projects` | `{rows: [{key, name, path, status, date, git, stamp}]}`, the home first, from the settings file as it is now. `status` is `ok` (then `date` is the committer date of the last commit, ISO 8601), `no repository`, `no commits`, `not readable` or `reading`. The date is read in the background (10 s limit, repeated after 60 s); a first read waits at most 0.3 s. `git` is `read-only`, `commit` or `deny` |
| `GET /usage/tokens?range=24h\|7d\|14d\|30d&provider=all\|<id>` | token usage: `{range, provider, providers, bucket, series, totals, heatmap}` |
| `GET /tasks` | `{open, recent_done, projects, in_review, ready_to_merge}` (list form, without `history`, `fields`, `task`, with `view`, see below; `in_review` counts open tasks in review, `ready_to_merge` counts review tasks with an empty `outstanding` list. The list appears on task rows and details and names open questions, registered workers, pauses and waits) |
| `GET /tasks/{id}` | one task (`12` or `T12`) with `history`, `fields`, `open`, `cli` (progress command) and `trace` (the `t-trace` data: `timeline`, `agents`, `files`, `release`, `missing`; null when the task has no ledger events). For answered questions missing from the live list, `archived_question_projects` maps archived question numbers to their project names. |
| `GET /tasks/{id}?view=current` | The dialog reads current fields, progress and actions without `history` or `trace`. The first recorded start and older notes become available on expansion. |
| `GET /tasks/{id}?view=history` | A fresh dialog with the task trace and up to 20 progress reports. Replace the whole dialog record on success. A concurrent change during the progress scan returns `409` and the section can be reopened to retry. |
| `GET /questions` | `{open, other, preview_lines}` for this endpoint and the Questions panel. Both lists include `topic`, `bookmarked`, `can_bookmark` and `exchange_count`. Only `open` contains questions awaiting the author, including `has_pictures`, `approval`, `preview_question` and `options`. `other` holds author threads and closed summaries, including bookmarked archives. |
| `GET /logs/search?q=...` | What was said in questions and tasks, read from the ledger alone: `{items, more}` with at most 200 messages that hold every word of `q`, newest first: questions with their offered answers, replies, notes, task texts, reasons, status texts and task results, as the ledger holds them now. Of a blocked task that is the latest reason, with its own time; a text that was replaced is not found. A note that only the progress or the release record of a task holds, such as one given with `t-est` alone, is not found. A word also matches the beginning of a longer one, a number, a word of up to three letters or one such as `which` only itself. Each item has `ref` (`Q12` or `T7`), `title`, `said` (`Author`, `Master` or `Task`), `time` as recorded, `project`, `project_id` and the plain `text`, shortened around the words. `more` is true when older ones exist. Accepts the query and the optional project of the question search. A question or task that `log_search` leaves out is missing as a whole. When the settings cannot be read, `items` is empty and `notice` says so. |
| `GET /questions/search?q=...` | `{items}` containing ranked question matches across titles, topics, project labels, question/task references and saved messages (including archives). Each item includes `id`, `title`, `topic`, `project`, `turn` and a matching text `snippet`, plus `project_id` for registered projects. Supply one nonblank query of up to 4000 characters and optionally `project=KEY` for a registered project in the serving ledger. Keyword search always runs. It ranks distinct matching words, then phrase matches, title/topic matches and descending question number. With qualifying local embedding matches, the search combines BM25 and semantic ranks as described below. One model search runs at a time: a second one gets the keyword matches with `busy: true` and a `notice`, and the page asks again. |
| `GET /questions/search?q=...&for={id}` | The same search, only the questions which may be merged into `{id}`; `refused` says in sentences why found questions may not (at most 5) |
| `GET /questions/{id}` | one open, answered or archived question (`3` or `Q3`) with `starter`, `chat` (started by the author, or followed up by the author), `turn`, `topic`, `revision`, `bookmarked`, `can_bookmark`, `exchange_count`, ordered `messages` (each has `side`, `time`, `text`), `open`, `archived` (no write box then), `pictures`, `earlier_pictures`, `earlier_picture_count`, `picture_round`, `has_pictures`, `approval` and, when open, `options` (quick answers parsed from `(a) ...`) and `cli` (the `q-answer` command; empty for picture approvals). Candidate pictures include an `option` letter. `pictures` lists only the pictures that are new in the newest round (`new: true`, `round`: the round number, 1 before the first author answer); `earlier_pictures` lists the metadata of the others (`new: false`, `round` when known) without loading them, `earlier_picture_count` is their number and `has_pictures` is true when either list is not empty. A picture-approval question lists every option in `pictures`. All pictures keep their stable `index` for `GET /questions/{id}/pictures/{index}`. A review message includes `decision` with `action`, `note` and, for individual approvals, `option` and `picture`. When `all_pictures: true`, a single approval covers the set and the decision lists its filenames in `pictures`. |
| `GET /questions/{id}/pictures/{index}` | original raster bytes with the matching image content type, `nosniff` and `no-store`; unavailable pictures or indices return `404` |
| `GET /questions/{id}/file?reference=...` | URL-encode the exact `reference` from a question message part. Returns UTF-8 plain text (including HTML and SVG source), PNG/JPEG/GIF/WebP bytes, or a plain-text folder listing of up to 1,000 visible names. Hidden or secret-like paths, missing files, out-of-scope paths and references absent from the question return `404`. Unsupported files and files over 8 MiB return a plain-text explanation. Responses use `nosniff` and `no-store`. |
| `GET /questions/{id}/scripts` | `{scripts, scripts_active}`: the script buttons, the same fields as in `GET /questions/{id}`. Each has `id`, `label`, `script` (file name), `status` (`ready`, `running`, `done`, `failed`), `since`, `ended`, `exit` and `note`. `scripts_active` is false for an answered or closed question. Chat messages of a run have `side: "script"`. |
| `GET /inbox?filter=all\|unread\|read&limit=N` | inbox posts newest first: `{items: [{id, ts, from, to, text, project_id, unread, corrupt}], counts: {all, unread, read}, total, filter, limit}`; `unread` = posts after the read cursor (the master line's `inbox_unread`); `limit` 1-500 (default 50), `total` = posts matching the filter; 400 on a bad `filter` or `limit`; read-only, never moves the cursor |
| `GET /queue` | (`?range=1h\|24h\|7d`; once machines were sampled it has `use`, the object of `GET /queue/metrics`; a job also has `class`, `moved`, `only_why` and `why_main` (or `null`), `waits` in words and `wait_seconds` per reason; a machine `pressure` and `background`) the job queue of the machines, as `master.py queue status --json`: `{now, paused, service, machines: [{name, label, kind, state, reason, last_seen, tags, cpus, load1, max_load, mem_total_gb, mem_free_gb, disk_free_gb, min_disk_gb, slots, slots_used, last_resort, running}], jobs: [{id, title, project, task, agent, state, machine, allowed, refused, needs, cpus, mem_gb, priority, after, waiting_for, position, attempt, exit_code, added, started, ended, expected_s, log_tail}], agents: {enabled, hold, rows: [{id, kind, title, project, task, job, providers, when, why, priority, held, by_hand, base_pinned}]}, counts: {waiting, running, done_24h, failed_24h, main_24h}, main_reasons: [[reason, jobs]]}`; `agents.rows` = the waiting agent jobs (`kind` `agent`) and reminders (`next`) in their order, not in `jobs`; `agents.hold` = why all are held, or null; `machines` is empty when none is set up, `service` is false while the queue service does not run; `jobs` = all running and waiting ones and the last 30 finished ones |
| `GET /queue/metrics?range=1h\|24h\|7d` | `{range, points, machines: [{name, busy, disk, memory, disks: [{name, kind, riops, wiops, read_kbs, write_kbs}], jobs: [{title, from, to}], used_h, have_h, idle_waiting_h, idle_waiting_24h, findings}]}`: each curve has `points` values (shares 0..1, or per second), `null` where nothing was measured; `from` and `to` are indexes into them |
| `GET /queue/log?job=N` | `{job, text}`: the last 200 kB of the job's log |
| `GET /compactions?session=master\|agent:NAME&limit=N` | compaction history of the master (default) or of a running sub-agent, loaded when the Dashboard's compaction count is clicked: `{session, provider, summary, entries, truncated}`. `entries` are newest first: all of them, or at most `limit` (1 to 1000) when given; each has `timestamp`, `pre_tokens`, `post_tokens`, `reduction_tokens`, `reduction_pct`, `trigger` (`automatic`, `manual` or `null`), `kind` (`auto`, `self` = asked for by the session, `manual` = typed by the user, `unknown`), `duration_ms` and `approximate` (sizes read from the nearest Codex token counts); unknown values are `null`. `summary` has `count`, `measured` (entries with both sizes), `avg_pre_tokens`, `avg_post_tokens`, `total_reduction_tokens`, `approximate` and `kinds` (the count per kind over all entries). The dialog lists all entries in one table with the kind as its trigger. Entries with their kind are saved in the kit's compaction log, so they stay after the transcript is removed. `400` for a bad `session` or `limit`, `404` when the provider keeps no history for the session. No transcript text is returned |
| `GET /agents/{name}/output` | recent agent messages and status text, known tool names and result lengths. Tool arguments and result bodies are omitted. Messages and status files can contain private text. |
| `GET /agents/{name}/messages?run_id=...` | forwarding mode, availability and message history for one run. Omitting `run_id` selects the current registration |
| `GET /sqlite/consolidations` | `{entries}` lists document consolidations recorded by the master on successful task completion, newest first, including archived tasks. Each entry has `task` (number), `ts`, `master`, `kept` (retained path), `sources` (array of paths), `result` and `project_id`. Use `?project=KEY` to filter. Suggestions and ordinary completions are excluded. A ledger read failure returns `503`. |
| `GET /sqlite/databases/{name}` | one database with tables, indexes and recent queries; `status` is `ok`, `warn` or `error` and `status_reasons` holds one sentence per reason (also in the `sqlite` panel rows) |
| `GET /kit/update` | installed and latest kit version, queued upgrade task |

The task list includes up to 50 recent completions. Use `GET /tasks/{id}` to read an older completed task still in the current ledger. The same lookup supports `POST /tasks/{id}/reopen`. A missing task returns `404`. A failure reading older completions returns `503`.

Question summaries and details retain `tasks`, the task numbers recorded on the question itself. Use `linked_tasks` to include later links. Each entry has a task `id` and a `source` of `provenance` for an original reference or `link` for a later `t-link`. An empty array means no links. A `null` value means the link index was unavailable. A dependency alone belongs in `blocking_tasks` on question detail.

When the current closure was recorded by `q-done`, the question carries `"closure": "master"`. Earlier records may omit this field. Absence alone does not establish a user decision.

Question detail and panel rows include `master_replied`. It is true while the latest message is the master's: a reply, a reopen with new text or the opening `q-add` message of a master-opened question. A master message can leave `turn` set to `author` when it includes a decision. `author_wrote` is true once the user has written in the conversation. `info: true` (detail, panel and search rows; absent otherwise) marks a question for information (`--no-answer-needed`): its `turn` is `answered`, nothing waits for the user, the page labels it **For information**, and it is not counted in the answers to read of the needs strip. The dashboard offers the reply as Answered (green while unread, blue once read), or Answer while a decision is yours (an unread reply to something you wrote stays Answered until you open it), and keeps the author's choices available. When `master_replied` is true, panel rows include `reply_at`, the timestamp of the latest master reply. Panel rows carry in `asked` the day a question was first asked and the time of its last change, `2026-01-02 (last: TIME)`, or that time alone; a note, a script result, an edited text and asking again are changes too. They also include `status_at`, the time of the last status change, and `rank`: the class (1 to 6) while unread and once read. The panel sorts by the class, then `status_at` (newest first), then the higher number; search results keep their ranking.

Question detail and panel rows include `read`. It is `true` when the author has marked the latest master message as read, `false` when it is unread, and `null` when read receipts are unavailable.

Question summaries and details include `answer_handled`. It is `false` while a tracked answer or a new author follow-up awaits action. A master reply clears the follow-up indicator. Tracked decisions remain outstanding until handled. Otherwise the value is `true` for handled answers or `null` when there are no tracked answers. Tracked answer messages carry `handled`, with `handled_at` and `handled_by` when handled.

Question details also include `options` on the `answered` turn. These choices come from the latest master reply and use the follow-up endpoint. For open prompts and answered replies with no choices or explicit default, the dialog offers `OK` as a quick response. Picture approvals keep their dedicated controls.

Every task item (list and single form) carries `only_provider` (the one provider that may run the task, `""` when unbound) and
`only_provider_blocked` (why that provider cannot be used now, `""` when it can). A bound task whose provider cannot be used has
`state` `blocked` unless the user set a state (paused, pre-release, review, done); `POST /tasks/{id}/start` answers `422` with the reason.
The state is derived on every read, never stored. Such a task also carries `blocked_by_provider` `true`: it waits for the provider, not for the user.

`GET /tasks/{id}` also returns `extra_instructions`: the dated text appended by `t-amend` (`""` when none). The list leaves it out
and marks such a task in `view.parts`.


Task items carry `after` (the saved dependency list as a string), `blocked_by` (the unmet active references, such as
`["Q416", "T271", "version 11.5.0"]`), and `waits_for` (the active wait and its optional note as display text).
A dependency-blocked task has `state` `blocked` and the actions `resume` (ends the wait), `prioritize`, `close` and `block-on-question`.
Requests to start or pause answer `409` with the reason. `block_kind` is `question` when the active wait includes an open question,
`task` for other dependency waits, `provider` for a provider block, and `""` otherwise. `blocking_questions` contains the numeric IDs
of the open questions in the active wait, or an empty list.

Open task rows and details include `blockers`, an array of `{kind, reason, retry_when}` objects. An empty list means no current blocker was observed.
`kind` is `dependency`, `hold`, `provider`, `worker`, `file`, `capacity`, `resource` or `quota`. The two text fields describe the evidence and the condition for retry.
A date is a lower bound on eligibility. Worker polling and lease expiry supply no scheduled retry time.
Start deferrals require an active master and the updated task progress plugin. They leave task state and actions unchanged.

The ordered `dependencies` array contains a `ref` string and `state` (`open` or `closed`) for each saved dependency, including paused waits.
`ready` marks an idle task with a satisfied list, no running worker and no observed start deferral. `untracked_block` marks a manual block without dependencies
or a running worker. The task row suppresses the warning when `linked_questions` includes an open question.

Task items also carry `waiting_questions` and `answered_questions`, the numeric question IDs in the current dependency list grouped by
whether they are open or closed. These include a paused task's retained wait. Question items carry `blocking_tasks`, the numeric IDs
of open tasks waiting for that question, and `answer_impact` rows with `task_id`, `remaining` (references such as `Q12` or `T8` that would
still block the task), and `paused` (whether the task will stay paused when its dependencies clear).

The read-only `models` panel returns `rows` with the same per-kind summaries as `master.py models --json`.
Shares are fractions of judged runs and are null without verdicts. Missing medians are null.

Question picture entries carry a numeric `index`, file `name`, `available` flag and `width` and `height` when the header has readable dimensions. Use the index as returned by question detail. The picture route takes only the question number and index and resolves the reference again on each read. Files must be inside the project or the current user's Desktop, use an allowed raster format matching their extension, and be at most 64 MB. Symlinks, reparse points, hard-linked files and special files are excluded.

Question messages also carry ordered `parts` for display. Each part has plain `text` and eligible local links include a `reference` for the open request. Render labels as text. The original `text` on the message is unchanged.

Question rows and details include `display_question` when the panel text differs from `question`. Use `display_question` if present and `question` otherwise. Panel text and message parts use bullet characters for list markers and place labelled options on separate lines. Render both as plain text with whitespace preserved.

Panel specs: `context`, `providers`, `models`, `tasks`, `questions`, `notes`,
`sqlite`, `ledger`, and `usage:<range>:<provider>` (same data as `GET /usage/tokens`). Versions are
content hashes, so a client that sends its known versions gets only the panels that changed.

The `tasks` panel adds `incomplete: true` when a part of the task list could not be built; the dashboard log names the fault.

For independent refreshes, request live panels such as `GET /panels?ids=tasks,questions,context,ledger` and
`GET /panels?ids=sqlite` separately from the usage charts. These reads can finish while statistics are still loading.
Panels work on demand: the server computes what the specs of a request need and nothing on a timer. The page asks only for the panels on the screen, plus `context`, `tasks`, `questions` and `providers:strip` for the strip.
Group both charts for the same project in one request, for example `GET /panels?ids=usage:24h:all,usage:7d:all`.
Concurrent statistics requests share a calculation until a write invalidates it. Completed snapshots can be reused for two seconds.

The `sqlite` panel and `GET /sqlite/databases/{name}` list the code and document indexes in `.smk/db/` of the home and of every registered project (or the places that a setting or the environment names) with the project of each, and the embedding cache. Other databases are listed from the state folder and the index folder when the name ends in `.sqlite` and the file has the SQLite header; `agents/` and `copies/` of the state folder are not searched. Of the ledger databases (`<id>.sqlite`), the shared read of the ledger for the dashboard and question writers, they list only the one in use. Each database has `label` (`Code search`, `Docs search`, `Embeddings`, `Ledger`, else the file name), `rel_path` (relative to the project it lies in, else `name`) and `leftover` (`true` for a file that the kit does not use and that lies outside the `.smk/db/` folder of every project). `missing_projects` in the `sqlite` panel lists the keys of registered projects whose folder does not exist; this is no error.

`GET /meta` and `GET /panels` return `projects_version`, a tag of the project names that the selectors offer. A page that sees another tag on `/panels` reads `/meta` again, so that a project registered, renamed or removed while it is open shows without a reload.

The `sqlite` panel returns `suggest_doc_consolidations` (boolean, default `true`). Send `{"suggest_doc_consolidations":false}` to `PATCH /settings` to turn off daily suggestions without changing search settings. The task loop compares cached local embeddings and sends up to five unseen groups of similar documents per day to the master's inbox for review. It needs `semantic_docs` on and finds nothing otherwise. Only verified duplicates should be removed. Preserve unique guidance. The scan never edits documents.

The `sqlite` panel exposes `semantic_docs` and `semantic_questions` as independent booleans. `semantic_questions` defaults to `true`, `semantic_docs` to `false` for speed (measured on a real project: 0.36 s per docs search with it, 0.10 s without). `PATCH /settings` accepts either or both. Each switch enables hybrid search when available. Keyword search is always on.

**Force rebuild embeddings** queues one pass over all Questions, including archives, then eligible Markdown files. The worker uses the configured local model for both sources even if a search switch is off. It regenerates cached vectors and replaces each batch after successful inference. Search settings stay unchanged. The panel exposes `embedding_rebuild.running` and a completion or failure message in `embedding_rebuild.message`.

During the Questions phase of a manual rebuild, the `sqlite` panel returns `question_scan` with the number of completed Questions in `processed` and the full count in `total`. The total is `null` while gathering Questions. Outside this phase, `question_scan` is `null`. The Docs phase uses `docs_scan`. Both progress bars update on normal panel refreshes.

The `sqlite` panel includes `question_search` with `mode` (`keyword` or `hybrid`), `model` and `note`. It reflects the last eligible search and current provider availability. The note explains how to enable local embeddings when keyword search is in use.

When `question_search.needs_setup` is true, **Ask Master for installation** sends a request to the master inbox to set up local Ollama and an embedding model. The dashboard leaves installation and configuration to the master. The button stays hidden when both switches are off, while verification is pending or the search is temporarily busy.

`GET /questions/{id}` also gives `similar` (`[{id, title, reason}]`, at most five), `merged` (numbers merged into this one), `merged_into`, `split_from`, `split_into`, and on copied messages `copied` and `from`. A merged question is closed for direct writes. Its `choices` hold the options of the last prompt.

Versioned prompts expose `prompt`, ordered `proposed_answers` with `id` and `text`, and the display label of the `default` choice or an empty string.
Send `revision`, `prompt`, `chosen` and `answer` to the answer endpoint. Use the full text verbatim for a choice
and null for `chosen` after any edit. A merged text prompt with an active `merge` and local `turn` of `author`
accepts an answer through the root endpoint. Include `root`, `owner` and `other_revision` for the original question.
Merged picture decisions use `/review` on the root with the same target, prompt and revisions plus `action`, `option` and `note`. The root revision is `revision`. A stale request requires reviewing the draft against fresh data.

With Ollama and `semantic_questions` enabled, `GET /questions/search` can find paraphrases even without shared words. The item format stays the same. If `general_settings.ollama_embed_model` is absent, the kit uses `qwen3-embedding:4b-q8_0`. Send `{"ollama_embed_model":""}` to `PATCH /settings` to disable embeddings. Questions and hybrid docs search fall back to keyword search if the model is blank, unavailable or tagged as remote, or the address is outside loopback.

When local embeddings find related conversations, the search ranks all keyword matches using BM25 (`k1 = 1.2`, `b = 0.75`). Each conversation in the selected project scope counts as one document, including archived conversations and those with no matching words. BM25 ties retain the original keyword order. The semantic list contains up to five distinct conversations ranked by cosine similarity, with higher question numbers first on ties.

Equal-weight reciprocal rank fusion adds `1 / (60 + rank)` for each list containing the question, with ranks starting at 1. Higher totals come first. Ties favor BM25 order. Every keyword match keeps its snippet and each question appears once. Exact question IDs such as `Q2` bypass embeddings. Disabled, unavailable, failed or empty semantic searches return the original keyword results in their original order.

When `PATCH /settings` changes the active embedding model, it wakes the background worker without waiting for indexing to finish. After any current batch, the worker scans Questions (including archives) if `semantic_questions` is enabled and eligible Markdown files in the docs folder if `semantic_docs` is enabled. It reuses cached embeddings when the text, installed model name and digest match. Each background batch has a 15-second budget. Interactive Docs and Questions searches allow five seconds for semantic ranking before falling back to keyword results. Clearing the model stops further batches.

During a scan, the `sqlite` panel returns `docs_scan` with `processed` and `total` file counts. The total is `null` while gathering files. Progress updates on normal panel refreshes. When idle or disabled, `docs_scan` is `null`.

The live `ledger` panel returns `{files}` with one row per ledger. The serving ledger covers all project labels.
`warnings` holds one line per problem of the projects' own ledger copies (setting `tooling.project_history`), with absolute paths. The field is absent without problems or with the setting off.
Each row includes an opaque `id` and a display `name`. Open `GET /ledgers/{id}/file` to read the active JSONL file as plain text.
The dashboard streams the file up to its size at open. The route accepts no query parameters. Only the configured ledger is
available, subject to the dashboard's path restrictions. Missing files and unknown IDs return `404`.

Send `POST /ledgers/{id}/snapshot` with the current `server_id` from `GET /meta` to compact the serving ledger.
The operation preserves the full history and adds no revision. A successful request returns `200` with
`{"created":true}` in `data`, or `{"created":false}` if the active file was empty and nothing changed.

All metrics below belong to the individual file. `active_bytes` measures the current JSONL file.
`lines` counts revisions across all segments. `snapshot_mtime` is the UTC modification time of the latest verified snapshot file.
`since_snapshot` counts subsequent revisions, including any sealed after that snapshot. Both snapshot fields are null without a verified snapshot.
`lines_per_second` divides that count by `interval_s` through collection time. Before the first snapshot the interval starts at revision one's
timestamp and the count excludes that first line. Missing timestamps and nonpositive intervals give null rates.

`samples` counts the latest available outer file lock acquisitions, up to `sample_limit` (128) per ledger in this state directory.
`wait_avg_ms` and `wait_p95_ms` cover the file lock attempt through acquisition. `hold_avg_ms` and `hold_p95_ms` cover acquisition through
release. Percentiles use nearest rank. All four are null without samples. The ledger wrapper records pairs after release on a best-effort basis.
Timeouts, nested calls, thread and master guards, direct lock users and writers in other state directories are outside this sample.

Rows in `context.subagents` and `tasks.open` include `devices`, a sorted array of distinct device labels (empty when unused).
Open tasks combine the devices of all linked running agents.
The running agent count and Context panel include active native children that the kit discovers on Codex, Claude Code and
Antigravity. Discovery is unavailable for other providers. 

`Provider.native_agent_jobs(project_dir, now=None)` returns recent child identities and states, or `None` for unsupported
or unavailable sources. Codex checks child rollout headers and turn creation times to exclude replayed parent history.
Claude checks sidechain identity and the latest assistant stop reason. A pending tool call indicates an unfinished Claude turn.
Antigravity matches launch results to child logs with a unique parent in the same workspace and brain directory.
It checks the newest 64 transcripts with a 64 KiB header and 128 KiB tail each. It reports `RUNNING` or `UNKNOWN`.
All three require the exact project working directory and recent event and file activity (five minutes) for `RUNNING`.
Uncertain observations are `UNKNOWN` and excluded from live counts. Discovery samples files modified within 24 hours.
Claude checks up to 64 files in its project folder. Codex checks up to 256 headers of at most 64 KiB each in today's
and yesterday's folders and the session root. It reads tails for up to 64 matching project children, with a 256 KiB tail
per file and up to 16 MiB of additional reads shared across files. Older sessions or large gaps can leave a job unobserved.

The Context panel returns `{master, context}`. Native rows omit gauges and compaction history.

`context.self_compaction` is `{enabled, supported, reason}`: the saved switch "Self-compaction" (default on, changed with `PATCH /settings` `{"self_compaction": false}`), whether the master's provider can compact itself here (for Codex, OpenCode and Copilot CLI this depends on how the host runs), and why not. Its `safety_net` is `{enabled, minutes, tokens, hard, supported}`: the settings of "Safety-net compaction" (`PATCH /settings` `safety_net_compaction`, `safety_net_compaction_minutes` 5 to 55, `safety_net_compaction_tokens` 100000 (or `hard`, when that is lower) to `hard`), supported for Claude Code only.
Each other row of `context.subagents` has its context (`last_tokens`, `peak_tokens`, `cap`, and `cap_note`, `task override` for a job with its own limit), `tokens_total` /
`tokens_fresh` (null when unknown), `effort` (observed or selected reasoning effort when known), `work_dir` with `work_dir_size`, and `tasks` `[{id, title}]` (the tasks it was registered for; the title is empty
when the task is no longer open).

`context.session_optimization` is `null` or `{warning, fence_token}`. The Context window warns when the verified Codex master has different or unknown settings for 8 native workers (`agents.max_concurrent_threads_per_session = 8`) or `approval_policy = "never"`. For a Claude Code master, one `warning` names each item that applies: a compaction window that differs from the master limit, the `"Concise"` output style when no settings level chooses another style (Claude Code uses it after `/clear` or a restart), and the built-in MCP servers `claude-in-chrome` and `claude-artifacts` while they are not switched off for the project (new sessions). All are applied with `context-tune --apply-claude`; `--only ITEM[,ITEM]` applies them separately.
**Ask Master to apply optimized settings** sends only an inbox request for a console explanation. It grants no approval. Claims, panel reads and requests never apply these settings, run setup commands or edit configuration files.

`context.hook_warnings` is a list, empty when all is well or unknown, of `{kind: "missing"|"untrusted"|"silent", minor, title, text, command}`. `minor` marks a host that is not the master's; `command` can be empty. A `missing` item also has `host` and `apply` (the Apply button can add them; not for a kit outside the project).

`context.review_allowance` is null, or `{providers: [{id, label, resets_at}], waiting}` while no provider which may review has allowance left (`waiting`: reviews waiting in the queue; `resets_at` empty when unknown).

`context` and each row with a gauge carry `compaction_count` for that session (`0` for a readable transcript with no compactions,
`null` when the count is unavailable) and `last_compaction` (`null` or `{timestamp, pre_tokens, post_tokens}` with `null` for unknown fields).
The timestamp is ISO 8601 and the sizes are token counts. Claude and Codex transcripts supply the count when readable. Kit `post`
compaction hook records supply a fallback for the matching session. A row with a history also has `compaction_key` (`master` or
`agent:<name>`), the value for `GET /compactions`; it is `null` without one.
`context.fast_copies` is `{state, reason}`: `state` is `on` (agent copies of the project are copy-on-write clones), `off` (full copies; `reason` says why, for example the copies folder is on another volume, the file system cannot clone, or the platform is Windows) or `unknown` (the check could not run, or has not finished after a start); `reason` is an empty string for `on`. It comes from a real clone of one temporary file from the state folder into the copies folder, cached per pair of volumes for four hours and run in the background. `dashboard.py --json` carries the same object under `context`.
`context.mcp_load` is `null` when the master's provider cannot measure its MCP share (only Claude Code transcripts show it), else `{tokens, servers, estimate, limit, warning, advice}`. `tokens` is the estimated MCP part of every request (deferred MCP tool names, server instructions and MCP tool schemas sent in full, at four characters per token; schemas fetched later through tool search are not counted), `servers` lists `{name, tokens, tools}` largest first, `estimate` is always `true` and `limit` is `main_context.mcp_warn_tokens` (default 3000). `warning` and `advice` are strings only when `tokens` is above a non-zero `limit`, else `null`; the Context window then shows them as one notice.

Agent usage rows include `efforts` when at least one reasoning effort was recorded in the displayed window.

Providers panel: `{settings, providers, by_provider, usage_windows}`. `providers` holds one row per registered provider in
registry order: the provider's settings (`enabled`, `detected`, `is_master`, `use_for_reviews` (the review tick), `reviews_last` (the only enabled ticked provider), `model_tiers`, `quota`, rules, ...) plus
`model_tier_efforts` (tier to effort, with an empty string for Auto), `effort_levels` (CLI levels), `effort_levels_by_model`
(model IDs with a more specific set of levels), `offered_models` (an offline availability list, empty when unavailable),
`models` (model names with an availability signal, or the built-in tier map) and `models_note` (where the list comes from,
e.g. "Built-in tier map, not verified for this account (...)"), both from the provider availability renderer, and
`quota_view` `{known, used_pct, left_pct, color, label, details, show_details}` (`label` such as "1% used · 99% left"),
`moves_compact_window` (true when a saved master limit also moves the host's compaction window), and `limits`: one row
per role (`master`, `agent`, `research`, `review`), `{role, label, value, limit, source, set, model, window, note, recommendation}`. `value` is the
content of the input (`"max"` or a number), `limit` the tokens in use for `model` after the window cap, `set` the value before it. Rows of
`master` and `agent` also carry `recommended` (null without a recommendation), `reason`, `cost_change_pct` (change of the cost per request
against the limit in use, null when unknown), `matches`, `differs`, `new`, `sessions`, `research` and `unknown` (sessions the tuning left
out). `new_limits` lists the recommended limits not shown before, `[{role, label, recommended}]`; `new_lifetimes` in the same form the recommended cache lifetimes (`"5m"` or `"1h"`) which differ from the one in use and were not shown before. `settings.tuning` is `{enabled, computed (epoch seconds or null), window_days, max_age_hours}`; the `cache` of a limit row also holds `why` (the measured costs in one line) and `new`. The tuning only recommends; a limit changes
only through the writes below. The provider rules also carry `master_context`, `agent_context` (20,000 to the largest model window of the provider; `null` = the default) and `research_context`. `quota_thresholds` takes `warn_below_pct` and `block_below_pct` (0 to 100, one decimal, block not above warn) and `skip_exhausted` (boolean). Other values and unknown keys give `422`.

When the verified master is on a mid- or light-tier model, its provider row includes `master_model_warning` with the model, tier, expected models and switch command or guidance.

Copilot CLI and OpenCode usage comes from read-only host SQLite stores and is scoped by the project and its registered copies.
`by_provider`, `usage_windows` and chart series include that usage. OpenCode's recorded USD cost includes zero-cost calls.
Copilot's cached account quota may supply `plan`, `resets_at` and `windows` entries with `entitlement`, `remaining`,
`remaining_pct`, `unlimited`, `overage_permitted` and display `detail`. An excluded allowance has a null percentage.
OpenCode reports a null percentage. The quota label is "No published limit" or "Rate limited" when a recent HTTP 429 is recorded.

Task `view` (list form): `progress` `{pct, text, color, source}` (`text` is "—" without a progress signal; `source` is
"reported", "estimate-derived" or "similar" = the estimate is the median time of similar finished tasks; `over` is true past the estimate while the bar stays at 99 %), `parts` (project, estimate with its first value, elapsed/remaining/overdue/ETA by state,
agent elapsed and active time, last updater), `models` `[{label, strong, title}]` (contributing models, or the completing
model with its tier, `strong` for top/deep tiers), `tokens` `{label, title}` or null (e.g. "1k tok (~$0.01)", "~" for
session estimates), `chips` (quality and complexity). A held task has `state` `paused`, `prerelease` (DONE, PRE-RELEASE) or `postrelease` (PAUSED (POST-RELEASE), paused until the next release; `parts` reads "Paused (post-release)"); all three are resumable with `POST /tasks/{id}/resume`.

The `has_task_progress` flag requires a loaded `task_progress` plugin that registered `t-est` and provides `compute_view`. A database left behind by a disabled plugin supplies no progress data. Task and question reads leave the progress database unchanged. When a dashboard write invalidates a snapshot, later requests collect fresh data independently of earlier pending requests. The server publishes agent output and compaction sources together after a successful collection.

The Tasks panel includes `task_loop` when supported by the enabled plugin. A disabled plugin may instead return a disabled reason with empty hints. The optional `warnings` array contains task loop diagnostics, including blocked progress without a reason. It reports the configured `max_parallel` (0 for unlimited), its display `label`, a `reason` when checks are skipped, and current start and wait `hints`. When `task_loop.recurring` is configured it also carries `recurring`: one `{id, title, state ("on"/"off"), last, task (open task number or null), post (inbox post number of an unread question-review nudge or null), next (epoch or null), next_text, due, why}` per entry; the key is absent otherwise. When the recurring entries cannot be read, `recurring_error` carries a fixed "unavailable" text and `recurring` is absent.

The Tasks panel exposes `verification` with `last_verified` (Unix seconds or null), `stale` and `drift` (a list of reasons with agent or task identifiers). Agent rows include available `run_id`, `tasks`, `worker_pid`, `source`, `reason`, `heartbeat_age` in seconds, `wait` details and `drift`, a list of evidence codes (`stale-heartbeat`, `missing-heartbeat`, `future-heartbeat`, `worker-unverified`); a stale heartbeat does not change `state`. Count `RUNNING`, `WAITING` and `FINISHING` as live. Each open task lists its `live_workers` independently of any manual hold. In message details, `can_send` allows delivery to a known recipient even when execution is unverified.

Usage series rows: `{label, epoch, input, cache_creation, output, cache_read, fresh, requests}`; buckets are 15 minutes (24h
with quarter-hour data), 1 hour or 1 day. Heatmap: `rows` (day labels, newest first) and `cells` `[hour, row, fresh, all, requests]`.

## Writes

A write may carry the header `X-SMK-Request-Id` (16 to 64 letters, digits, `-` or `_`). The server records the id before the write and the answer after it, in the state folder, for one day and at most 200 writes. The same id with the same method, path and body returns the first answer and runs nothing; with another request it returns `409` `conflict`. A refusal (4xx) and `503` `busy` free the id. `PATCH /view-settings` ignores it.

A resend also carries `X-SMK-Request-Age`: milliseconds since the first try. An id that is not recorded, of a save first sent before the newest record that was dropped (age or count limit, or a damaged record file), returns `409` `outcome_unknown` and runs nothing.

The page sends one id per save. After a network error, a time-out (60 s), `502`, `503` other than `unavailable`, or `504` it sends the save again after 1 s and 3 s, then offers **Try again** with the same id. It never resends by itself after `503` `unavailable`: that save may have been written. The text stays in its field until the save succeeded.

| Method and path | Body | Result |
|---|---|---|
| `POST /tasks` | `title`, `description`, `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider`, optional `after` (comma-separated references such as `T271, version 11.5.0`) | `201 {task_id, only_provider, ...}`; an invalid dependency, unknown provider or conflicting provider preference gives `422`. Omitting `project` uses the configured default or `(master decides)`. |
| `PATCH /tasks/{id}` | required `version` (the task's `edit_version`; a missing one gives `400`, a stale one `409`), `title`, `description`, optional `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider`, `after` (`""` clears either of the last two fields) | `200`; only never-started open tasks |
| `POST /tasks/{id}/start\|pause\|resume\|prioritize` | none (a non-empty body gives `400`) | `200`; `409` when the task's state does not allow the action (the `actions` list of an open task holds the allowed ones) |
| `POST /tasks/{id}/block-on-question` | `question_id` for an existing open question, or `title` and `text` for a new one | `200`; replaces the task's dependency list. A new question and its wait are written together. The task must be open and eligible for `t-block` |
| `POST /tasks/{id}/close` | optional string `outcome` (`done`, `cancelled`, `superseded`, `duplicate`, `failed`; default `done`) and `result`; other keys or non-string values give `400` | `200` |
| `POST /tasks/{id}/approve-close` | none | `200`; closes an eligible review task with outcome `done` and returns `message` and `outstanding` (open questions, live workers, ledger pause or wait; empty when none). The close is not blocked by outstanding work. Other task states return `409`. |
| `POST /tasks/{id}/reopen` | none | `200`; closed tasks only |
| `POST /agents/{name}/messages` | `run_id`, `mode` from the displayed run and plain `text` | `201` with `message_id` and refreshed history. A changed mode or inactive or replaced run returns `409`. |
| `POST /questions` | `text`, optional `project`, `topic` and `bookmarked` (boolean) | `201` with `question_id`. Omitting `project` uses the configured default or `(master decides)`. `bookmarked: true` saves the bookmark in the same write as the question. A `continuous` key of an older page is accepted and ignored. |
| `POST /questions/{id}/project` | `project`, `revision` | `200` with `question_id`. Saves immediately and posts the new label to the master inbox. |
| `POST /questions/{id}/topic` | `topic`, `revision` | `200` with `question_id`. An empty topic clears the label. |
| `PATCH /questions/{id}/bookmark` | boolean `bookmarked` | `200` with `question_id` and `bookmarked`. Saves the bookmark independently of the conversation revision and inbox. |
| `PATCH /tasks/{id}/bookmark` | boolean `bookmarked` | `200` with `task_id` and `bookmarked`. Works on open, completed and archived tasks, also for the first bookmark of an archived one; same write rules as question bookmarks. The ledger keeps every change; `trace` and `t-trace` leave them out. |
| `PATCH /questions/{id}/title` | `title`, integer `revision` from the detail or panel row, `server_id` | `200` with `question_id`. Renames an open, answered or closed question when the detail has `can_edit_title: true` (not for archived questions). The title is trimmed, single-line, 1–120 printable characters; otherwise `400`. Requires the dashboard origin; a stale `server_id` or `revision` returns `409`. The number, messages, turn, read receipt and inbox are unaffected, the revision advances and the ledger keeps the earlier title in its history. |
| `PATCH /questions/{id}/read` | boolean `read`, integer `revision` from the detail or panel row | `200` with `question_id` and `read`. Saves or clears the author's receipt for the current master message. A stale revision or unavailable receipt returns `409`. The question's turn, conversation revision and inbox are unaffected. |
| `POST /questions/{id}/export` | `revision`, optional `auto` (`on` or `off`) | `200` with `path` (with its folder, relative to the project root; absolute when the project's docs folder lies outside the root), `decisions` (count) and `message`. Omit `auto` for a new one-off file. Including it sets automatic export and returns `decision_export`. |
| `POST /questions/{id}/review` | `action` (`approve` or `redo`), `revision`, `option` (required for individual approval, omitted for `all_pictures`), `note` (required for redo) | `200` with `question_id`. Records the decision and closes the approval question. |
| `POST /questions/{id}/answer` | `answer`, `revision`, `prompt`, `chosen` for versioned prompts, optional revision alone with a legacy answer | `200` for ordinary questions. Picture decisions use `/review`. |
| `POST /questions/{id}/followup` | `text`, optional `revision`; other keys or a non-string `text` give `400` | `200` |
| `POST /questions/{id}/merge` | `other`, `revision`, `other_revision`: merge question `other` into `{id}` (no undo) | `200`; `409` when either question changed or `{id}` is merged; `422` for another project |
| `POST /questions/{id}/split` | `text`, `revision`, optional `title`: a new question with this conversation and `text`; the answer gives its number in `question_id` | `200`; `409` when the question changed; `422` for a bad text or title |
| `POST /questions/{id}/close` | optional `revision`, optional string `reason` for master questions only; other keys give `400` | `200` |
| `POST /questions/{id}/open-path` | `reference` from a message part and `server_id` | `200` with `action` set to `opened` or `revealed` on dispatch to the host desktop. An unmentioned, missing or out-of-scope path returns `404`. A dispatch failure returns `503`. |
| `POST /questions/{id}/scripts/{button}/start` and `.../stop` | `server_id` only; other keys give `400` | `200`. Starts or stops the stored script of a button (see INSTRUCTIONS.md, Script buttons). Requires the dashboard origin. `409` for an unknown button, a stale `server_id`, an inactive question, a refused script, a run already active (the message names it) or nothing to stop. The request carries no command, path or argument. |
| `PATCH /settings` | one or more of `enabled_providers`, `follow_master_only`, `quota_thresholds`, `agent_launch_modes`, `model_tiers`, `ollama_embed_model`, `semantic_docs`, `semantic_questions`, `suggest_doc_consolidations`, `self_compaction`, `safety_net_compaction`, `safety_net_compaction_minutes`, `safety_net_compaction_tokens`, `provider_rules`, `delegation_instructions`, `apply_default_rules` | `200` with the new settings; a `provider_rules.{id}` object may hold `master_context`, `agent_context`, `research_context`, `review_context` (the last two `"max"` or a number), `use_for_reviews` (boolean; one enabled provider stays ticked), `task_loop_enabled`, `instructions`, `complexity`, `low_below_pct` (0 to 100, `null` removes it) and `low_instructions` (text, at most 2000 characters), and only the keys sent change. The provider rows of the `providers` panel carry `low_instructions`, `low_below_pct` and `low_now` ("low now: 8 % left" or empty). The settings have `value_limits` (`min`, `max`, `step` of the percentage fields) and each provider `low_below_saved`; a `low_below_pct` that has no effect (no `low_instructions`, no configured reserve) is refused. |
| `PATCH /view-settings` | `theme` (`light` or `dark`), `layout` (`order`, `hidden`, `opts`, `refresh`), or both | `200` with the saved view and a `dropped` array of JSON Pointers. Each accepted top-level field is replaced. `layout: {}` resets the layout. A non-object body or a patch with no valid settings gives `400`. |
| `POST /providers/{id}/context-limits` | `limits` `{master \| agent \| research \| review: tokens \| "recommended" \| "max" \| null, master_cache \| agent_cache: "5m" \| "1h" \| null}` (the cache lifetime is also written into the host settings file; `null` = no choice, the file key stays; `"max"` for `research` and `review` only, `"recommended"` not for them; `null` = the default) | `200 {message, limits, window}`: saves the limits in the provider rules; `422` for an unknown role, an invalid value or `"recommended"` without a recommendation, nothing is written then. `limits` are the new rows; `window` `{path, old, new}` is the host compaction window a master limit moved, or null (it moves only when the settings file already holds one) |
| `POST /providers/{id}/context-limits-seen` | none | `200 {roles}`: records the current recommendations of the provider as shown (`<state>/context-limits-seen.json`: tokens and time per role); no limit changes. Sent when the Limits dialog opens |
| `PUT /providers/{id}/quota` | `remaining_pct` (0 to 100; a boolean or non-finite value gives `422`; `note` at most 300 characters; `resets_at` up to the year 9999), optional string `window` (`5h`, `daily`, `weekly`, `monthly`, `rolling`, `custom`; another value gives `422`), `resets_at`, `note`; other keys or non-string values give `400` | `200`. A `resets_at` in the past is refused. |
| `DELETE /providers/{id}/quota` | none | `200` |
| `POST /notes/{note_id}/comments` | `text`, `fence` (from the `notes` panel), `server_id` | `201` |
| `POST /kit/upgrade` | `server_id` | `200` |
| `POST /git-setting` | `server_id`, `project` (a key of the `projects` panel), `commit` (boolean), `stamp` of that row | `200` with `message` and `rows` (the `projects` panel after the write): sets that project's `git` value to `commit` or `read-only` and leaves the rest of the settings file byte for byte. `403` from a dashboard that an agent started; `404` for a project without a folder; `409` when the settings file changed since the row was read; `422` for a `deny` value or when there is no settings file |
| `POST /perf` | `server_id`, `page` (8 hex characters), `first`, `all`, `refresh`, `age` (lists of milliseconds, at most 120 each), `timeouts` (`{panel id: count}`, whole numbers), `timed_out` (requests that timed out; one request can name several panels), `errors` (at most 20 `[kind, file, line]`) | `200`; `400` for any other shape (nothing of it is kept), `409` for a stale `server_id`, `413` over the body limit. Needs the same `Host` and `Origin` as other writes; changes no cached data. See the speed log in `INSTRUCTIONS.md` |
| `POST /context/ask-master` | `server_id`, `fence_token` from `context.session_optimization` | `201` with `inbox_post` and `message`, or `409` if the claim cannot be verified or advice no longer applies |
| `POST /hooks/preview` | `server_id`, `host` of a warning with `apply` | `200` with `file`, `new_file`, `add` (hooks by event) and `token`; `409` when nothing of that host can be added |
| `POST /hooks/apply` | `server_id`, `host`, `token` of the preview | `200` with `message` and `backup`; `409` with the reason, also when the file changed since the preview |
| `POST /tools/preview` | `server_id`, `tool` of a hint with `apply` | `200` with `command` and `token`; `409` when that tool cannot be installed from here |
| `POST /tools/apply`, `tool` = `smk-exclude` | the same fields | Runs the fixed exclusion commands for the registered `.smk` folders and checks again; `context.exclude_warning` (`tool`, `text`, `lines`, `command`, `apply`, `editors`: one line per editor which does not skip `.smk`) is null when nothing is open |
| `POST /tools/apply` | `server_id`, `tool`, `token` of the preview | `200` with `message`; the install runs in the background and `tool_hints.last` of the `context` panel shows it; `409` when one is running or the command changed |
| `POST /tools/preview`, kit command | `server_id`, `tool` = `ledger-copies`, `perf` or `task-loop-start` | `200` with `command`, `text`, `token` and `last` (`running`, `exit_code`, `output` of the last run, or null); `409` when the page no longer asks for it |
| `POST /tools/apply`, kit command | `server_id`, `tool`, `token` of the preview | `200` `{message}`; runs in the background, `409` while it runs |
| `POST /context/skip-smk` | `server_id` | `201` with `inbox_post` and `message`, or `409` if no editor misses `.smk` |
| `POST /sqlite/ask-master` | `server_id` | `201` with `inbox_post` and `message`, or `409` if setup is no longer needed |
| `POST /sqlite/leftovers/ask-master` | `server_id` | `201` with `inbox_post` and `message` (the post names path and size of every database marked leftover), or `409` while an earlier such post is unhandled or none is left; no file is changed |
| `POST /sqlite/embeddings/rebuild` | `server_id` | `202` with a queue confirmation in `message`, `409` if the worker is unavailable or already rebuilding, or `503` if Ollama or its embedding model is disabled. |
| `POST /sqlite/consolidations/run` | `server_id` | Check cached local embeddings once. Send up to five unseen groups to the master inbox. Respect excluded pairs and leave daily settings, schedule and documents unchanged. Returns `200` with `status` (`ok` or `partial`), `sent` (zero for no new matches) and `message`. Returns `409` during another manual check and `503` if the scan or delivery is unavailable. |
| `POST /queue/action` | `server_id`, `action` (`cancel`, `retry`, `first`, `hold`, `release` with `job`; `give_up` with `job`; `move` with `job` and `where` = `up`, `down` or `top`; `pause_machine`, `resume_machine` with `machine`; `pause`, `resume`) | `200` `{message}`; needs `Origin` = this server; `409` when the action is not possible. `release` ends only a hold made by hand |
| `POST /server/restart\|shutdown` | `server_id` | `202`; restart first loads the project and API in a separate process without collecting panel data |

Use the full URL-encoded agent `name` and `run_id` from the context panel. Agent message detail returns `run_id`, `running`, `master_online`, `mode` (`live` or `followup`), `tool` (empty for follow-ups), `automatic` and `messages` in send order. Each message has `id`, `time`, `text`, `mode`, `automatic`, `state` and `reason`. A send queues 1–4000 characters of nonblank text, including when the master is offline. An optional `warning` indicates an inbox write failure after the ledger was saved. The master can inspect the queue with `master.py agent-message list`. When `automatic` is true, the foreground launcher resumes after successful exit and records `forwarded` or `failed`. The master records receipts for manual forwarding.

When the detail response has `can_set_project: true`, either side can change a question’s project in any turn, including after closure. The label must be a single line of 1–120 characters. Send `(master decides)` to leave the choice to the master. Project changes advance `revision` without adding a message or changing the turn. Read the new revision before sending an answer or follow-up. A stale revision returns HTTP 409.

An answer or a reply never closes a question. An answered question has `turn: "master"` until the master replies, then `"answered"`. It closes by `POST /questions/{id}/close` (any question that is not closed), `q-done`, supersession, or by itself: once a day the maintenance round closes a question whose last message is the master's and at least `questions.close_after_days` days old (default 7, 0 = off), when nothing is asked of the user, it is no approval, no linked task is unfinished and the user has read it. The detail of such a question has `closure: "auto"` and `closure_days`. A question which an older ledger holds as continuous reads `turn: "answered"` until it is closed. Task details and rows carry `topic`.

With `can_bookmark: true`, a bookmark can be set in any turn, including for archived questions. A merged question has `can_bookmark: false`: its bookmark counts for the question it was merged into. The Questions panel stores its bookmark filter as the boolean `layout.opts.questions.onlyBookmarks` in the view settings. The `exchange_count` includes each initial question or follow-up and counts its reply in the same exchange.

Task lists and `GET /tasks/{id}` carry `bookmarked` and `can_bookmark`. `recent_done` also holds bookmarked completed tasks beyond the latest 50, marked `beyond_recent: true`, including archived ones (`archived: true`, no actions). `GET /tasks/{id}` finds an archived task once it has had a bookmark. The Tasks panel stores its filter as the boolean `layout.opts.tasks.onlyBookmarks`.

The question list returns `preview_lines` from `dashboard.question_preview_lines` (positive integer, default 4). Each open row includes `preview_question`, the first lines of its formatted prompt, and `options`, the available text answer choices. The page also limits wrapped lines to `preview_lines`. The existing `question` and `display_question` fields and the conversation detail retain the full prompt.

Questions with a topic expose `decision_export: {enabled, path, warning}` in the panel and detail responses. `enabled` defaults to false. `path` is the suggested file before activation and the saved file after activation, with its folder (`docs/decisions/decisions-Q12.md`), relative to the project root; it is absolute when the project's docs folder lies outside the root. While only the root file of an earlier version exists, `path` names that file. `warning` describes the last failed write, an earlier copy that could not be removed, or export settings of this topic that are stored for another project or name and not used; otherwise it is an empty string. An enabled export is refreshed by the ledger writer even when no Dashboard is open. A failed export keeps the chat change, leaves the checkbox enabled and retries on the next topic change. Disabling export leaves its file in place.

Question numbers are shared. `starter` and message `side` are `author` or `master`. Only `turn: "author"` has `open: true` and accepts an answer. An author question starts at `master`, moves to `answered` after a plain CLI reply and to `closed` on explicit close. A CLI reply with `--ask` or a CLI reopen moves it to `author`, with the master prompt in `question`. An answer from that turn moves it back to `master`. Author-started questions accept follow-ups in any turn, including while waiting for the master. Each follow-up sets the turn to `master`, advances the revision and posts a new inbox notice. Send the integer `revision` from the detail response to reject stale writes with HTTP 409. Message text must be nonblank and at most 4000 characters. Treat messages as plain text. Projects requiring approvals in chat still require them there.

Task rows include `linked_questions` with each question's numeric `id` and `state` (`open` or `answered`). Opening a link loads the question by number even when the Questions panel selects another project.

Relative picture paths and message links use the question's registered project folder. Pictures must remain inside that folder or the user's Desktop after a project change. Open question rows and details expose `attachment_count` and `link_count` (questions merged into this one or split from it) so a client can refresh explicit attachments and links without a change to the conversation revision.

A message part with `url` is a web address. The `file` route shows a `.md` file only from the folder of a registered project.

The open-path route reloads the question and checks the reference against its saved messages on every click. The path must resolve to an existing file or folder inside the question's project or the dashboard user's home. Scripts, executables, shortcuts and application bundles reveal their containing folder.

`GET /task-loop/nudges` also returns `config` when the task progress plugin is loaded: `interval_seconds`, `stop_gap_seconds`, `inbox_gap_seconds`, `stall_seconds`, `keep_awake` and `require_quota` (`null` when not set). These values are read-only here.

Each Task Loop row has a server-assigned `source`. It is `user` for custom reminders and project-defined schedules, `system` for built-in presets and core services, or `plugin: <name>` for plugin reminders and callbacks. For example, `plugin: task_progress` identifies the task progress plugin. A registered `loop_tick` callback appears as a `special` row with an editable interval in seconds. Use the returned `id` when updating it.

`PATCH /task-loop/nudges` accepts the complete `{rows}` list (at most 200 reminders, or as many as the list already has) and returns the saved rows. Instead of `rows` it takes `{changes, deleted}`: `changes` holds for each changed reminder its `id` and only the changed fields (`text`, `enabled`, `seconds`), and a whole row for a new one; `deleted` lists ids. They are applied to the saved list at the time of writing, so changes of different fields from two pages are both kept. A change without `kind` for a reminder that no longer exists gives `422`. The Task Loop panel saves this way. Omit `source` and `min_seconds` or return them unchanged. Omit a regular reminder or dated task to remove it. Add a reminder with a unique ID matching `custom_[a-zA-Z0-9_-]{1,73}`, text of 1–3500 characters, a boolean `enabled` and a positive integer `seconds`. Schedules with IDs starting with `task:` require at least 300 seconds. Keep fixed triggers unchanged. Special rows cannot be removed or rewritten. The `doc_consolidation` switch writes `suggest_doc_consolidations` in the shared settings. Invalid rows return 422 without saving changes.

`PATCH /settings` accepts a partial map. A provider's value is one mode, which counts for short and long tasks, such as
`{"agent_launch_modes":{"gpt":"native_inherited"}}`, or an object with `short` and/or `long`, such as
`{"agent_launch_modes":{"gpt":{"short":"process"}}}`; the length which is not named keeps its value. Any other key or mode gives `422`.
The Providers panel returns the project's effective map in `settings.agent_launch_modes`, always as
`{"short": MODE, "long": MODE}` per provider. Until the project saves a choice, `gpt` uses `native_fresh` for short and `process`
for long tasks, `claude` uses `process` and all other providers use `auto`, which lets the host choose. A saved value replaces
the default for that provider only. Use `process` for a separate process.
Claude also supports `native_fresh`. Only Codex supports `native_inherited`.
Native requests for a different provider or an unsupported mode fall back to a separate process.
Unknown providers or modes return `422` without saving changes.

`PATCH /settings` accepts a tier value such as `{"model_tiers":{"claude":{"mid":"sonnet, high"}}}`. Use a bare model ID or
append `, auto` to clear the effort. An unknown effort returns `422` with the allowed levels and leaves the saved settings intact.
Submitting the project model and effort removes that tier override. The providers panel includes `default_model_tiers` and
`default_model_tier_efforts` under `settings` so clients can restore those values.

## Server record (`POST /api/v3/record`)

Used by `server` when the server already runs; requires `X-SMK-Key`. The server writes its record and hook config again where they are
missing or name a server that is gone. `other` names the project whose running server holds the record, else `null`.

## Hook calls (`POST /api/v3/hook`)

Used by the hook launchers `hook.sh` and `hook.cmd`; requires `X-SMK-Key` like every `/api/v3` path.

- Request headers: `X-SMK-Hook-Name` (a name of `smk/session/hook_calls.py` `HOOKS`), `X-SMK-Id` (8-64 letters, digits, `-`, `_`; the same
  for every try of one call), optional `X-SMK-Pid` (the caller's process id), `X-SMK-Cwd` (URL-encoded folder;
  the launchers send none: the folder is `PWD` of the environment, which hook.cmd sets),
  `X-SMK-Env-Bytes` (hook.cmd), `X-SMK-Part: out|err` (answer only one part).
- Body: the hook input, byte `0x1e`, then the environment as `NAME=VALUE` entries, each ended by a zero byte (the output of `env -0`).
  With `X-SMK-Env-Bytes: N` the body is the input, one separator byte and the last N bytes as the output of `set` (CRLF lines).
- Answer `200`: body = stdout then stderr of the hook; headers `X-SMK-Rc`, `X-SMK-Out-Bytes`, `X-SMK-Err-Bytes`, `X-SMK-Ms`
  (hook work), `X-SMK-Total-Ms` (server time), `X-SMK-Repeated` (`1`: answered from the result of an earlier try within 300 s).
- `400` for an unknown hook, a bad id or body, a missing environment, or an output of `set` in which a line can be the rest of a value
  (never retried; the launchers go on with `hook_client.py`, which runs a guard itself). A launcher and a server of kit versions
  before and after the change of the body format use different header names and get this answer too.
- `503` when the hook could not run in the server (the launchers retry, then fall back to `hook_client.py`).

## Page (`/v2/dashboard`)

**Filters work in the page.** Selectors, filters, sorting and switches of every panel act on data the page already has, without a request.
A request is made only where that is not possible (search by meaning needs the model, a time range not loaded yet, a longer list than was
read); name the reason in the change. A new panel filter sends rows that carry what it filters on, or one variant per value.

With a project registry the page reads `GET /panels?...&projects=all`. Rows of `context` sub-agents
carry `project_id` and are filtered in the page. The panels that are sums (`usage`, `models`, `sqlite`) carry `by_project`: `{project: fields that differ from the answer of all projects}`, equal to the
answer for `project=KEY`. `context` carries `by_project: {project: {inbox_unread}}`. These variants are computed again when their sources
change, else once a minute. `usage:<range>:*` answers every provider at once: `{range, providers, by_provider, by_work}`, each entry as
`GET /usage/tokens` with `series` by column (`{name: [values]}`).
`by_work[provider][work]` contains `totals`, column-oriented `series` and a `heatmap` with the provider entry shapes.
The work keys are `master`, `tasks`, `reviews`, `research`, `other` and `unknown`. Empty work entries may be omitted.
The Token Usage panel saves its selection in `work`. `all` selects the combined provider entry.

The `tasks` panel has `joint_review` (`{task: {batch, state, start}}`, state `waiting`, `running`, `repair` or `passed`) when the batch list of
joint reviews has tasks. The page shows it as a tag and filters by it with **Joined review only**.
The tag opens the tasks of that batch and its open review faults. When present, `batch_faults` maps batch numbers to lists
of `{id, job, place, text, grade}`. The grades `critical` and `major` block the batch. A `minor` fault stays on the list for later.

The page loads Tabler (Bootstrap 5), Alpine.js, ECharts, SortableJS and marked from `cdn.jsdelivr.net`, each pinned to an exact version
with a `sha384` integrity hash. When a library does not load, the page shows a notice and nothing else; without marked alone, question texts show as plain text. Question messages and previews are Markdown
(`mdRender`): raw HTML shows as text, only `http(s)` and the message's file links are links, and an image becomes its link. Panel order, hidden
panels, panel options and the refresh interval are stored in the browser (`localStorage` key `smk-v2-layout-<project_key>`).
In Tasks, **Show non-closed only** hides **Recently completed**. It is off by default and is the inverse of
**Show recently completed** in panel options (`layout.opts.tasks.showRecent`, default `true`).
The page lists providers only from `GET /meta` and the providers panel; it has no provider names of its own.
The overview row and the tab title count from the panel specs `context`, `questions`, `tasks` and `providers`, which the page
requests also while those panels are hidden.
The colour mode is Tabler's `data-bs-theme` (`localStorage` key `smk-v2-theme`). The initial HTML carries project preferences
for missing browser settings. The theme is set before the stylesheets load and follows `prefers-color-scheme` when no preference is saved.
Changes are also saved to `<state>/dashboard-view-settings.json`. The server drops unknown and invalid entries, including duplicate
panel IDs. The `dropped` array identifies entries by their paths in the request, including original array indexes. When a patch
contains only rejected entries, `error.dropped` contains those paths and the saved view stays as it was. The page removes rejected
entries from the browser's layout and shows one notice with their paths. Project and model filters are stored on the server as
SHA-256 digests. When Web Crypto is unavailable, their labels stay in the browser and the rest of the layout can still sync.

`kit_version` is the version loaded by the running server. `page_version` hashes the installed kit version and the contents of `index.html`,
`app.js` and `app.css`. The HTML embeds the same value in `meta[name="smk-page-version"]` and attaches it to the asset URLs. The page and local assets carry `Cache-Control: no-store`.
An install in progress keeps serving the last cached page and assets.
`restart_error` reports a failed automatic restart or a temporary `Dashboard restart postponed (busy)` notice while the one-minute load exceeds `tooling.max_load`. It is empty otherwise. The visible page checks `/meta` at most once a minute in addition to checking panel responses.
It reloads on a changed page version or server id once per pair per tab, delaying for open dialogs or unsaved input.

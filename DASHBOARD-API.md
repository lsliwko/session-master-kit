# Dashboard REST API v2

The dashboard server (`session-master-kit/dashboard.py`, `http://127.0.0.1:PORT`) serves a versioned JSON API under
`/api/v2` and a page that is a thin client of it, served at `/v2/dashboard`; `/`, `/index.html` and `/v2` answer `302` to that address, and the assets stay under `/v2/assets/`. `/api/server-id` (a liveness probe used by the
`dashboard` command) and the favicon stay; every other path answers `404`.

See the [dashboard architecture](ARCHITECTURE.md#dashboard), [route table](session-master-kit/smk/dashboard/api_routes.py) and [v2 contract tests](tests/default/test-kit-dashboard-v2.py).

## Project selection

Without an explicit port, the launcher checks for a running local dashboard, then a verified shared dashboard listing this installation, before trying the project's last bound port or the first free port from 8765. The [migration instructions](INSTRUCTIONS.md#several-projects-on-one-machine) cover projects with independent `home` entries.

`GET /meta` returns `machine_home` (the serving installation ID) and `machine_projects` (installation IDs mapped to full names). With multiple installations, `projects` also includes these `machine:` IDs alongside local keys. Use IDs from the latest response. A unique folder name is accepted as a shortcut when it does not conflict with a local key. Missing or ambiguous projects return HTTP 400.

For another installation, use `GET /panels?ids=context,tasks,questions&project=ID`, `GET /panels/context?project=ID`, `GET /tasks?project=ID` or `GET /questions?project=ID`. These read-only summaries include the selected lock's `master`, ledger text and status in `open`, up to 20 tasks in `recent_done` and previous or author-started questions in `other`. Detail reads and writes by number stay with the owning installation. An unscoped request uses the serving ledger. The following filters apply within that ledger.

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

Index queries take `project=KEY` or `project=all`. A combined query returns
labelled text and a `projects` array with each project's response. The limit
applies per project. Index status takes one optional key, and updates take one
optional `project` in the JSON body. MCP searches accept the same query selector.

## Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v2` |
| Success (read) | `200 {"ok": true, "data": ..., "version": "<etag>"}` with header `ETag: <etag>` for JSON data; question pictures and file previews send raw content |
| Success (write) | `200`, `201` (created) or `202` (accepted) `{"ok": true, "data": ...}` |
| Error | `{"ok": false, "error": {"code": "<code>", "message": "<text>"}}`; file preview path refusals use plain text |
| Conditional read | `If-None-Match: <etag>` -> `304` without a body when the data has not changed |
| Write body | JSON object, at most 16384 bytes, `Content-Type: application/json`; an empty body counts as `{}` |
| Connections | 16 concurrent requests, 10 s idle timeout and 20 s read budget. Excess connections close before dispatch. |
| JSON responses | Up to 16 MiB after encoding. Ask for fewer panels or items if the response is too large. |
| Query | At most 16384 characters and 100 fields. Four concurrent index workers, each with an 8 MiB response limit. |
| Host | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` (else `403`; DNS-rebinding guard) |
| Write Origin | when sent on a write request, `Origin` must be this server (else `403`) |
| Protected actions | `POST /server/*`, `/kit/upgrade`, `/sqlite/ask-master`, `/sqlite/embeddings/rebuild`, `/sqlite/consolidations/run`, index updates, note comments and opening a question path need `Origin` = this server and `server_id` from `GET /meta` in the body |
| Caching | every answer carries `Cache-Control: no-store` |

Error codes and statuses:

| Status | Code | When |
|---|---|---|
| 400 | `bad_request` | invalid id, JSON, query value or unknown body key |
| 403 | `forbidden` | foreign Host or Origin, server control without the dashboard origin |
| 404 | `not_found` | unknown resource, task, question, provider, panel, agent or database |
| 405 | `method_not_allowed` | known path, other method; `Allow` header lists the methods |
| 408 | `timeout` | request body read timed out |
| 409 | `busy` | another index update is in progress |
| 409 | `conflict` | stale `version` or `server_id`, task not open (or open, for `reopen`), server restarting, or an index that belongs to another project or requires a full update |
| 413 | `too_large` | body over 16384 bytes |
| 415 | `unsupported_media_type` | non-empty body without `Content-Type: application/json` |
| 422 | `unprocessable` | the action was refused by its validation (empty title, blank answer, ...) |
| 500 | `internal_error` | unexpected failure. Match the reference with the local dashboard log. |
| 503 | `busy` | a question write could not acquire a lock before saving. Keep the draft and try again later. |
| 503 | `unavailable` | a question save could not be confirmed, a helper command could not run (restart startup check, comment command, index search), index workers are busy, or a JSON response is over 16 MiB |

Question saves wait up to 2 seconds for each lock. If the 20-second writer deadline expires without confirmation, keep the draft and check the latest questions before sending again. Never retry automatically. Once the ledger confirms the save, the response keeps its normal success status even if the inbox or view update fails. In that case the response message includes the saved question number and a warning.

## Reads

If another operation holds the inbox lock, dashboard snapshots return `null` for `inbox_unread` on master and agent rows. Treat this as unavailable. Task rows remain available. Recurring question schedules that need the inbox report `recurring_error` until a later snapshot can read it.

| Method and path | Data |
|---|---|
| `GET /meta` | page bootstrap: `project`, `project_key`, `kit_version`, `server_id`, `page_version`, `restart_error`, `repository_url`, `refresh_seconds`, `providers` `[{id, label}]` (provider registry order), `panels` `[{id, title}]`, `usage_ranges` `[{id, label}]`, `task_categories`, `task_priorities`, `task_outcomes`, `quota_windows`, `complexity_levels`, `has_task_progress` |
| `GET /view-settings` | saved project view preferences (`theme`, `layout`), or `{}` if none |
| `GET /task-loop/nudges` | Effective project reminders as `{rows: [{id, kind, source, text, enabled, seconds, timing, title?}]}`. The kind is `reminder`, `task` or `special`. A fixed trigger or window has `seconds: null`. |
| `GET /panels?ids=a,b&known=a=<v>,b=<v>` | aggregate read: `{generated_at, server_id, page_version, restart_error, panels: {spec: {version, data}}}`; a panel whose `known` version is current comes back as `{version, unchanged: true}` without data. Default `ids`: every panel but `usage`. A request for live panels only (`context`, `tasks`, `questions`, `processes`, `locks`) answers without the session statistics: the context token figures are the last recorded ones. A full read within 2 s reuses the live part. The page asks for the live panels first, then for the rest plus `context` |
| `GET /panels/{spec}` | one panel's data |
| `GET /usage/tokens?range=24h\|7d\|14d\|30d&provider=all\|<id>` | token usage: `{range, provider, providers, bucket, series, totals, heatmap}` |
| `GET /tasks` | `{open, recent_done, projects, in_review, ready_to_merge}` (list form, without `history`, `fields`, `task`, with `view`, see below; `in_review` counts open tasks in review, `ready_to_merge` counts review tasks with an empty `outstanding` list. The list appears on task rows and details and names open questions, registered workers, pauses and waits) |
| `GET /tasks/{id}` | one task (`12` or `T12`) with `history`, `fields`, `open`, `cli` (progress command) and `trace` (the `t-trace` data: `timeline`, `agents`, `files`, `release`, `missing`; null when the task has no ledger events). For answered questions missing from the live list, `archived_question_projects` maps archived question numbers to their project names. |
| `GET /tasks/{id}?view=current` | The dialog reads current fields, progress and actions without `history` or `trace`. The first recorded start and older notes become available on expansion. |
| `GET /tasks/{id}?view=history` | A fresh dialog with the task trace and up to 20 progress reports. Replace the whole dialog record on success. A concurrent change during the progress scan returns `409` and the section can be reopened to retry. |
| `GET /questions` | `{open, other, preview_lines}` for this endpoint and the Questions panel. Both lists include `topic`, `bookmarked`, `can_bookmark` and `exchange_count`. Only `open` contains questions awaiting the author, including `has_pictures`, `approval`, `preview_question` and `options`. `other` holds author threads and closed summaries, including bookmarked archives. |
| `GET /questions/search?q=...` | `{items}` containing ranked question matches across titles, topics, project labels, question/task references and saved messages (including archives). Each item includes `id`, `title`, `topic`, `project`, `turn` and a matching text `snippet`, plus `project_id` for registered projects. Supply one nonblank query of up to 4000 characters and optionally `project=KEY` for a registered project in the serving ledger. Keyword search always runs. It ranks distinct matching words, then phrase matches, title/topic matches and descending question number. With qualifying local embedding matches, the search combines BM25 and semantic ranks as described below. |
| `GET /questions/{id}` | one open, answered or archived question (`3` or `Q3`) with `starter`, `turn`, `topic`, `revision`, `bookmarked`, `can_bookmark`, `exchange_count`, ordered `messages` (each has `side`, `time`, `text`), `open`, `pictures`, `earlier_pictures`, `earlier_picture_count`, `picture_round`, `has_pictures`, `approval` and, when open, `options` (quick answers parsed from `(a) ...`) and `cli`. Candidate pictures include an `option` letter. `pictures` lists only the pictures that are new in the newest round (`new: true`, `round`: the round number, 1 before the first author answer); `earlier_pictures` lists the metadata of the others (`new: false`, `round` when known) without loading them, `earlier_picture_count` is their number and `has_pictures` is true when either list is not empty. A picture-approval question lists every option in `pictures`. All pictures keep their stable `index` for `GET /questions/{id}/pictures/{index}`. A review message includes `decision` with `action`, `note` and, for individual approvals, `option` and `picture`. When `all_pictures: true`, a single approval covers the set and the decision lists its filenames in `pictures`. |
| `GET /questions/{id}/pictures/{index}` | original raster bytes with the matching image content type, `nosniff` and `no-store`; unavailable pictures or indices return `404` |
| `GET /questions/{id}/file?reference=...` | URL-encode the exact `reference` from a question message part. Returns UTF-8 plain text (including HTML and SVG source), PNG/JPEG/GIF/WebP bytes, or a plain-text folder listing of up to 1,000 visible names. Hidden or secret-like paths, missing files, out-of-scope paths and references absent from the question return `404`. Unsupported files and files over 8 MiB return a plain-text explanation. Responses use `nosniff` and `no-store`. |
| `GET /inbox?filter=all\|unread\|read&limit=N` | inbox posts newest first: `{items: [{id, ts, from, to, text, project_id, unread, corrupt}], counts: {all, unread, read}, total, filter, limit}`; `unread` = posts after the read cursor (the master line's `inbox_unread`); `limit` 1-500 (default 50), `total` = posts matching the filter; 400 on a bad `filter` or `limit`; read-only, never moves the cursor |
| `GET /compactions?session=master\|agent:NAME&limit=N` | compaction history of the master (default) or of a running sub-agent, loaded when the Dashboard's compaction count is clicked: `{session, provider, summary, entries, truncated}`. `entries` are newest first, at most `limit` (1 to 1000, default 100); each has `timestamp`, `pre_tokens`, `post_tokens`, `reduction_tokens`, `reduction_pct`, `trigger` (`automatic`, `manual` or `null`), `duration_ms` and `approximate` (sizes read from the nearest Codex token counts); unknown values are `null`. `summary` has `count`, `measured` (entries with both sizes), `avg_pre_tokens`, `avg_post_tokens`, `total_reduction_tokens` and `approximate`. `400` for a bad `session` or `limit`, `404` when the provider keeps no history for the session. No transcript text is returned |
| `GET /agents/{name}/output` | recent agent messages and status text, known tool names and result lengths. Tool arguments and result bodies are omitted. Messages and status files can contain private text. |
| `GET /agents/{name}/messages?run_id=...` | forwarding mode, availability and message history for one run. Omitting `run_id` selects the current registration |
| `GET /sqlite/consolidations` | `{entries}` lists document consolidations recorded by the master on successful task completion, newest first, including archived tasks. Each entry has `task` (number), `ts`, `master`, `kept` (retained path), `sources` (array of paths), `result` and `project_id`. Use `?project=KEY` to filter. Suggestions and ordinary completions are excluded. A ledger read failure returns `503`. |
| `GET /sqlite/databases/{name}` | one database with tables, indexes and recent queries; `status` is `ok`, `warn` or `error` and `status_reasons` holds one sentence per reason (also in the `sqlite` panel rows) |
| `GET /kit/update` | installed and latest kit version, queued upgrade task |

The task list includes up to 50 recent completions. Use `GET /tasks/{id}` to read an older completed task still in the current ledger. The same lookup supports `POST /tasks/{id}/reopen`. A missing task returns `404`. A failure reading older completions returns `503`.

Question summaries and details retain `tasks`, the task numbers recorded on the question itself. Use `linked_tasks` to include later links. Each entry has a task `id` and a `source` of `provenance` for an original reference or `link` for a later `t-link`. An empty array means no links. A `null` value means the link index was unavailable. A dependency alone belongs in `blocking_tasks` on question detail.

When the current closure was recorded by `q-done`, the question carries `"closure": "master"`. Earlier records may omit this field. Absence alone does not establish a user decision.

Question detail and panel rows include `master_replied`. A master reply can leave `turn` set to `author` when it includes a new decision. The dashboard shows the reply as Answered and keeps the author's choices available.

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

Panel specs: `context`, `efficiency`, `providers`, `task-groups`, `agents`, `models`, `activities`, `tasks`, `questions`, `notes`,
`processes`, `locks`, `savings`, `sqlite`, `refusals`, `test-timings`, `ledger`, and `usage:<range>:<provider>` (same data as `GET /usage/tokens`). Versions are
content hashes, so a client that sends its known versions gets only the panels that changed.

For independent refreshes, request live panels such as `GET /panels?ids=tasks,questions,context,ledger` and
`GET /panels?ids=sqlite` separately from the usage charts. These reads can finish while statistics are still loading.
Group both charts for the same project in one request, for example `GET /panels?ids=usage:24h:all,usage:7d:all`.
Concurrent statistics requests share a calculation until a write invalidates it. Completed snapshots can be reused for two seconds.

The `sqlite` panel tracks `shared_objects_cache.sqlite` across project filters. This temporary database holds one verified ledger snapshot shared by the dashboard and question writers. Its `facts` table starts empty and the dashboard removes the file on shutdown. `GET /sqlite/databases/shared_objects_cache.sqlite` returns metadata and counts without the cached contents.

The `sqlite` panel returns `suggest_doc_consolidations` (boolean, default `true`). Send `{"suggest_doc_consolidations":false}` to `PATCH /settings` to turn off daily suggestions without changing search settings. The task loop compares cached local embeddings and sends up to five unseen groups of similar documents per day to the master's inbox for review. Only verified duplicates should be removed. Preserve unique guidance. The scan never edits documents.

The `sqlite` panel exposes `semantic_docs` and `semantic_questions` as independent booleans, both defaulting to `true`. `PATCH /settings` accepts either or both. Each switch enables hybrid search when available. Keyword search is always on.

**Force rebuild embeddings** queues one pass over eligible Markdown and all Questions, including archives. The worker uses the configured local model for both sources even if a search switch is off. It skips cached vectors and replaces each batch after successful inference. Search settings stay unchanged. The panel exposes `embedding_rebuild.running` and a completion or failure message in `embedding_rebuild.message`.

The `sqlite` panel includes `question_search` with `mode` (`keyword` or `hybrid`), `model` and `note`. It reflects the last eligible search and current provider availability. The note explains how to enable local embeddings when keyword search is in use.

When `question_search.needs_setup` is true, **Ask Master for installation** sends a request to the master inbox to set up local Ollama and an embedding model. The dashboard leaves installation and configuration to the master. The button stays hidden when both switches are off, while verification is pending or the search is temporarily busy.

With Ollama and `semantic_questions` enabled, `GET /questions/search` can find paraphrases even without shared words. The item format stays the same. If `general_settings.ollama_embed_model` is absent, the kit uses `qwen3-embedding:4b-q8_0`. Send `{"ollama_embed_model":""}` to `PATCH /settings` to disable embeddings. Questions and hybrid docs search fall back to keyword search if the model is blank, unavailable or tagged as remote, or the address is outside loopback.

When local embeddings find related conversations, the search ranks all keyword matches using BM25 (`k1 = 1.2`, `b = 0.75`). Each conversation in the selected project scope counts as one document, including archived conversations and those with no matching words. BM25 ties retain the original keyword order. The semantic list contains up to five distinct conversations ranked by cosine similarity, with higher question numbers first on ties.

Equal-weight reciprocal rank fusion adds `1 / (60 + rank)` for each list containing the question, with ranks starting at 1. Higher totals come first. Ties favor BM25 order. Every keyword match keeps its snippet and each question appears once. Exact question IDs such as `Q2` bypass embeddings. Disabled, unavailable, failed or empty semantic searches return the original keyword results in their original order.

When `PATCH /settings` changes the active embedding model, it wakes the background worker without waiting for indexing to finish. After any current batch, the worker scans Questions (including archives) if `semantic_questions` is enabled and eligible Markdown files in the docs folder if `semantic_docs` is enabled. It reuses cached embeddings when the text, installed model name and digest match. Each background batch has a 15-second budget. Interactive Docs and Questions searches allow five seconds for semantic ranking before falling back to keyword results. Clearing the model stops further batches.

During a scan, the `sqlite` panel returns `docs_scan` with `processed` and `total` file counts. The total is `null` while gathering files. Progress updates on normal panel refreshes. When idle or disabled, `docs_scan` is `null`.

### Optional live Docs reports

When a result helps, use the command printed after the search. In `python3 -I session-master-kit/doc-search.py useful TOKEN N`, replace `N` with the section number counting from 1 in the displayed order. Submit at most one report per search. The command uses the original ranks and makes no model request. Skip it if nothing helped or you are unsure.

The SQLite panel's `docs_usefulness` field counts successful hybrid searches offering feedback (`eligible`), accepted `reports` and `coverage_pct` (reports divided by eligible searches). The field is `null` until an eligible search runs. CLI, MCP and dashboard Docs queries qualify when the requested limit is at least three and both rankings are available. Keyword-only searches, fallback results and benchmark queries are excluded.

For each report, the first occurrence of the selected file among each ranking's first three sections determines the outcome. Hybrid alone earns a `wins` count, BM25 alone a `losses` count and both or neither a `ties` count. Unanswered searches remain unmeasured. Agents can only rate displayed documents. With three results, a hybrid miss cannot be reported. Request more results (for example `-k 6`) to include lower-ranked sections. These voluntary reports describe the reported sample and do not estimate overall accuracy.

The state file `docs-usefulness.json` stores cumulative counts by project, a signing key and a fixed 256-bit duplicate guard. It stores no query, path, rank pairs, tokens or event log. Reports may arrive in any order for the latest 256 eligible searches per project. Duplicate and expired reports fail explicitly.

### Docs benchmark

To compare retrieval methods, build the [docs index](#code-and-docs-indexes) and put labeled queries in the home project's `tools/rag/eval/doc-search-cases.json`.

```json
[
  {"query": "restore defaults", "expected": [{"path": "docs/settings.md", "contains": "Reset preferences"}]}
]
```

The background worker scores the same queries with BM25, local semantic search and hybrid search. A query counts once if any of the first three results matches an expected path and contains the associated phrase in the heading or displayed 1,500-character excerpt. The phrase match ignores case. Multiple expected answers are alternatives. The worker checks for changes every 15 minutes and runs model comparisons after the embedding queue drains. It uses the existing index and never records live search text.

The `sqlite` panel reads the cached `docs_benchmark` aggregate. The object contains `total`, `measured_at` (UTC), `model`, `note`, and a `{hits, pct}` pair per method under `keyword`, `semantic` and `hybrid`. `vs_bm25` counts `wins` (only hybrid hits), `losses` (only BM25 hits) and `ties` (both hit or both miss) across the same `total` labeled queries. An incomplete model run leaves both model scores and `vs_bm25` `null`. A measured zero remains visible. A missing or invalid index or malformed fixture returns only a diagnostic `note`. The whole field is `null` without a fixture or when filtering by another project.

The live `ledger` panel returns `{files}` with one row per ledger. The serving ledger covers all project labels.
Each row includes an opaque `id` and a display `name`. Open `GET /ledgers/{id}/file` to read the active JSONL file as plain text.
The dashboard streams the file up to its size at open. The route accepts no query parameters. Only the configured ledger is
available, subject to the dashboard's path restrictions. Missing files and unknown IDs return `404`.

All metrics below belong to the individual file. `active_bytes` measures the current JSONL file.
`lines` counts revisions across all segments. `snapshot_mtime` is the UTC modification time of the latest verified snapshot file.
`since_snapshot` counts subsequent revisions, including any sealed after that snapshot. Both snapshot fields are null without a verified snapshot.
`lines_per_second` divides that count by `interval_s` through collection time. Before the first snapshot the interval starts at revision one's
timestamp and the count excludes that first line. Missing timestamps and nonpositive intervals give null rates.

`samples` counts the latest available outer file lock acquisitions, up to `sample_limit` (128) per ledger in this state directory.
`wait_avg_ms` and `wait_p95_ms` cover the file lock attempt through acquisition. `hold_avg_ms` and `hold_p95_ms` cover acquisition through
release. Percentiles use nearest rank. All four are null without samples. The ledger wrapper records pairs after release on a best-effort basis.
Timeouts, nested calls, thread and master guards, direct lock users and writers in other state directories are outside this sample.

`task-groups` returns `{rows, totals}`. `totals.daily` and `totals.weekly` hold `measured` (`tokens`, `runs`), `estimated` (`tokens`, `rows`), `duplicates` (`tokens`, `rows`, `reasons`: text -> `{rows, tokens}`), `unassigned` (`tokens`, `runs`, `master_tokens`), `assigned.tokens` and `total` (= measured + estimated = assigned + unassigned), for the project filter of the request.
`refusals` returns `{groups: [{project_id, agent, events: [{time, tool, gate}]}]}` with the newest refusal first within each group.
`test-timings` returns `{rows: [{project_id, time, source, name, duration_s, result, ...}]}` in descending start-time order.
`savings` returns `{savings: {...}, note}` with advisory counts and estimated `potential_tokens` and `potential_usd`. The dollar estimate is null when cost coverage is incomplete or unavailable.
`source` is `local_pack`, `ci_pack`, or `ci_job`. Pack rows include `platform`, `python` and `counts` (`pass`, `fail`, `skip`).
CI job rows include `id`, `run_id` and `workflow`. Both panels support direct and aggregate reads without scanning session statistics.

Rows in `context.subagents`, `tasks.open` and `processes.rows` include `devices`, a sorted array of distinct device labels (empty when unused).
Open tasks combine the devices of all linked running agents. The Processes panel also returns `busy_devices`, for example
`[{"device":"Tablet","agents":["check","verify"]}]`, scoped to the selected project.

An agent row in `processes.rows` can include `workers` for that run. Each entry has `id`, `label`, `device` (display label), `task`, `state` and `heartbeat` (Unix seconds).
Active workers with available controls also carry `action` (`pause` or `continue`), based on the current manual request. A device hold or a terminal or stopping worker suppresses the control.
The Processes panel also includes `worker_capacity` for allowed devices. Each entry has `device` (config key), `label`, `used`, `max_workers`, `paused` and `until` (Unix seconds or null).
Reservations include paused and frozen workers. They are shared across projects in the same state directory, so project filtering affects agent rows only.

The running agent count and Context panel include active native children that the kit discovers on Codex, Claude Code and
Antigravity. Discovery is unavailable for other providers. Processes also lists recent completed,
cancelled and uncertain children when **Running only** is off. Native rows include `provider`, `native_id`, `native_path`
(empty when unavailable) and `state`. An exact provider and agent ID joins a registration. For the current owner
and parent thread, a unique explicit agent path or matching brief name within the project can also join a registration.
Visible registrations take precedence over archived attempts. An ID found only in the archive stays hidden. Verified worker
and final registry states take precedence. Native discovery supplies no PID, output link, transcript text or worker controls.
It leaves the registry, scheduling and worker capacity unchanged. The Finished list keeps the 50 most recent completions
across registered and native jobs. It uses registry end or exit times and native completion timestamps when available.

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
Each other row of `context.subagents` has its context (`last_tokens`, `peak_tokens`, `soft`, `cap`), `tokens_total` /
`tokens_fresh` (null when unknown), `effort` (observed or selected reasoning effort when known), `work_dir` with `work_dir_size`, and `tasks` `[{id, title}]` (the tasks it was registered for; the title is empty
when the task is no longer open).
`context` and each row with a gauge carry `compaction_count` for that session (`0` for a readable transcript with no compactions,
`null` when the count is unavailable) and `last_compaction` (`null` or `{timestamp, pre_tokens, post_tokens}` with `null` for unknown fields).
The timestamp is ISO 8601 and the sizes are token counts. Claude and Codex transcripts supply the count when readable. Kit `post`
compaction hook records supply a fallback for the matching session. A row with a history also has `compaction_key` (`master` or
`agent:<name>`), the value for `GET /compactions`; it is `null` without one.
`context.fast_copies` is `{state, reason}`: `state` is `on` (agent copies of the project are copy-on-write clones), `off` (full copies; `reason` says why, for example the copies folder is on another volume, the file system cannot clone, or the platform is Windows) or `unknown` (the check could not run, or has not finished after a start); `reason` is an empty string for `on`. It comes from a real clone of one temporary file from the state folder into the copies folder, cached per pair of volumes for four hours and run in the background. `dashboard.py --json` carries the same object under `context`.

Agent usage rows include `efforts` when at least one reasoning effort was recorded in the displayed window.

Providers panel: `{settings, providers, by_provider, usage_windows}`. `providers` holds one row per registered provider in
registry order: the provider's settings (`enabled`, `detected`, `is_master`, `model_tiers`, `quota`, rules, ...) plus
`model_tier_efforts` (tier to effort, with an empty string for Auto), `effort_levels` (CLI levels), `effort_levels_by_model`
(model IDs with a more specific set of levels), `offered_models` (an offline availability list, empty when unavailable),
`models` (model names with an availability signal, or the built-in tier map) and `models_note` (where the list comes from,
e.g. "Built-in tier map, not verified for this account (...)"), both from the provider availability renderer, and
`quota_view` `{known, used_pct, left_pct, color, label, details, show_details}` (`label` such as "1% used · 99% left"), and `model_limits`: one row
per model of the provider that has a tuning entry, `{model, hard, soft, source, window, recommended, recommended_soft, matches,
cost_change_pct, recommendation}` or, without a recommendation, `{model, hard, soft, source, window, reason, recommendation}`. `hard` and
`soft` are the limits the hooks use for the model (`source`: `applied`, `provider`, `tuned` or `configured`); `recommended*` is the proposal of the
context tuning, `matches` is true when both equal the current limits, `cost_change_pct` is the change of the cost per request against the
current hard limit (null when unknown). The tuning only recommends; a limit changes only through the write below. The provider rules also
carry `master_context` (provider-wide hard limit), `master_soft` (provider-wide soft limit) and `agent_context`; they apply to models without
a limit of their own.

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

The Tasks and Processes panels expose `verification` with `last_verified` (Unix seconds or null), `stale` and `drift` (a list of reasons with agent or task identifiers). Agent rows include available `run_id`, `tasks`, `worker_pid`, `source`, `reason`, `heartbeat_age` in seconds, `wait` details and `drift`, a list of evidence codes (`stale-heartbeat`, `missing-heartbeat`, `future-heartbeat`, `worker-unverified`); a stale heartbeat does not change `state`. Count `RUNNING`, `WAITING` and `FINISHING` as live. Each open task lists its `live_workers` independently of any manual hold. In message details, `can_send` allows delivery to a known recipient even when execution is unverified.

Usage series rows: `{label, epoch, input, cache_creation, output, cache_read, fresh, requests}`; buckets are 15 minutes (24h
with quarter-hour data), 1 hour or 1 day. Heatmap: `rows` (day labels, newest first) and `cells` `[hour, row, fresh, all, requests]`.

## Writes

| Method and path | Body | Result |
|---|---|---|
| `POST /tasks` | `title`, `description`, `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider`, optional `after` (comma-separated references such as `T271, version 11.5.0`) | `201 {task_id, only_provider, ...}`; an invalid dependency, unknown provider or conflicting provider preference gives `422`. Omitting `project` uses the configured default or `(master decides)`. |
| `PATCH /tasks/{id}` | required `version` (the task's `edit_version`; a missing one gives `400`, a stale one `409`), `title`, `description`, optional `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider`, `after` (`""` clears either of the last two fields) | `200`; only never-started open tasks |
| `POST /tasks/{id}/start\|pause\|resume\|prioritize` | none (a non-empty body gives `400`) | `200`; `409` when the task's state does not allow the action (the `actions` list of an open task holds the allowed ones) |
| `POST /tasks/{id}/block-on-question` | `question_id` for an existing open question, or `title` and `text` for a new one | `200`; replaces the task's dependency list. A new question and its wait are written together. The task must be open and eligible for `t-block` |
| `POST /tasks/{id}/close` | optional string `outcome` (`done`, `cancelled`, `superseded`, `duplicate`, `failed`; default `done`) and `result`; other keys or non-string values give `400` | `200` |
| `POST /tasks/{id}/approve-close` | none | `200`; closes an eligible review task with outcome `done` and returns `message` and `outstanding` (open questions, live workers, ledger pause or wait; empty when none). The close is not blocked by outstanding work. Other task states return `409`. |
| `POST /tasks/{id}/reopen` | none | `200`; closed tasks only |
| `POST /workers/{id}/pause\|continue` | none | `202` with `worker_id` and message when the controller request is recorded. The Processes panel reports the observed worker state. A terminal or stopping worker, or continuation during a device hold, returns `409`. |
| `POST /agents/{name}/messages` | `run_id`, `mode` from the displayed run and plain `text` | `201` with `message_id` and refreshed history. A changed mode or inactive or replaced run returns `409`. |
| `POST /questions` | `text`, optional `project`, `topic` and `bookmarked` (boolean) | `201` with `question_id`. Omitting `project` uses the configured default or `(master decides)`. `bookmarked: true` saves the bookmark in the same write as the question. |
| `POST /questions/{id}/project` | `project`, `revision` | `200` with `question_id`. Saves immediately and posts the new label to the master inbox. |
| `POST /questions/{id}/topic` | `topic`, `revision` | `200` with `question_id`. An empty topic clears the label. |
| `PATCH /questions/{id}/bookmark` | boolean `bookmarked` | `200` with `question_id` and `bookmarked`. Saves the bookmark independently of the conversation revision and inbox. |
| `PATCH /questions/{id}/read` | boolean `read`, integer `revision` from the detail or panel row | `200` with `question_id` and `read`. Saves or clears the author's receipt for the current master message. A stale revision or unavailable receipt returns `409`. The question's turn, conversation revision and inbox are unaffected. |
| `POST /questions/{id}/export` | `revision`, optional `auto` (`on` or `off`) | `200` with `path` (relative to the project root), `decisions` (count) and `message`. Omit `auto` for a new one-off file. Including it sets automatic export and returns `decision_export`. |
| `POST /questions/{id}/review` | `action` (`approve` or `redo`), `revision`, `option` (required for individual approval, omitted for `all_pictures`), `note` (required for redo) | `200` with `question_id`. Records the decision and closes the approval question. |
| `POST /questions/{id}/answer` | `answer`, optional `revision`; other keys give `400` | `200` for ordinary questions. Picture decisions use `/review`. |
| `POST /questions/{id}/followup` | `text`, optional `revision`; other keys or a non-string `text` give `400` | `200` |
| `POST /questions/{id}/close` | optional `revision`, optional string `reason` for master questions only; other keys give `400` | `200` |
| `POST /questions/{id}/open-path` | `reference` from a message part and `server_id` | `200` with `action` set to `opened` or `revealed` on dispatch to the host desktop. An unmentioned, missing or out-of-scope path returns `404`. A dispatch failure returns `503`. |
| `PATCH /settings` | one or more of `enabled_providers`, `follow_master_only`, `quota_thresholds`, `agent_launch_modes`, `model_tiers`, `ollama_embed_model`, `semantic_docs`, `semantic_questions`, `suggest_doc_consolidations`, `provider_rules`, `delegation_instructions`, `apply_default_rules` | `200` with the new settings; a `provider_rules.{id}` object may hold `master_context`, `master_soft` (`null` removes it; at most `master_context`), `agent_context`, `task_loop_enabled`, `instructions`, `complexity`, `low_below_pct` (0 to 100, `null` removes it) and `low_instructions` (text, at most 2000 characters), and only the keys sent change. The provider rows of the `providers` panel carry `low_instructions`, `low_below_pct` and `low_now` ("low now: 8 % left" or empty) |
| `PATCH /view-settings` | `theme` (`light` or `dark`), `layout` (`order`, `hidden`, `opts`, `refresh`), or both | `200` with the saved view and a `dropped` array of JSON Pointers. Each accepted top-level field is replaced. `layout: {}` resets the layout. A non-object body or a patch with no valid settings gives `400`. |
| `POST /providers/{id}/context-limits` | `models` `{model: {hard, soft} \| {recommended: true}}` | `200 {message, models, windows}`: makes the limits active for each model (applied limits win over the provider-wide ones and need no enabled tuning); `422` for invalid limits (not positive whole numbers, soft above hard, hard above the model window) or `recommended` without a recommendation, nothing is written then. `models` are the new `model_limits` rows; `windows` `[{path, model, old, new}]` lists the Claude native compaction windows that were moved (only when the settings file already holds one for the model) |
| `POST /providers/{id}/context-limits-seen` | none | `200 {models}`: records the current recommendations of the provider's models as shown (`<state>/context-limits-seen.json`: provider, hard, soft, time); no limit changes. Sent when the Limits dialog opens |
| `PUT /providers/{id}/quota` | `remaining_pct` (0 to 100; a boolean or non-finite value gives `422`), optional string `window` (`5h`, `daily`, `weekly`, `monthly`, `rolling`, `custom`; another value gives `422`), `resets_at`, `note`; other keys or non-string values give `400` | `200` |
| `DELETE /providers/{id}/quota` | none | `200` |
| `POST /notes/{note_id}/comments` | `text`, `fence` (from the `notes` panel), `server_id` | `201` |
| `POST /kit/upgrade` | `server_id` | `200` |
| `POST /sqlite/ask-master` | `server_id` | `201` with `inbox_post` and `message`, or `409` if setup is no longer needed |
| `POST /sqlite/embeddings/rebuild` | `server_id` | `202` with a queue confirmation in `message`, `409` if the worker is unavailable or already rebuilding, or `503` if Ollama or its embedding model is disabled. |
| `POST /sqlite/consolidations/run` | `server_id` | Check cached local embeddings once. Send up to five unseen groups to the master inbox. Respect excluded pairs and leave daily settings, schedule and documents unchanged. Returns `200` with `status` (`ok` or `partial`), `sent` (zero for no new matches) and `message`. Returns `409` during an index update or another manual check and `503` if the scan or delivery is unavailable. |
| `POST /server/restart\|shutdown` | `server_id` | `202`; restart first loads the project and API in a separate process without collecting panel data |

Use the full URL-encoded agent `name` and `run_id` from the context panel. Agent message detail returns `run_id`, `running`, `master_online`, `mode` (`live` or `followup`), `tool` (empty for follow-ups), `automatic` and `messages` in send order. Each message has `id`, `time`, `text`, `mode`, `automatic`, `state` and `reason`. A send queues 1–4000 characters of nonblank text, including when the master is offline. An optional `warning` indicates an inbox write failure after the ledger was saved. The master can inspect the queue with `master.py agent-message list`. When `automatic` is true, the foreground launcher resumes after successful exit and records `forwarded` or `failed`. The master records receipts for manual forwarding.

When the detail response has `can_set_project: true`, either side can change a question’s project in any turn, including after closure. The label must be a single line of 1–120 characters. Send `(master decides)` to leave the choice to the master. Project changes advance `revision` without adding a message or changing the turn. Read the new revision before sending an answer or follow-up. A stale revision returns HTTP 409.

With `can_bookmark: true`, a bookmark can be set in any turn, including for archived questions. The Questions panel stores its bookmark filter as the boolean `layout.opts.questions.onlyBookmarks` in the view settings. The `exchange_count` includes each initial question or follow-up and counts its reply in the same exchange.

The question list returns `preview_lines` from `dashboard.question_preview_lines` (positive integer, default 4). Each open row includes `preview_question`, the first lines of its formatted prompt, and `options`, the available text answer choices. The page also limits wrapped lines to `preview_lines`. The existing `question` and `display_question` fields and the conversation detail retain the full prompt.

Questions with a topic expose `decision_export: {enabled, path, warning}` in the panel and detail responses. `enabled` defaults to false. `path` is the suggested filename before activation and the saved filename after activation. `warning` is an empty string on success and describes the last failed write otherwise. An enabled export is refreshed by the ledger writer even when no Dashboard is open. A failed export keeps the chat change, leaves the checkbox enabled and retries on the next topic change. Disabling export leaves its file in place.

Question numbers are shared. `starter` and message `side` are `author` or `master`. Only `turn: "author"` has `open: true` and accepts an answer. An author question starts at `master`, moves to `answered` after a plain CLI reply and to `closed` on explicit close. A CLI reply with `--ask` or a CLI reopen moves it to `author`, with the master prompt in `question`. An answer from that turn moves it back to `master`. Author-started questions accept follow-ups in any turn, including while waiting for the master. Each follow-up sets the turn to `master`, advances the revision and posts a new inbox notice. Send the integer `revision` from the detail response to reject stale writes with HTTP 409. Message text must be nonblank and at most 4000 characters. Treat messages as plain text. Projects requiring approvals in chat still require them there.

Task rows include `linked_questions` with each question's numeric `id` and `state` (`open` or `answered`). Opening a link loads the question by number even when the Questions panel selects another project.

Relative picture paths and message links use the question's registered project folder. Pictures must remain inside that folder or the user's Desktop after a project change. Open question rows and details expose `attachment_count` so a client can refresh explicit attachments without a change to the conversation revision.

The open-path route reloads the question and checks the reference against its saved messages on every click. The path must resolve to an existing file or folder inside the question's project or the dashboard user's home. Scripts, executables, shortcuts and application bundles reveal their containing folder.

Each Task Loop row has a server-assigned `source`. It is `user` for custom reminders and project-defined schedules, `system` for built-in presets and core services, or `plugin: <name>` for plugin reminders and callbacks. For example, `plugin: task_progress` identifies the task progress plugin. A registered `loop_tick` callback appears as a `special` row with an editable interval in seconds. Use the returned `id` when updating it.

`PATCH /task-loop/nudges` accepts the complete `{rows}` list and returns the saved rows. Omit `source` or return it unchanged. Omit a regular reminder or dated task to remove it. Add a reminder with a unique ID matching `custom_[a-zA-Z0-9_-]{1,73}`, text of 1–3500 characters, a boolean `enabled` and a positive integer `seconds`. Schedules with IDs starting with `task:` require at least 3600 seconds. Keep fixed triggers unchanged. Special rows cannot be removed or rewritten. The `doc_consolidation` switch writes `suggest_doc_consolidations` in the shared settings. Invalid rows return 422 without saving changes.

`PATCH /settings` accepts a partial map such as `{"agent_launch_modes":{"gpt":"native_inherited"}}`.
The Providers panel returns the project's effective map in `settings.agent_launch_modes`. Until the project saves a
choice, `gpt` uses `native_fresh` and `claude` and all other providers use `auto`, which lets the host choose. A saved
value replaces the default for that provider only. Use `process` for a separate process.
Claude also supports `native_fresh`. Only Codex supports `native_inherited`.
Native requests for a different provider or an unsupported mode fall back to a separate process.
Unknown providers or modes return `422` without saving changes.

`PATCH /settings` accepts a tier value such as `{"model_tiers":{"claude":{"mid":"sonnet, high"}}}`. Use a bare model ID or
append `, auto` to clear the effort. An unknown effort returns `422` with the allowed levels and leaves the saved settings intact.
Submitting the project model and effort removes that tier override. The providers panel includes `default_model_tiers` and
`default_model_tier_efforts` under `settings` so clients can restore those values.

## Code and docs indexes

Use the port printed by the local dashboard. Build each index once with `python3 -I session-master-kit/code-search.py index`
or `python3 -I session-master-kit/doc-search.py index`. The two indexes can be used independently.

| REST endpoint | MCP tool | Parameters and result |
|---|---|---|
| `GET /index/code` | `search_code` | REST `q` and MCP `query` take the search text, symbol, class or outline file. `op` defaults to `q` and also accepts `def`, `outline`, `callers`, `callees`, `uses`, `hier`, `show`, `refs`, `writers` and `local`. For Java `writers`, `no_init=true` excludes initializers. Use a boolean in MCP. |
| `GET /index/docs` | `search_docs` | REST `q` and MCP `query` take the search text. `op` defaults to `q`. For `section`, supply `file` and use the query for the heading. For `toc` or `usage`, use the query for the project-relative file. Use `tool`, `decision` or `local` for catalog searches. Only `decision` accepts `since=YYYY-MM-DD` (inclusive). |
| `GET /index/{code\|docs}/status` | | `{index, files, age_seconds, stale}`. Age is measured from the last full scan. The CLI considers it stale after 15 seconds. |
| `POST /index/{code\|docs}/update` | | Body contains `server_id` and optionally `paths` (1–100 files). Returns `{index, changed, reused, removed}` after the incremental scan. |

Docs queries (`op=q`) combine BM25 and local semantic ranks when `semantic_docs` is on and embeddings are available. Omitting `hybrid` or supplying `true` follows this setting. To use BM25 alone for one request, pass `hybrid=false` in REST, `"hybrid": false` in MCP, or `--no-hybrid` or `--no-helper` on the CLI. The CLI options `--hybrid`, `--no-hybrid`, `--helper` and `--no-helper` are mutually exclusive.

For `op=local`, supply `adapter` with a name configured in that project's [query allowlist](INSTRUCTIONS.md#project-catalog).
Index updates count each catalog source role separately. Status counts primary index files.
REST queries and MCP calls with search options read a committed snapshot like the CLI with `--no-index`, even during an update.
MCP calls with only `query` use the CLI's automatic refresh behavior and trim surrounding whitespace from the output.
The REST JSON envelope contains `data.index`, `data.op`, the CLI result count in `data.count` and CLI output in `data.text`. Counts include matches omitted
by CLI display limits for operations such as `callers`. Use `format=text` for plain UTF-8 stdout. Errors always use JSON.
Both transports accept an optional `limit` from 1 through 100. Pass a number to MCP. The limit sets the number of outline
lines or the CLI `-k` or `-n` per result group. Outlines default to 100 lines. For `refs`, the default limit is 100 entries per category.
`show` accepts `pick` to select a numbered match and `lines` from 1 through 2000 to cap source output
(default 120). `limit` also caps source lines for `show` when `lines` is absent. A section
lookup returns one section. Each query value and path is limited to 512 characters.
Supply project-relative file paths with forward slashes. Parent traversal and links outside the project are rejected.

Omit `paths` to check all configured files for changes. A selected update keeps the full-scan timestamp and requires
an unchanged code parser and configuration. A concurrent update returns `409 busy`. A missing index returns `404 not_found`,
a foreign project index returns `409 conflict`, and missing tools or a timeout return `503 unavailable` (35 seconds for
reads, 240 seconds for updates). Updates run in a separate process without holding the dashboard write lock.

```sh
origin=http://127.0.0.1:8765
api="$origin/api/v2"
curl -sS "$api/index/code?op=show&q=Widget&pick=1&lines=60"
curl -sS "$api/index/code?op=refs&q=Widget&limit=20"
curl -sS "$api/index/docs?op=section&file=README.md&q=Setup&format=text"
curl -sS "$api/index/code/status"
curl -sS "$api/index/docs/status"
sid=$(curl -sS "$api/meta" | python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["server_id"])')
curl -sS -H "Origin: $origin" -H 'Content-Type: application/json' -d "{\"server_id\":\"$sid\"}" "$api/index/code/update"
curl -sS -H "Origin: $origin" -H 'Content-Type: application/json' -d "{\"server_id\":\"$sid\",\"paths\":[\"README.md\"]}" "$api/index/docs/update"
```

## Page (`/v2/dashboard`)

The page loads Tabler (Bootstrap 5), Alpine.js, ECharts and SortableJS from `cdn.jsdelivr.net`, each pinned to an exact version
with a `sha384` integrity hash. When a library does not load, the page shows a notice and nothing else. Panel order, hidden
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

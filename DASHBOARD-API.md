# Dashboard REST API v2

The dashboard server (`session-master-kit/dashboard.py`, `http://127.0.0.1:PORT`, last bound port or first free port from 8765 unless `--port` is given) serves a versioned JSON API under
`/api/v2` and a page that is a thin client of it, served at `/v2/dashboard`; `/`, `/index.html` and `/v2` answer `302` to that address, and the assets stay under `/v2/assets/`. `/api/server-id` (a liveness probe used by the
`dashboard` command) and the favicon stay; every other path answers `404`. Implementation: `session-master-kit/dashboard_api_v2.py`; contract test: `tests/default/test-kit-dashboard-v2.py`.

## Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v2` |
| Success (read) | `200 {"ok": true, "data": ..., "version": "<etag>"}` with header `ETag: <etag>` for JSON data; question pictures send raster bytes |
| Success (write) | `200`, `201` (created) or `202` (accepted) `{"ok": true, "data": ...}` |
| Error | `{"ok": false, "error": {"code": "<code>", "message": "<text>"}}` |
| Conditional read | `If-None-Match: <etag>` -> `304` without a body when the data has not changed |
| Write body | JSON object, at most 16384 bytes, `Content-Type: application/json`; an empty body counts as `{}` |
| Host | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` (else `403`; DNS-rebinding guard) |
| Origin | when sent, `Origin` must be this server (else `403`) |
| Server control | `POST /server/*`, `/kit/upgrade`, index updates and note comments need `Origin` = this server and `server_id` from `GET /meta` in the body |
| Caching | every answer carries `Cache-Control: no-store` |

Error codes and statuses:

| Status | Code | When |
|---|---|---|
| 400 | `bad_request` | invalid id, JSON, query value or unknown body key |
| 403 | `forbidden` | foreign Host or Origin, server control without the dashboard origin |
| 404 | `not_found` | unknown resource, task, question, provider, panel, agent or database |
| 405 | `method_not_allowed` | known path, other method; `Allow` header lists the methods |
| 409 | `conflict` | stale `version` or `server_id`, task not open (or open, for `reopen`), server restarting |
| 413 | `too_large` | body over 16384 bytes |
| 415 | `unsupported_media_type` | non-empty body without `Content-Type: application/json` |
| 422 | `unprocessable` | the action was refused by its validation (empty title, blank answer, ...) |
| 503 | `unavailable` | a helper command could not run (restart startup check, comment command) |

## Reads

| Method and path | Data |
|---|---|
| `GET /meta` | page bootstrap: `project`, `project_key`, `kit_version`, `server_id`, `page_version`, `restart_error`, `repository_url`, `refresh_seconds`, `providers` `[{id, label}]` (provider registry order), `panels` `[{id, title}]`, `usage_ranges` `[{id, label}]`, `task_categories`, `task_priorities`, `task_outcomes`, `quota_windows`, `complexity_levels`, `has_task_progress` |
| `GET /view-settings` | saved project view preferences (`theme`, `layout`), or `{}` if none |
| `GET /panels?ids=a,b&known=a=<v>,b=<v>` | aggregate read: `{generated_at, server_id, page_version, restart_error, panels: {spec: {version, data}}}`; a panel whose `known` version is current comes back as `{version, unchanged: true}` without data. Default `ids`: every panel but `usage`. A request for live panels only (`context`, `tasks`, `questions`, `processes`, `locks`) answers without the session statistics: the context token figures are the last recorded ones. A full read within 2 s reuses the live part. The page asks for the live panels first, then for the rest plus `context` |
| `GET /panels/{spec}` | one panel's data |
| `GET /usage/tokens?range=24h\|7d\|14d\|30d&provider=all\|<id>` | token usage: `{range, provider, providers, bucket, series, totals, heatmap}` |
| `GET /tasks` | `{open, recent_done, projects}` (list form, without `history`, `fields`, `task`, with `view`, see below) |
| `GET /tasks/{id}` | one task (`12` or `T12`) with `history`, `fields`, `open`, `cli` (progress command) and `trace` (the `t-trace` data: `timeline`, `agents`, `files`, `release`, `missing`; null when the task has no ledger events). For answered questions missing from the live list, `archived_question_projects` maps archived question numbers to their project names. |
| `GET /questions` | `{open, other}` for this endpoint and the Questions panel. Only `open` contains questions awaiting the author, including `has_pictures`. `other` holds author threads and closed summaries |
| `GET /questions/{id}` | one open, answered or archived question (`3` or `Q3`) with `starter`, `turn`, `revision`, ordered `messages` (each has `side`, `time`, `text`), `open`, `pictures` and, when open, `options` (quick answers parsed from `(a) ...`) and `cli` |
| `GET /questions/{id}/pictures/{index}` | original raster bytes with the matching image content type, `nosniff` and `no-store`; unavailable pictures or indices return `404` |
| `GET /inbox?filter=all\|unread\|read&limit=N` | inbox posts newest first: `{items: [{id, ts, from, to, text, unread, corrupt}], counts: {all, unread, read}, total, filter, limit}`; `unread` = posts after the read cursor (the master line's `inbox_unread`); `limit` 1-500 (default 50), `total` = posts matching the filter; 400 on a bad `filter` or `limit`; read-only, never moves the cursor |
| `GET /agents/{name}/output` | recent output lines of a live sub-agent |
| `GET /agents/{name}/messages?run_id=...` | forwarding mode, availability and message history for one run. Omitting `run_id` selects the current registration |
| `GET /sqlite/databases/{name}` | one database with tables, indexes and recent queries |
| `GET /kit/update` | installed and latest kit version, queued upgrade task |

Every task item (list and single form) carries `only_provider` (the one provider that may run the task, `""` when unbound) and
`only_provider_blocked` (why that provider cannot be used now, `""` when it can). A bound task whose provider cannot be used has
`state` `blocked` unless the user set a state (paused, pre-release, review, done); `POST /tasks/{id}/start` answers `422` with the reason.
The state is derived on every read, never stored. Such a task also carries `blocked_by_provider` `true`: it waits for the provider, not for the user.

Every task item also carries `waits_for`: why `t-block` holds the task (`waits for Q416, T271: NOTE`, only the numbers still open), `""`
otherwise. Such a task has `state` `blocked` and the actions `resume` (ends the wait), `prioritize`, `close` and `block-on-question`.
Requests to start or pause answer `409` with the reason. `block_kind` is `question` when the active wait includes an open question,
`task` for other `t-block` waits, `provider` for a provider block, and `""` otherwise. `blocking_questions` contains the numeric IDs
of the open questions in the active wait, or an empty list.

Task items also carry `waiting_questions` and `answered_questions`, the numeric question IDs in the current `t-block` wait grouped by
whether they are open or closed. These include a paused task's retained wait. Question items carry `blocking_tasks`, the numeric IDs
of open tasks waiting for that question, and `answer_impact` rows with `task_id`, `remaining` (references such as `Q12` or `T8` that would
still block the task), and `paused` (whether the task will stay paused when its dependencies clear).

The read-only `models` panel returns `rows` with the same per-kind summaries as `master.py models --json`.
Shares are fractions of judged runs and are null without verdicts. Missing medians are null.

Question picture entries carry a numeric `index`, file `name`, `available` flag and `width` and `height` when the header has readable dimensions. Use the index as returned by question detail. The picture route takes only the question number and index and resolves the reference again on each read. Files must be inside the project or the current user's Desktop, use an allowed raster format matching their extension, and be at most 64 MB. Symlinks, reparse points, hard-linked files and special files are excluded.

Panel specs: `context`, `efficiency`, `providers`, `task-groups`, `agents`, `models`, `activities`, `tasks`, `questions`, `notes`,
`processes`, `locks`, `savings`, `sqlite`, and `usage:<range>:<provider>` (same data as `GET /usage/tokens`). Versions are
content hashes, so a client that sends its known versions gets only the panels that changed. Reads within 2 seconds share one
data collection; every write drops it.

Context panel: `{master, context}`; each row of `context.subagents` has its context (`last_tokens`, `peak_tokens`, `soft`, `cap`), `tokens_total` /
`tokens_fresh` (null when unknown), `effort` (observed or selected reasoning effort when known), `work_dir` with `work_dir_size`, and `tasks` `[{id, title}]` (the tasks it was registered for; the title is empty
when the task is no longer open).
`context` and each row of `context.subagents` carry `compaction_count` for that session (`0` for a readable transcript with no compactions,
`null` when the count is unavailable) and `last_compaction` (`null` or `{timestamp, pre_tokens, post_tokens}` with `null` for unknown fields).
The timestamp is ISO 8601 and the sizes are token counts. Claude and Codex transcripts supply the count when readable. Kit `post`
compaction hook records supply a fallback for the matching session.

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

Copilot CLI and OpenCode usage comes from read-only host SQLite stores and is scoped by the project and its registered copies.
`by_provider`, `usage_windows` and chart series include that usage. OpenCode's recorded USD cost includes zero-cost calls.
Copilot's cached account quota may supply `plan`, `resets_at` and `windows` entries with `entitlement`, `remaining`,
`remaining_pct`, `unlimited`, `overage_permitted` and display `detail`. An excluded allowance has a null percentage.
OpenCode reports a null percentage. The quota label is "No published limit" or "Rate limited" when a recent HTTP 429 is recorded.

Task `view` (list form): `progress` `{pct, text, color, source}` (`text` is "—" without a progress signal; `source` is
"reported" or "estimate-derived"), `parts` (project, estimate with its first value, elapsed/remaining/overdue/ETA by state,
agent elapsed and active time, last updater), `models` `[{label, strong, title}]` (contributing models, or the completing
model with its tier, `strong` for top/deep tiers), `tokens` `{label, title}` or null (e.g. "1k tok (~$0.01)", "~" for
session estimates), `chips` (quality and complexity). A held task has `state` `paused`, `prerelease` (DONE, PRE-RELEASE) or `postrelease` (PAUSED (POST-RELEASE), paused until the next release; `parts` reads "Paused (post-release)"); all three are resumable with `POST /tasks/{id}/resume`.

The Tasks panel includes `task_loop` when supported by the installed plugin. It reports the configured `max_parallel` (0 for unlimited), its display `label`, a `reason` when checks are skipped, and current start and wait `hints`.

Usage series rows: `{label, epoch, input, cache_creation, output, cache_read, fresh, requests}`; buckets are 15 minutes (24h
with quarter-hour data), 1 hour or 1 day. Heatmap: `rows` (day labels, newest first) and `cells` `[hour, row, fresh, all, requests]`.

## Writes

| Method and path | Body | Result |
|---|---|---|
| `POST /tasks` | `title`, `description`, `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider` | `201 {task_id, only_provider, ...}`; `only_provider` binds the task to one provider (`provider` stays a preference); an unknown provider or a `provider` that names another provider gives `422`; without `project` the task is stored as `(master decides)` and the inbox post asks the master to set it |
| `PATCH /tasks/{id}` | `version` (the task's `edit_version`), `title`, `description`, optional `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider` (`""` clears it) | `200`; only never-started open tasks |
| `POST /tasks/{id}/start\|pause\|resume\|prioritize` | none | `200`; `409` when the task's state does not allow the action (the `actions` list of an open task holds the allowed ones) |
| `POST /tasks/{id}/block-on-question` | `question_id` for an existing open question, or `title` and `text` for a new one | `200`; replaces the task's dependency list. A new question and its wait are written together. The task must be open and eligible for `t-block` |
| `POST /tasks/{id}/close` | `outcome` (`done`, `cancelled`, `superseded`, `duplicate`, `failed`), `result` | `200` |
| `POST /tasks/{id}/reopen` | none | `200`; closed tasks only |
| `POST /agents/{name}/messages` | `run_id`, `mode` from the displayed run and plain `text` | `201` with `message_id` and refreshed history. A changed mode or inactive or replaced run returns `409`. |
| `POST /questions` | `text`, optional `project` | `201` with `question_id`. The default is `(master decides)`. |
| `POST /questions/{id}/project` | `project`, `revision` | `200` with `question_id`. Saves immediately and posts the new label to the master inbox. |
| `POST /questions/{id}/answer` | `answer`, optional `revision` | `200` |
| `POST /questions/{id}/followup` | `text`, optional `revision` | `200` |
| `POST /questions/{id}/close` | optional `revision`, optional `reason` for master questions only | `200` |
| `PATCH /settings` | one or more of `enabled_providers`, `follow_master_only`, `quota_thresholds`, `model_tiers`, `provider_rules`, `delegation_instructions`, `apply_default_rules` | `200` with the new settings; a `provider_rules.{id}` object may hold `master_context`, `master_soft` (`null` removes it; at most `master_context`), `agent_context`, `task_loop_enabled`, `instructions`, `complexity`, and only the keys sent change |
| `PATCH /view-settings` | `theme` (`light` or `dark`), `layout` (`order`, `hidden`, `opts`, `refresh`), or both | `200` with the saved view. Each supplied field is replaced. `layout: {}` resets the layout. Unknown keys and invalid values give `400` |
| `POST /providers/{id}/context-limits` | `models` `{model: {hard, soft} \| {recommended: true}}` | `200 {message, models, windows}`: makes the limits active for each model (applied limits win over the provider-wide ones and need no enabled tuning); `422` for invalid limits (not positive whole numbers, soft above hard, hard above the model window) or `recommended` without a recommendation, nothing is written then. `models` are the new `model_limits` rows; `windows` `[{path, model, old, new}]` lists the Claude native compaction windows that were moved (only when the settings file already holds one for the model) |
| `POST /providers/{id}/context-limits-seen` | none | `200 {models}`: records the current recommendations of the provider's models as shown (`<state>/context-limits-seen.json`: provider, hard, soft, time); no limit changes. Sent when the Rules dialog opens |
| `PUT /providers/{id}/quota` | `remaining_pct`, `window`, `resets_at`, `note` | `200` |
| `DELETE /providers/{id}/quota` | none | `200` |
| `POST /notes/{note_id}/comments` | `text`, `fence` (from the `notes` panel), `server_id` | `201` |
| `POST /kit/upgrade` | `server_id` | `200` |
| `POST /server/restart\|shutdown` | `server_id` | `202`; restart first checks the new code with `dashboard.py --json` |

Use the full URL-encoded agent `name` and `run_id` from the context panel. Agent message detail returns `run_id`, `running`, `master_online`, `mode` (`live` or `followup`), `tool` (empty for follow-ups) and `messages` in send order. Each message has `id`, `time`, `text`, `mode`, `state` and `reason`. A send queues 1–4000 characters of nonblank text, including when the master is offline. An optional `warning` indicates an inbox write failure after the ledger was saved. The master can recover the queue with `master.py agent-message list`. Only a master CLI receipt changes `waiting` to `forwarded` or `failed` with a reason. A forwarded message has been handed to the host and may still be unread.

When the detail response has `can_set_project: true`, either side can change a question’s project in any turn, including after closure. The label must be a single line of 1–120 characters. Send `(master decides)` to leave the choice to the master. Project changes advance `revision` without adding a message or changing the turn. Read the new revision before sending an answer or follow-up. A stale revision returns HTTP 409.

Question numbers are shared. `starter` and message `side` are `author` or `master`. Only `turn: "author"` has `open: true` and accepts an answer. An author question starts at `master`, moves to `answered` after a CLI reply and to `closed` on explicit close. A follow-up from either `answered` or `closed` returns it to `master`. Send the integer `revision` from the detail response to reject stale writes with HTTP 409. Message text must be nonblank and at most 4000 characters. Treat messages as plain text. Projects requiring approvals in chat still require them there.

`PATCH /settings` accepts a tier value such as `{"model_tiers":{"claude":{"mid":"sonnet, high"}}}`. Use a bare model ID or
append `, auto` to clear the effort. An unknown effort returns `422` with the allowed levels and leaves the saved settings intact.
Submitting the project model and effort removes that tier override. The providers panel includes `default_model_tiers` and
`default_model_tier_efforts` under `settings` so clients can restore those values.

## Code and docs indexes

Use the port printed by the local dashboard. Build each index once with `python3 -I session-master-kit/code-search.py index`
or `python3 -I session-master-kit/doc-search.py index`. The two indexes can be used independently.

| REST endpoint | MCP tool | Parameters and result |
|---|---|---|
| `GET /index/code` | `search_code` | REST `q` and MCP `query` take the search text, symbol, class or outline file. `op` defaults to `q` and also accepts `def`, `outline`, `callers`, `callees`, `uses` and `hier`. |
| `GET /index/docs` | `search_docs` | REST `q` and MCP `query` take the search text. `op` defaults to `q`. For `op=section`, supply `file` and use `q` or `query` for the heading. |
| `GET /index/{code\|docs}/status` | | `{index, files, age_seconds, stale}`. Age is measured from the last full scan. The CLI considers it stale after 15 seconds. |
| `POST /index/{code\|docs}/update` | | Body contains `server_id` and optionally `paths` (1–100 files). Returns `{index, changed, reused, removed}` after the incremental scan. |

REST queries and MCP calls with search options read a committed snapshot like the CLI with `--no-index`, even during an update.
MCP calls with only `query` use the CLI's automatic refresh behavior and trim surrounding whitespace from the output.
The REST JSON envelope contains `data.index`, `data.op`, the CLI result count in `data.count` and CLI output in `data.text`. Counts include matches omitted
by CLI display limits for operations such as `callers`. Use `format=text` for plain UTF-8 stdout. Errors always use JSON.
Both transports accept an optional `limit` from 1 through 100. Pass a number to MCP. The limit sets the number of outline
lines or the CLI `-k` or `-n` per result group. Outlines default to 100 lines, and other defaults match the CLI. A section
lookup returns one section. Each query value and path is limited to 512 characters.
Supply project-relative file paths with forward slashes. Parent traversal and links outside the project are rejected.

Omit `paths` to check all configured files for changes. A selected update keeps the full-scan timestamp and requires
an unchanged code parser and configuration. A concurrent update returns `409 busy`. A missing index returns `404 not_found`,
a foreign project index returns `409 conflict`, and missing tools or a timeout return `503 unavailable` (35 seconds for
reads, 240 seconds for updates). Updates run in a separate process without holding the dashboard write lock.

```sh
origin=http://127.0.0.1:8765
api="$origin/api/v2"
curl -sS "$api/index/code?op=def&q=Widget&limit=5"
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
The page lists providers only from `GET /meta` and the providers panel; it has no provider names of its own.
The overview row and the tab title count from the panel specs `context`, `questions`, `tasks` and `providers`, which the page
requests also while those panels are hidden.
The colour mode is Tabler's `data-bs-theme` (`localStorage` key `smk-v2-theme`). The initial HTML carries project preferences
for missing browser settings. The theme is set before the stylesheets load and follows `prefers-color-scheme` when no preference is saved.
Changes are also saved to `<state>/dashboard-view-settings.json`. Project and model filters are stored there as SHA-256 digests.

`kit_version` is the version loaded by the running server. `page_version` hashes the installed kit version and the contents of `index.html`,
`app.js` and `app.css`. The HTML embeds the same value in `meta[name="smk-page-version"]` and attaches it to the asset URLs. The page and local assets carry `Cache-Control: no-store`.
An install in progress keeps serving the last cached page and assets.
`restart_error` is empty until an automatic restart attempt fails. The visible page checks `/meta` at most once a minute in addition to checking panel responses.
It reloads on a changed page version or server id once per pair per tab, delaying for open dialogs or unsaved input.

# Dashboard REST API v2

The dashboard server (`session-master-kit/dashboard.py`, `http://127.0.0.1:PORT`, first free port from 8765 unless `--port` is given) serves a versioned JSON API under
`/api/v2` and a page that is a thin client of it, served at `/v2/dashboard`; `/`, `/index.html` and `/v2` answer `302` to that address, and the assets stay under `/v2/assets/`. `/api/server-id` (a liveness probe used by the
`dashboard` command) and the favicon stay; every other path answers `404`. Implementation: `session-master-kit/dashboard_api_v2.py`; contract test: `tests/test-kit-dashboard-v2.py`.

## Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v2` |
| Success (read) | `200 {"ok": true, "data": ..., "version": "<etag>"}` with header `ETag: <etag>` |
| Success (write) | `200`, `201` (created) or `202` (accepted) `{"ok": true, "data": ...}` |
| Error | `{"ok": false, "error": {"code": "<code>", "message": "<text>"}}` |
| Conditional read | `If-None-Match: <etag>` -> `304` without a body when the data has not changed |
| Write body | JSON object, at most 16384 bytes, `Content-Type: application/json`; an empty body counts as `{}` |
| Host | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` (else `403`; DNS-rebinding guard) |
| Origin | when sent, `Origin` must be this server (else `403`) |
| Server control | `POST /server/*`, `/kit/upgrade` and note comments need `Origin` = this server and `server_id` from `GET /meta` in the body |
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
| `GET /meta` | page bootstrap: `project`, `project_key`, `kit_version`, `server_id`, `repository_url`, `refresh_seconds`, `providers` `[{id, label}]` (provider registry order), `panels` `[{id, title}]`, `usage_ranges` `[{id, label}]`, `task_categories`, `task_priorities`, `task_outcomes`, `quota_windows`, `complexity_levels`, `has_task_progress` |
| `GET /panels?ids=a,b&known=a=<v>,b=<v>` | aggregate read: `{generated_at, panels: {spec: {version, data}}}`; a panel whose `known` version is current comes back as `{version, unchanged: true}` without data. Default `ids`: every panel but `usage`. A request for live panels only (`context`, `tasks`, `questions`, `processes`, `locks`) answers without the session statistics: the context token figures are the last recorded ones. A full read within 2 s reuses the live part. The page asks for the live panels first, then for the rest plus `context` |
| `GET /panels/{spec}` | one panel's data |
| `GET /usage/tokens?range=24h\|7d\|14d\|30d&provider=all\|<id>` | token usage: `{range, provider, providers, bucket, series, totals, heatmap}` |
| `GET /tasks` | `{open, recent_done, projects}` (list form, without `history`, `fields`, `task`, with `view`, see below) |
| `GET /tasks/{id}` | one task (`12` or `T12`) with `history`, `fields`, `open`, `cli` (progress command) and `trace` (the `t-trace` data: `timeline`, `agents`, `files`, `release`, `missing`; null when the task has no ledger events) |
| `GET /questions` | `{open}` |
| `GET /questions/{id}` | one open question (`3` or `Q3`) with `options` (quick answers parsed from `(a) ...`) and `cli` |
| `GET /inbox?filter=all\|unread\|read&limit=N` | inbox posts newest first: `{items: [{id, ts, from, to, text, unread, corrupt}], counts: {all, unread, read}, total, filter, limit}`; `unread` = posts after the read cursor (the master line's `inbox_unread`); `limit` 1-500 (default 50), `total` = posts matching the filter; 400 on a bad `filter` or `limit`; read-only, never moves the cursor |
| `GET /agents/{name}/output` | recent output lines of a live sub-agent |
| `GET /sqlite/databases/{name}` | one database with tables, indexes and recent queries |
| `GET /kit/update` | installed and latest kit version, queued upgrade task |

Every task item (list and single form) carries `only_provider` (the one provider that may run the task, `""` when unbound) and
`only_provider_blocked` (why that provider cannot be used now, `""` when it can). A bound task whose provider cannot be used has
`state` `blocked` unless the user set a state (paused, pre-release, review, done); `POST /tasks/{id}/start` answers `422` with the reason.
The state is derived on every read, never stored. Such a task also carries `blocked_by_provider` `true`: it waits for the provider, not for the user.

Every task item also carries `waits_for`: why `t-block` holds the task (`waits for Q416, T271: NOTE`, only the numbers still open), `""`
otherwise. Such a task has `state` `blocked` and the actions `resume` (ends the wait), `prioritize` and `close`; `start` and `pause` answer
`409` with the reason.

Panel specs: `context`, `efficiency`, `providers`, `task-groups`, `agents`, `activities`, `tasks`, `questions`, `notes`,
`processes`, `locks`, `savings`, `sqlite`, and `usage:<range>:<provider>` (same data as `GET /usage/tokens`). Versions are
content hashes, so a client that sends its known versions gets only the panels that changed. Reads within 2 seconds share one
data collection; every write drops it.

Context panel: `{master, context}`; each row of `context.subagents` has its context (`last_tokens`, `peak_tokens`, `soft`, `cap`), `tokens_total` /
`tokens_fresh` (null when unknown), `work_dir` with `work_dir_size`, and `tasks` `[{id, title}]` (the tasks it was registered for; the title is empty
when the task is no longer open).

Providers panel: `{settings, providers, by_provider, usage_windows}`. `providers` holds one row per registered provider in
registry order: the provider's settings (`enabled`, `detected`, `is_master`, `model_tiers`, `quota`, rules, ...) plus
`models` (model names with an availability signal, or the built-in tier map) and `models_note` (where the list comes from,
e.g. "Built-in tier map, not verified for this account (...)"), both from the provider availability renderer, and
`quota_view` `{known, used_pct, left_pct, color, label, details}` (`label` such as "1% used · 99% left"), and `model_limits`: one row
per model of the provider that has a tuning entry, `{model, hard, soft, source, window, recommended, recommended_soft, matches,
cost_change_pct, recommendation}` or, without a recommendation, `{model, hard, soft, source, window, reason, recommendation}`. `hard` and
`soft` are the limits the hooks use for the model (`source`: `applied`, `provider`, `tuned` or `configured`); `recommended*` is the proposal of the
context tuning, `matches` is true when both equal the current limits, `cost_change_pct` is the change of the cost per request against the
current hard limit (null when unknown). The tuning only recommends; a limit changes only through the write below. The provider rules also
carry `master_context` (provider-wide hard limit), `master_soft` (provider-wide soft limit) and `agent_context`; they apply to models without
a limit of their own.

Task `view` (list form): `progress` `{pct, text, color, source}` (`text` is "—" without a progress signal; `source` is
"reported" or "estimate-derived"), `parts` (project, estimate with its first value, elapsed/remaining/overdue/ETA by state,
agent elapsed and active time, last updater), `models` `[{label, strong, title}]` (contributing models, or the completing
model with its tier, `strong` for top/deep tiers), `tokens` `{label, title}` or null (e.g. "1k tok (~$0.01)", "~" for
session estimates), `chips` (quality and complexity). A held task has `state` `paused`, `prerelease` (DONE, PRE-RELEASE) or `postrelease` (PAUSED (POST-RELEASE), paused until the next release; `parts` reads "Paused (post-release)"); all three are resumable with `POST /tasks/{id}/resume`.

Usage series rows: `{label, epoch, input, cache_creation, output, cache_read, fresh, requests}`; buckets are 15 minutes (24h
with quarter-hour data), 1 hour or 1 day. Heatmap: `rows` (day labels, newest first) and `cells` `[hour, row, fresh, all, requests]`.

## Writes

| Method and path | Body | Result |
|---|---|---|
| `POST /tasks` | `title`, `description`, `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider` | `201 {task_id, only_provider, ...}`; `only_provider` binds the task to one provider (`provider` stays a preference); an unknown provider or a `provider` that names another provider gives `422`; without `project` the task is stored as `(master decides)` and the inbox post asks the master to set it |
| `PATCH /tasks/{id}` | `version` (the task's `edit_version`), `title`, `description`, optional `importance`, `est`, `category`, `project`, `provider`, `model`, `only_provider` (`""` clears it) | `200`; only never-started open tasks |
| `POST /tasks/{id}/start\|pause\|resume\|prioritize` | none | `200`; `409` when the task's state does not allow the action (the `actions` list of an open task holds the allowed ones) |
| `POST /tasks/{id}/close` | `outcome` (`done`, `cancelled`, `superseded`, `duplicate`, `failed`), `result` | `200` |
| `POST /tasks/{id}/reopen` | none | `200`; closed tasks only |
| `POST /questions/{id}/answer` | `answer` | `200` |
| `POST /questions/{id}/close` | `reason` | `200` |
| `PATCH /settings` | one or more of `enabled_providers`, `follow_master_only`, `quota_thresholds`, `model_tiers`, `provider_rules`, `delegation_instructions`, `apply_default_rules` | `200` with the new settings; a `provider_rules.{id}` object may hold `master_context`, `master_soft` (`null` removes it; at most `master_context`), `agent_context`, `task_loop_enabled`, `instructions`, `complexity`, and only the keys sent change |
| `POST /providers/{id}/context-limits` | `models` `{model: {hard, soft} \| {recommended: true}}` | `200 {message, models, windows}`: makes the limits active for each model (applied limits win over the provider-wide ones and need no enabled tuning); `422` for invalid limits (not positive whole numbers, soft above hard, hard above the model window) or `recommended` without a recommendation, nothing is written then. `models` are the new `model_limits` rows; `windows` `[{path, model, old, new}]` lists the Claude native compaction windows that were moved (only when the settings file already holds one for the model) |
| `POST /providers/{id}/context-limits-seen` | none | `200 {models}`: records the current recommendations of the provider's models as shown (`<state>/context-limits-seen.json`: provider, hard, soft, time); no limit changes. Sent when the Rules dialog opens |
| `PUT /providers/{id}/quota` | `remaining_pct`, `window`, `resets_at`, `note` | `200` |
| `DELETE /providers/{id}/quota` | none | `200` |
| `POST /notes/{note_id}/comments` | `text`, `fence` (from the `notes` panel), `server_id` | `201` |
| `POST /kit/upgrade` | `server_id` | `200` |
| `POST /server/restart\|shutdown` | `server_id` | `202`; restart first checks the new code with `dashboard.py --json` |

## Page (`/v2/dashboard`)

The page loads Tabler (Bootstrap 5), Alpine.js, ECharts and SortableJS from `cdn.jsdelivr.net`, each pinned to an exact version
with a `sha384` integrity hash. When a library does not load, the page shows a notice and nothing else. Panel order, hidden
panels, panel options and the refresh interval are stored in the browser (`localStorage` key `smk-v2-layout-<project_key>`).
The page lists providers only from `GET /meta` and the providers panel; it has no provider names of its own.
The overview row and the tab title count from the panel specs `context`, `questions`, `tasks` and `providers`, which the page
requests also while those panels are hidden.
The colour mode is Tabler's `data-bs-theme`: it follows `prefers-color-scheme` until the header toggle stores a choice
(`localStorage` key `smk-v2-theme`).

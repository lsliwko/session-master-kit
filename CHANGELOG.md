# Changelog

All notable changes to Session Master Kit. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow `MAJOR.MINOR.PATCH` (`VERSION` file, `master.py version`).

- **MAJOR:** breaking change (state formats, removed or changed commands, hook configuration).
- **MINOR:** new features, commands or hooks that keep old state files and hook entries working.
- **PATCH:** fixes and docs only.

Versions 1.0.0 to 9.0.0 are the numbers given retroactively to the releases before the `VERSION` file existed (9.1.0); they have no date.

## 11.0.0 - 2026-12-15

This is a major version because the original dashboard page, its API routes and the offline HTML export are removed. The new dashboard is a single page at `/v2/dashboard` on a versioned REST API (`/api/v2`) with drag-to-reorder panels, a dark/light mode and a phone layout. Claude plan allowance now comes from the status line, provider code lives in the `providers/` package, and the compaction point moved after the hard context limit.

### Added
- **New dashboard page:** `/v2/dashboard` (`/`, `/index.html` and `/v2` redirect to it with 302) is built on CDN libraries (Tabler/Bootstrap 5, Alpine.js, ECharts, SortableJS; pinned versions with `sha384` integrity; a notice when they cannot load). It has drag-to-reorder panels, per-panel options and hiding (kept in the browser), modal dialogs, progress bars, charts, a phone layout and a dark/light mode that follows the system setting, with a toggle.
- **Panel grid:** every dashboard panel has a fixed height, chosen under its gear (Small, Medium, Large, Extra large), and scrolls inside. The heights are multiples of one grid row, so panels stack without gaps in both columns; the charts fill the height of their panel.
- **REST API `/api/v2`** (`dashboard_api_v2.py`, reference `DASHBOARD-API.md`): one JSON envelope, `ETag` / `If-None-Match` on every read, per-panel reads plus an aggregate read that returns only the changed panels, HTTP verbs and status codes for actions. Providers are listed from the provider registry. Contract test `tests/test-kit-dashboard-v2.py`.
- **Sub-agent rows** show the agent's tasks, tokens, current and peak context size, and the work folder with its size. **Completed tasks** show project, start, completion and total time.
- **Recommended context limits in the provider Rules dialog:** a "Context limits" section lists the models of the provider that have a tuning entry, with Hard and Soft inputs, the recommendation ("Recommended: 200k hard / 152k soft · cost per request -9 %") and an Apply button that saves both limits of that model at once (`POST /api/v2/providers/{id}/context-limits`; `master.py context-tune --apply MODEL`). An applied limit wins over the provider-wide limit and works with `context_tuning.enabled` off. The provider-wide limits gain a soft limit (`master_soft`), and saving sends only the changed fields. A Claude native compaction window moves with the hard limit only when the settings file already holds one for the model.
- **Packaging check:** `tests/integration/check_package.py` builds the wheel, installs it into a fresh environment and starts its commands. It is skipped without a Python that has pip and setuptools 70.1 or newer.
- **Browser check:** `tests/integration/check_dashboard_browser.py` opens the page in headless Chrome and checks panels, script errors, overflow at desktop and phone width, and refresh. It is skipped without Chrome or Node.js.
- **`statusline.py`:** prints one status line and saves Claude Code's `rate_limits` to `<state dir>/claude-statusline.json`. `hooks.claude.example.json` and `hooks.claude.windows.example.json` set `statusLine` to it.

### Changed
- **Context tuning only recommends:** a recompute no longer changes the active limit of a model (`change_threshold` now only flags a recommendation that differs noticeably); a model without an active limit uses the configured limits. `context-limits.json` entries gain `recommended_soft`, `differs`, `applied` and the cost per request at the recommended limit; `held` and `changed` are removed.
- **README** is rewritten, with new pictures of the dashboard.
- **Parallel working copies no longer use Git:** `copy` copies the source folder tree (sha256 manifest of the base files) and `merge-copies` applies a standard-library three-way line merge (`difflib`) against the target; a rename counts as delete plus add. Options and registry are unchanged. `update.sh` / `update.bat` download the newest GitHub archive (`SESSION_MASTER_UPDATE_URL`; `--no-pull` updates from the checkout).
- **OS-specific calls** of the kit sit in one module, `platform_compat.py`, including program lookup, atomic replacement and cache folders.
- **Claude allowance source:** the plan windows (5h / weekly used %, remaining %, reset) come from `claude-statusline.json` (source `claude-statusline`). Windows past their reset are dropped; data older than `provider_quotas.claude_statusline_stale_hours` (default 6) is marked stale. When the file is missing or old (headless `claude -p` and IDE plugins draw no status line), `claude -p /usage` refills it (no model request; source `claude-usage`; at most once per `provider_quotas.claude_usage_ttl_seconds`, default 300). The transcript rate-limit scan stays the fallback.
- **Provider package:** provider-specific code moved out of `providers.py` into `session-master-kit/providers/`: `base.py` (`class Provider`, the whole interface with neutral defaults) and one `<id>.py` per provider. The registry (`PROVIDERS`, `iter_providers()`, `get_provider()`, `provider_ids()`, new `canonical_provider()` and `review_models()`) lives in `providers/__init__.py`; `import providers` is unchanged and old public names stay as wrappers. The installer, dashboard, hooks, quota checks, helper LLM backends, context tuning, session statistics and bundled plugins reach providers only through the registry; transcript formats, compaction settings and model server requests are provider methods, so a new provider is one file plus one `PROVIDERS` entry ("How to add a provider" in INSTRUCTIONS.md). `installer.py --prune` removes a leftover `providers.py`. Helper backend aliases also accept `openai` and `claude-code`. Contract test `tests/test-kit-provider-modules.py`.
- **Dashboard start:** token counts read from Claude transcripts are kept in `<state dir>/dashboard-usage-rows.json` (counts and message ids, no prompt text), so a restarted dashboard reads only the lines added since.
- **Dashboard refresh cost:** a snapshot reuses the 24 h / 7 d usage windows while their sources are unchanged (re-evaluated every minute) and the SQLite folder walk for 30 s; an unchanged refresh costs about a quarter of the CPU. A hidden browser tab does not refresh and refreshes at once when it becomes visible.
- The restart check of a running dashboard runs `dashboard.py --json` (was `--once`).
- `context_tuning.compact_buffer` defaults to 45000 (was 30000), so Claude Code compacts after the hard limit; with 30000 the compaction could start a few thousand tokens early. `context-tune --apply-claude` writes the new value.

### Removed
- **Original dashboard page:** `assets/dashboard.{html,css,js}`, `dashboard.py --html FILE` (the offline HTML export) and the original API routes (`/api/snapshot`, `/api/t-*`, `/api/q-*`, `/api/general-settings`, `/api/provider-quota`, `/api/improvement-comment`, `/api/kit-update`, `/api/kit-upgrade`, `/api/agent-output`, `/api/restart`, `/api/shutdown`); use `/api/v2`. `dashboard.py --json`, `--self-test` and `/api/server-id` stay; `--once` is an alias of `--json`. The page needs internet access for its libraries.
- The external usage CLI probe (binary lookup, subprocess call and its environment override), the `claude-usage-cache.json` cache and the `provider_quotas.claude_usage_cache_ttl_seconds` option.

### Fixed
- **`master.py copy`** refuses a source that needs more than half of the free disk space, and removes a partly written copy when copying fails.
- **Packaged install** (`pipx` / `uvx`) contains the `providers/` package and the dashboard files again.
- **Ollama on another host that is off or asleep:** a failed name lookup is kept for 15 s and is not repeated by the request itself; an expired answer is used once more while a background thread asks again, so a dashboard refresh does not wait for the host.
- **First load after a start:** the page frame appears at once with a loading note; before, the page stayed empty until every session transcript was read.
- **Helper LLM lock:** on a file system without hard links, taking over a stale lock no longer deletes a lock that became live in the meantime.
- **Tokens by agent:** an agent recorded again after a resume, or recorded under its task number, is counted once.
- `dashboard.py --help` prints the usage instead of starting a server.
- **Pre-compaction guard:** the soft limit counts as passed at the request that passed it, not at the next hook call, so a handover or memory file written in the same turn is fresh.
- `record_file_write` (the write log for `t-done --auto-size`) also records `apply_patch` calls with patch-only inputs (no `file_path`); the path is taken from the first `*** Add/Update/Delete File:` header.
- **Test suite:** a stand-in `claude` is first on `PATH`, so no test starts the installed CLI; the "calls in comments/strings are not indexed" check in `tests/test-kit-features.py` uses a unique call name.

## 10.10.0 - 2026-12-14

### Added
- **Pre-compaction guard (`precompact_guard.py`):** once the master's context passes the soft limit, the prompt hook adds a `CRITICAL: write handover, reference docs, memory BEFORE compaction` line, the Stop hook blocks the end of the turn once, and the PreCompact hook answers `{"decision":"block"}` until the handover file (and the optional `precompact_guard.memory_dir`) is newer than the first soft-limit crossing. `PRECOMPACT_GUARD_OFF=1` disables it; it fails open.
- **Compaction buffer:** `context-tune --apply-claude` writes `autoCompactWindow` = hard limit + `context_tuning.compact_buffer` (0 = none), so the provider's own compaction lands after the soft limit.
- **Idle-ready compaction:** `master.py compact-ready [--json] [--transcript FILE]` reports READY or DEFERRED with reasons (running sub-agents, live registered processes, unread inbox posts, stale handover, merge/rebase/cherry-pick/`index.lock` in progress, recent model request). With `main_context.auto_compact`, the hard-limit hook prints `compaction deferred: <reasons>` until the master is ready.
- **Task state DONE, PRE-RELEASE:** `t-prerelease N [NOTE]` keeps a finished task open until the release commit; `t-release [--project NAME] [NOTE]` closes all of them. The task loop and the dashboard hold such a task like a paused one.
- **Parallel working copies:** `master.py copy JOB` clones the committed HEAD into one folder per agent (`--source`, `--dest`; config `copies.source` / `copies.dir`); `copies` lists them. `merge-copies JOB...` applies each copy's changes with `git apply --3way` without committing, runs `--test CMD` after each copy, stops at the first conflict and resumes on rerun (`--dry-run`, `--force`, `--keep-both`, `--verbose`).
- **Question task links:** `q-add --task N[,N]` links questions to tasks (shown in `q-show`, `q-list`, `t-show`, `report --by questions` and the dashboard). `t-list`, `q-list`, `t-pause` and `t-resume` accept `--unassigned`; `t-project` and `q-project` label entries.
- **Provider self-test:** every provider with ledger activity in the last 7 days must show a model list and a remaining allowance; each gap opens one deduplicated improvement note (`dashboard.py --self-test`, Providers panel). Adds the known Gemini model list and a plan-budget allowance (`provider_quotas.budgets.<provider>`).
- **Helper LLM (`helper_llm.py`):** an optional free model on an Ollama-compatible server for small background jobs (off by default; one request at a time, a failing server is skipped for `down_ttl` seconds, no prompts logged). `doc-search.py q` and `code-search.py q` can rerank their best matches with it (`--helper` / `--no-helper`); `master.py helper status | ask | index`.
- **Search:** `code-search` indexes XML, `.properties`, JSON/JSON5 and YAML data entries (`code_search.data_entries`, `--code` / `--data`, `outline FILE`). `index-watch.py` re-indexes in the background; queries refresh a stale index after 15 s (`--no-index` skips). `smk setup --mcp` merges the `session-master-search` server into `.mcp.json`.
- **Task loop:** starts every runnable pending task up to the free slots (`task_loop.max_parallel`, default 6), nudges once for a finished agent whose task is still open, and reports tasks whose agents have all finished. Timings `stop_gap_seconds` 30, `inbox_gap_seconds` 120, `interval_seconds` 30, `stall_seconds`, `repeat_seconds`; `require_quota` setting; `task-loop status` shows heartbeat, stop/pause state and last error.
- **Dashboard:** tokens-per-hour table under the token chart; task groups by job-name words (`task_category_hints`); an "N hidden by the project filter" hint; sub-agent rows show tokens, requests, start and model.
- **Watchdog:** a quiet status file is not announced while the agent shows live signs (`tooling.watchdog_live_minutes`, default 60). A finished agent's report is forwarded once to the master's inbox as `agent-report`.
- **CLI:** `test-kit.sh --summary`; `brief JOB --register-only` / `--write FILE`; `q-answer N -- TEXT`; `master.py push-record` / `push-check` and an example pre-push hook count daily pushes (`push_limit_per_day`, default 3).

### Changed
- The configuration file is `session-master-config.json` (older names are still read).
- Hard-rule and brief templates say "Make minimal code changes".
- `dashboard --stop` only stops a process that answers like a dashboard.
- Benchmark output goes to `$SESSION_MASTER_BENCH_DIR`, else `$XDG_CACHE_HOME/session-master-kit/bench`, else `~/.cache/session-master-kit/bench`.
- `install` removes leftover temp files of an interrupted install and lists files that left the kit (`--prune` moves them to `.state/`).
- `doc-search` and `code-search` exit 1 when nothing is found; `todo-open.py` without a TODO file prints `no TODO.md (0 open items)` and exits 0.

### Fixed
- An inbox post is no longer lost when the previous post was cut mid-line; a lease whose heartbeat lies in the future is judged by its owner.
- Hooks fail open on non-object payloads and wrongly typed fields; `fd` redirects (`2>&1`) no longer count as writes to protected files.
- Missing option values print the usage and exit 2; `Q12` / `T12` are accepted everywhere; corrupt ledgers are kept as `ledger.json.corrupt-*`.
- **Dashboard:** task-group USD includes agent token events and an "unattributed" row makes groups add up to the window totals; runs in both the token ledger and the statistics are counted once; failed SQLite inspection, malformed ledger rows and unknown routes (now 404) no longer break the page.

## 10.9.0 - 2026-12-14

### Added
- **Task state PAUSED:** `t-pause N [REASON]` / `t-resume N`, bulk `--project NAME` forms, and `t-list --paused`. A paused task stays open, is listed after active ones and is skipped by the task loop and `t-progress --next`; `t-status` resumes it and `t-done` is allowed. Dashboard: PAUSED badge, dimmed card, Pause / Resume buttons and a "Hide paused" toggle.
- **Question projects:** `q-add --project NAME` stores a project label like `t-add` (default `MASTER_TASK_PROJECT`, else the project folder name); `q-list --project NAME` and `t-list --project NAME` filter by it. The dashboard project selector covers open tasks, completed tasks and open questions.
- **Per-model context limits (opt-in):** with `context_tuning.enabled`, the main-context hook uses a hard/soft limit per model, computed from `session-stats.jsonl` as the restart point with the lowest cost per useful request. Floor per tier (`min_hard_limit`: top and deep 200k, mid 150k, light 100k); ceiling `max_hard_limit` (default `main_context.hard`). Medians cover 7 days; the active limit moves only when the recommendation differs by more than 10 %; recomputed at most daily.
- **`master.py context-tune [--json] [--dry-run] [--ledger F] [--apply-claude [--settings F]]`** prints per model the inputs and the result plus the native compaction setting per provider; `--history [N] [--model M]` prints the recompute history.
- **Compaction at the hard limit:** `main_context.auto_compact` (opt-in) makes the hard-limit message ask for the handover first and then for exactly one user action (`/compact`, `/compress` on Gemini CLI). Claude Code `autoCompactWindow` per model is written with `--apply-claude`.
- **Compaction safety:** a PreCompact/PreCompress snapshot of the master role, lock fence, running agents and handover; SessionStart `compact` re-checks the live lock and re-injects role, agents and handover pointer. `compactions.jsonl` logs each compaction; new plugin event `post_compact`.
- **Root-folder scripts:** `add-task`, `dashboard` and `update`, each as `.sh` and `.bat` (`kit_cli.py`).
- **Dashboard sub-agent console:** a row opens a modal with the newest 200 lines (at most 64 KB) of the agent's transcript, refreshed every 3 s via `GET /api/agent-output?name=NAME`.

### Changed
- **JSON5 configuration:** the example configuration is `session-master-config.json` (a comment on every setting). The kit reads `session-master-config.json`, then `session-master.json`, then `session-master.example.json` in `.claude/` and in the kit folder (the later folder wins per key). `providers.json5_loads` accepts comments, trailing commas, unquoted and single-quoted keys and strings, and hex and signed numbers.
- **Ollama host:** the kit queries `SESSION_MASTER_OLLAMA_HOST`, then `ollama_host` in the configuration, then `OLLAMA_HOST`. Host names resolve IPv4-first and are cached for 10 minutes, so mDNS names (`host.local`) no longer wait about 5 s for an IPv6 answer; `/api/tags` results are cached per process (60 s; failures 15 s).
- Hook and settings examples moved from `hooks-examples/` to `examples/hooks/`.

## 10.8.1 - 2026-12-14

### Added
- **Modal dashboard dialogs:** the page behind a dialog is inert, focus stays inside, and a backdrop click no longer closes it. Auto-refresh waits while a dialog, popover or menu is visible.
- **Kit checkout guard:** ledger writes refuse to write the ledger of a kit checkout unless `MASTER_LEDGER_FILE` or `SESSION_MASTER_KIT_LEDGER_OK=1` is set.

### Fixed
- **Windows file sharing:** atomic writes and unlinks of shared state retry `PermissionError` for up to 2 s; readers retry too.
- **Corrupt state:** an unreadable `master.json` is moved aside by `claim` (`master.json.corrupt-<time>`); an unparseable `procs.json` / `file-locks.json` is backed up, not overwritten; a broken inbox line shows as a placeholder post.
- **Token records:** `agent-done` adds no second record when `t-tokens --agent` already recorded the agent; `t-tokens N --note REASON -- -TOKENS` records a correction. Codex cached and reasoning tokens and Gemini cached prompt tokens are no longer counted twice.
- **Dashboard:** concurrent requests share one snapshot computation; one-shot `dashboard --json/--once/--html` time out after `MASTER_DASHBOARD_TIMEOUT` (default 120 s); restart on Windows starts a new process; the hourly chart no longer counts a transcript twice.

## 10.8.0 - 2026-12-14

### Added
- **Task loop:** Stop/UserPromptSubmit hooks and an optional background loop push the master to start pending tasks and check tasks stalled for over 5 minutes. `task-loop start|stop|status`; autostart on claim and handover-start; `SESSION_MASTER_NO_TASK_LOOP=1` disables it. Skipped for a non-master, a paused session or low provider quota.
- **Lease locks:** heartbeat leases with TTL, jittered backoff and guarded stale reclamation; the file-claim registry uses a lease (fixes a lost-write race).
- **Model tiers:** the Agent hook refuses top/deep sub-agent models without a brief reason and warns when no model is set (mid by default).
- **CLI:** `t-show N` / `q-show N`; `inbox` hides the master's own posts (`inbox --full`); `brief --repo PATH`, `brief --task`; `close-status --auto`; `t-add -- TEXT`; `installer.py --drift TARGET`; status-file watchdog.

### Changed
- `master.py` is split into `master_lock.py`, `master_state.py`, `master_hooks.py`, `master_tooling.py` and `master_plugins.py`; behaviour is unchanged.
- Hook and settings examples moved from the repository root to `hooks-examples/`.
- A task left in progress by a finished agent returns to idle with a note.

### Fixed
- `_opt` no longer crashes when a flag is last; an explicit `SESSION_MASTER_PROVIDER` wins over ancestor detection.

## 10.7.1 - 2026-12-14

### Added
- **`smk setup .`:** the packaged CLI prepares a project; the package includes the dashboard assets.
- **Task progress plugin:** `task-loop-check` reports pending and stalled tasks; pause or resume checks for the current master session without changing provider preferences.

### Changed
- Model tiers and context limits are set per provider. Routine agent briefs default to the mid tier; top and deep tiers need a task and a justification. Activity labels stay available for reporting.
- The dashboard title link and version check use the same repository URL.
- Pending tasks can be edited from their details panel without losing existing settings; dashboard forms warn before discarding unsaved edits.

## 10.7.0 - 2026-12-13

Support for 11 coding-agent providers.

### Added
- **Providers:** the installer creates handover instructions for Claude Code, Gemini/Antigravity, GPT/Codex, Cursor, Windsurf, Cline, OpenCode, Aider, GitHub Copilot CLI, Kiro and Ollama; `install --dry-run` previews the changes and project-authored files are preserved. Provider hook examples ship with the installed kit.
- **Model pickers** show verified Codex models and installed Ollama models and distinguish an empty catalog from a failed probe.
- **`master.py quota`** checks provider availability before delegation (Codex account limits, transcript signals, local budgets, manual overrides).
- **Dashboard:** create, start, prioritize and close tasks, answer questions, and configure provider routing and quota thresholds; panel settings and token chart ranges persist across refreshes. The SQLite panel shows search yield, empty reads, mean and p95 command latency, file reuse and reindex counts for Code and Docs.
- **Coordination:** master claims and elections advance a persistent fencing token and use process start times to detect PID reuse; when ownership cannot be verified, the kit preserves the lock and blocks protected writes. Ledger writes are atomic. `archive-state` archives handled inbox posts and closed items.
- **Plugins:** `master_notes` lets agents request questions for master review (`improvements queue` turns actionable notes into tasks); the host telemetry plugin records bounded events with hashed identifiers.

### Fixed
- Startup on Python 3.8-3.11, Windows locking and transcript discovery.

## 10.5.1 - 2026-12-11

### Fixed
- **CI:** the optional macOS run is its own `macos` job (`timeout-minutes: 20`, `continue-on-error`) that `release` does not need; a macOS runner that never started no longer cancels the `unix` job and skips `release`.
- `tests/test-kit-1020.py` accepts `wait 0s` or `wait 1s` in the task `- Ledger:` line.

## 10.5.0 - 2026-12-10

### Added
- **Duplicate-read guard (`reread-guard-hook.py`):** an opt-in PostToolUse hook that nudges the agent to use `code-search.py` / `doc-search.py` when an unchanged file is read `reread_guard.threshold` times (default 3).
- **Per-provider context thresholds:** `by_provider.{claude,gemini,gpt}` overrides in `main_context` and `context_cap`.
- **Cross-provider mailbox:** `post --to TARGET` and `inbox --for TARGET` give durable addressed messages in `master-inbox.jsonl`.
- **File claim leases:** `lock-files JOB PATH...`, `unlock-files JOB` and `file-locks` keep advisory claims in `<state_dir>/file-locks.json`; `master.py hook` blocks edits by other live sessions to claimed files.
- **Efficiency and USD reporting:** `master.py report` shows cache hit, re-reads and estimated spend (`pricing` in the configuration) and a `providers` table (`--by provider`, `--metric usd`).
- **Live dashboard (`dashboard.py` / `master.py dashboard [--port 8765] [--once] [--html FILE] [--json]`):** a stdlib HTTP server with the context meter, spend, provider comparison, top activities, open tasks and questions, active agents and file locks.

## 10.4.0 - 2026-12-10

Native support for Gemini (Antigravity and Gemini CLI) and GPT (OpenAI Codex) next to Claude Code.

### Added
- **Provider layer (`providers.py`):** session and process detection for `claude`, `agy` / `gemini` / `antigravity` and `codex`, plus neutral environment aliases (`SESSION_MASTER_PROJECT_DIR`, `SESSION_MASTER_DIR`, `SESSION_MASTER_PID`, `SESSION_MASTER_PROVIDER`).
- **Multi-protocol hooks:** the hooks detect Antigravity, Gemini CLI, Codex and Claude Code payloads and normalise tool names (`run_command` / `run_shell_command` / `shell` to `Bash`, `edit_file` / `replace` / `apply_patch` to `Edit`, `invoke_subagent` / `spawn_agent` to `Agent`).
- **Multi-provider transcripts:** `session-stats.py [--provider claude|gemini|gpt|all]` and the hooks read the transcripts of all three providers.
- **Model tiers per provider:** `top`, `mid`, `light` and `deep` map through `model_tiers`; explicit model names pass through.

## 10.3.1 - 2026-12-10

### Fixed
- **Release job race:** two quick pushes ran two release jobs in parallel and the second `gh release create` failed. The release job runs in concurrency group `release-main` (one at a time, none cancelled), and the skip check also asks the remote (`git ls-remote --tags origin`) for the tag.

## 10.3.0 - 2026-12-10

### Added
- **`fable` model tier:** an exception tier for agents that need extended thinking beyond the top model; never a default. `brief JOB --model fable` is refused without `--fable-reason "TEXT"` (at least 20 characters); the brief's MODEL line then reads `fable (reason: TEXT)`. The default model stays `top` (opus).
- **Report periods:** `master.py report --daily | --weekly | --monthly` equals `--days 1 | 7 | 30` with a trend against the previous period of the same length; combining them with each other or with `--days` is refused.

## 10.2.0 - 2026-12-10

Per-task token, time and model accounting, and the `report` command.

### Added
- **Ledger fields:** every new ledger event gets `ts` with the UTC offset and `kit` (the kit `VERSION`); new items get `batch` (`--batch ID` sets it).
- **Tokens, time and model per task:** `t-tokens N[,N] TOKENS [--seconds S] [--model ID] [--agent A] [--kind K] [--note TEXT]` (`1200`, `340k`, `1.2M`; seconds or `45s`, `1.5h`, `2h10m`, `1d4h`). `brief JOB --task N[,N]` and `agent-add ... --task N[,N]` link an agent to tasks; `agent-done AGENT [--tokens N] [--model ID] [--kind K] [--task N[,N]] [--seconds S | --duration-ms MS]` writes a `tokens` event for every linked task and splits one count evenly over several tasks.
- **Task fields:** `t-add --category C` / `t-set N --category C` (config `task_categories`); `t-done N RESULT --outcome done|failed|superseded|cancelled|duplicate`; `t-reopen N --reason markup|taste|bug|misread|other`; `t-redo`, `t-spend N --usd X`, `t-wait N start|end`, `t-link`, `t-size`, `t-check`.
- **Question fields:** `q-add --task N --agent JOB --session NAME --model ID --source chat|demo|review|agent-report --category taste|story|technical|rules|spend|release --blocks N[,N]`; `q-asked N --reason TEXT`; `q-answer --type`; `q-cost N [--tokens T] [--usd X]`; `q-rule`.
- **`report [--days D] [--by task|category|kind|model|kit|activity|tool|file|questions] [--metric tokens|time|usd] [--top N] [--md]`:** ranked tables with share of the total and, with `--days D`, the trend against the D days before.
- **Plugin API 10.2.0:** events `t_tokens` and `ledger_event`.
- All new writes are master-only (`BLOCKED (master lock)` in other sessions).

## 10.1.0 - 2026-12-10

### Added
- **Plugin hooks:** `master.py prompt-hook` (UserPromptSubmit), `session-hook` (SessionStart), `post-hook` (PostToolUse, observe only) and `event-hook` (SubagentStop, PreCompact, Notification, SessionEnd) call the plugin callbacks `on_prompt`, `on_session_start` and `on_post_tool` and fire the events `subagent_stop`, `pre_compact`, `notification` and `session_end`. All fail open.
- **Plugin API 10.1.0:** `api.emit` (events `plugin.<plugin>.<event>`), the actions `api.post`, `api.ask`, `api.task`, `api.spawn`, `api.after_demo`, `api.lock`, `api.notify` (`MASTER_NO_NOTIFY=1` disables) and `api.run` (list arguments only, process group killed on timeout, output capped at 4096 characters), and storage `api.sqlite(name)`.

## 10.0.0 - 2026-12-10

### Changed
- **One kit folder per project:** the kit installs into `<project>/session-master-kit/` with its scripts, `VERSION`, `templates/`, and the project's own `plugins/`, `briefs/` and `session-master.json`. `master.py install PROJECT [--dry-run]` copies changed kit files atomically and never touches `plugins/`, `briefs/` or the configuration.
- **Project from the script location:** scripts in `<project>/session-master-kit/` use `<project>` regardless of the working folder. `session-master-kit/session-master.json` is read after `.claude/session-master.json` (kit-folder keys win).

### Added
- **Configuration keys:** `state_dir` (`CLAUDE_MASTER_DIR` wins), `messages` (rewording of hook, inbox, Stop-hook, election and brief texts with `{fields}`), `questions_head`, `tasks_head`, `tooling.brief_write` and `tooling.handover_template`.

## 9.10.2 - 2026-12-10

### Added
- `PLUGINS.md`: the plugin development and adoption guide (trust model, quick start, folder layout, API reference, events table, `hook_check` decision format, error isolation, load order, `requires`, the example plugins, a test template, troubleshooting).

## 9.10.1 - 2026-12-10

### Fixed
- **`ledger-import`** keeps multi-line entries word for word (stored in the `add` event as `raw` and `raw_closed`), so regenerated views are byte-identical to the source markdown.
- `ledger-stats` no longer counts imported closes as "closed today".
- Session detection ignores MCP node servers: `is_claude_cmd` matches `node` / `bun` only when a path part is named `claude-code` (as in `.../@anthropic-ai/claude-code/cli.js`).

## 9.10.0 - 2026-12-10

### Added
- **Plugins:** every `plugins/*.py` with a `register(api)` function (config `plugins.dirs`, `plugins.files`) is loaded in name order; files starting with `_` are skipped; `plugins.enabled` / `plugins.disabled` select plugins and `MASTER_NO_PLUGINS=1` loads none. A failing plugin is reported in one stderr line and skipped; the kit never downloads plugins.
- **Plugin API 9.10.0:** `command`, `on_claim`, `on_status`, `on(event, func)` for `agent_add`, `agent_done`, `proc_add`, `proc_end`, `q_add`, `q_answer`, `t_add`, `t_done` and `handover_check`, `brief_pitfalls`, `hook_check` (PreToolUse allow/deny; deny wins), `config(section)`, `state_path(name)` and `log(...)`.
- **`master.py plugins [--check]`** lists loaded, failed, skipped and disabled plugins; `--check` exits 1 on any problem.
- **Example plugins** in `examples/plugins/`: `deploy_gate`, `keep_awake` and `activity_log`.

## 9.9.0 - 2026-12-10

### Added
- **Ledger for questions and tasks:** an append-only JSONL file (`docs/ledger.jsonl`; config `tooling.ledger_file`, env `MASTER_LEDGER_FILE`) with the events `add`, `asked`, `note`, `status`, `answer`, `superseded`, `done`, `reopen`. It is the source of truth; `open-questions.md` and `open-tasks.md` are views regenerated after every `q-*` / `t-*` write.
- **Question options:** `q-add` warns when option (b) or later is labelled but (a) is not; `q-add --supersedes N` moves Q N to Answered as `superseded by Q<new>`.
- **STOP POINT:** an optional brief field naming an assumption to measure first; if the measurement contradicts it, the agent stops and reports options with costs.
- **`context_cap_hook`:** config key (`"off"` or `"on"`, default `"on"`) that disables `context-cap-hook.py` and silences the `claim` warning.

### Changed
- `proc-wait` runs best with Bash `run_in_background` and `timeout` 7200000; it prints `re-arm: start proc-wait again` when stopped by SIGTERM.

## 9.8.0 - 2026-12-09

### Added
- **`feedback-ledger.py`:** a ledger for feedback items (one JSON file each) with the statuses OPEN, FAIL, PASS, QUESTION, WAIVED, LEGACY and EMPTY and the commands `scan`, `verify`, `assign`, `waive`, `ack`, `waive-before`, `baseline`, `open`, `report`, `installed` and `stop-hook`. Config key `feedback_ledger`. The Stop hook blocks once per new unassigned item and fails open.
- **Haiku tier** in the model tiering text: read-only mechanical sweeps with a clear pass/fail, never judgement, design, code edits or user questions.

### Changed
- `"context_cap": false` (or `"enabled": false`) silences the `CONTEXT CAP hook NOT installed` line of `claim`.
- `master.py` subcommands with missing or wrong arguments print one usage line and exit 2.

## 9.7.2 - 2026-12-09

### Added
- **Release job** in `.github/workflows/tests.yml`: on a push to `main`, after the `unix` and `windows` jobs pass, it creates tag `v<VERSION>` and a GitHub release with `session-master-kit-<VERSION>.zip` and this file's section for that version as the notes, unless the tag exists.

## 9.7.1 - 2026-12-09

### Changed
- CI: the `macos-latest` entry is optional (`continue-on-error`) and emits a `::warning` instead of failing the run.

## 9.7.0 - 2026-12-08

### Added
- **Handover size check:** `claim` and `handover-age` print `HANDOVER TOO BIG` above 60 lines or 5000 characters (config `handover.max_lines`, `handover.max_chars`).
- **`master.py start-load`** prints the characters and estimated tokens of every file loaded at session start, biggest first.
- **`todo-open.py`** prints the TODO file (`--file`, config `todo_file`, default `TODO.md`) without AUDIT blocks.
- **`close-status --all "REASON" [--min-hours H] [--dry]`** closes every listed status file not updated for H hours (default 24).

## 9.6.0 - 2026-12-08

### Added
- **Question defaults:** `q-add --default "keep as is"` (or `--default b`) stores `- Default (OK =): ...`; `q-note N[,N]` prints a one-line text for demo notes.
- **Build check:** `build-stale.py` adds `WAIT for agent X` when a running agent's status file or brief names a newer source file; `master.py code-agents [FILE...]` lists such agents.
- **`close-status JOB "reason"`** appends a dated line and `STATUS: DONE`.
- **Main-context hook (`main-context-hook.py`, UserPromptSubmit):** over the soft limit (200k) it suggests a new session at the next break; over the hard limit (300k) it tells the session to hand over. Config `main_context`.

## 9.5.0 - 2026-12-08

### Added
- **One shared index per project:** `code-search.py` and `doc-search.py` store their SQLite files in `$CLAUDE_RAG_DIR`, else `<state dir>/rag`, outside the repository.
- **Worktrees share the index:** a git worktree resolves to its main checkout.
- **Root guard:** an index remembers its source folder; `index` for another folder exits 2 with a hint (`CLAUDE_RAG_DIR` for a separate index, `--force-root` to replace it).

## 9.4.0 - 2026-12-08

### Added
- **Exact session identity:** `claim` stores the Claude Code session id and messaging socket in the lock.
- **`brief` writes the brief file** to `tooling.briefs_dir`/JOB.md; `brief-check JOB` exits 1 while `<placeholders>` are left; `brief --continues JOB2[,JOB3]` lists the continued job's status file first.
- **GitHub Actions** (`.github/workflows/tests.yml`): `tests/test-kit.sh` on Ubuntu (Python 3.12 and 3.8) and macOS, `tests/test-kit-windows.py --real` on Windows.

### Changed
- `code-search.py` and `doc-search.py` open SQLite in WAL mode with a 30 s busy timeout, so several processes can share one index.

## 9.3.0 - 2026-12-07

### Added
- **`brief JOB` registers the agent** (`--no-register` only prints).
- **Load warnings:** `brief` and `agent-add` warn when the 1-minute load exceeds `tooling.max_load` (default 12) or `tooling.max_heavy_agents` (default 4) agents run.

### Changed
- `after-demo`, `post`, `q-add`, `t-add` and `brief` refuse text that starts with `-`.
- The after-demo watcher starts detached with its own log (`after-demo.log`).

## 9.2.0 - 2026-12-07

### Added
- **`code-search.py`** (SQLite FTS5, standard library only): `index`, `q "words"`, `def NAME`, `outline CLASS [REGEX]`, `callers NAME`, `callees SYMBOL`, `uses TYPE`, `hier CLASS`, `stats`. Per symbol it returns file:line, signature and first doc sentence, plus a call, `new T`, member-use and class-hierarchy graph. Java has a brace parser; other languages use patterns.
- **Configuration:** the key `code_search` (or `index --config FILE`) sets `roots`, `extensions`, `exclude_dirs`, `exclude_regex`, `include_regex`, `skip_fts_owners` and `data_files`.

## 9.1.1 - 2026-12-07

### Added
- README "Measured token savings": a before/after table refreshed from the stats ledger with every release.

## 9.1.0 - 2026-12-07

### Added
- **Token statistics:** `session-stats.py` reads the Claude Code transcripts of the project (main session and sub-agents) into a ledger in the state dir: requests, input, cache-read, cache-creation and output tokens, base and peak context, tools with result size and cost weight, biggest results and files read more than once.
- **`doc-search.py`** (SQLite FTS5, BM25): `q "question"` returns the top 3 matching doc sections instead of whole files; `section FILE "Heading"`, `toc FILE`, `index`, `stats`. Config key `doc_search`.
- **Context-cap hook (opt-in):** `context-cap-hook.py` tells a sub-agent whose context passes the cap (default 150k tokens) to write its status file and finish, again at 1.5 x the cap. `STATUS: PARTIAL <what is left>` counts as a final status line.
- **Versioning:** the `VERSION` file and `master.py version`. Tests moved into the kit: `tests/`.

## 9.0.0

### Added
- **OS independence:** `master.py` and the hooks run on macOS, Linux and Windows with Python 3.8+ and the standard library only; OS differences sit in the "PLATFORM HELPERS" section of `master.py` (file locks, process table, session detection). `session-procs.py` replaces the zsh script. `master.py platform-check` self-tests the helpers.
- **Keep-awake** on every OS: `caffeinate` (macOS), `systemd-inhibit` (Linux), `SetThreadExecutionState` (Windows).

## 8.0.0

### Added
- **Tasks file:** `t-add`, `t-list`, `t-status` and `t-done` keep open work in `docs/open-tasks.md`. The questions and tasks files are master-only by default.

## 7.0.0

### Added
- **`STATUS: DONE`** (or `STATUS: FAILED <why>`) ends an agent's status file; `procs`, `proc-wait` and `status-all` use it.
- **Auto-register hook:** a PostToolUse hook on the Agent tool registers every agent whose brief names a status file.
- `status-all`, `archive`, `handover-age` (`HANDOVER STALE` warning); numbered questions (`q-add` needs `--title`) with a Stop-hook reminder.

## 6.0.0

### Added
- **Keep-awake:** `master.py caffeine [MINUTES|stop|status]` keeps the machine awake; each master action renews it to one hour (`MASTER_NO_CAFFEINE=1` turns that off).

## 5.0.0

### Added
- **After-demo queue:** `after-demo "cmd"` runs queued commands once the open demo or app has closed.
- **Questions file:** `q-add`, `q-list`, `q-asked` and `q-answer` keep unanswered questions in `docs/open-questions.md`.
- **`brief JOB`** fills the brief template; `build-stale.py` reports whether sources are newer than the last build.

## 4.0.0

### Added
- **Debounced batching:** related user messages wait 20 seconds so they reach an agent as one message; stop and cancel messages go out at once.

## 3.0.0

### Added
- **Token savings:** model tiering, one owner agent per job, short HOW TO sections and a fixed six-line report.
- **Token ledger:** `agent-done --tokens` records each finished agent; `tokens` shows totals by kind and model.

## 2.0.0

### Added
- **Hard-rules file** that every agent must read, enforced by `agent-brief-hook.py`; a brief template with acceptance checks and a judgement-calls section.
- **Install gate (optional):** `write-gate-hook.py` allows writes into important output folders only through the project's install script.

## 1.0.0

### Added
- **Master session:** the newest session claims a master lock; if no master is alive, the youngest live session is elected.
- **Durable inbox** for reports and questions, a **process and agent registry** with orphan and quiet detection, and a **hook** that keeps protected files and master-only commands to the master.
- `session-procs.sh` lists what a session still has running.


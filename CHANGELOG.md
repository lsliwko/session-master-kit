# Changelog

All versions were developed and tested with Claude Code on macOS. 9.0.0 adds Linux and Windows.

**Versioning (from 9.1.0, `VERSION` file, `master.py version`):** MAJOR.MINOR.PATCH.
- **MAJOR** = breaking: state file format changes, commands or arguments removed or changed, hook configuration the user must change, any upgrade that needs a migration step.
- **MINOR** = new features, commands or hooks that are backward compatible: old state files and old `settings.json` hooks keep working.
- **PATCH** = fixes and docs only.
Releases before 9.1.0 were first numbered v1–v9; they are listed here as 1.0.0–9.0.0.

## 10.1.0
Backward compatible (minor): new commands, plugin API calls, events and payload fields; nothing existing changes or is removed. Projects without the new hook entries see no difference.
- **Plugin hooks.** `master.py prompt-hook` (UserPromptSubmit): every plugin's `on_prompt(prompt, data)` text, joined with newlines in plugin name order, is printed as `hookSpecificOutput.additionalContext`. `master.py session-hook` (SessionStart): `session_start` event, then `on_session_start(source, data)` texts as SessionStart context. `master.py post-hook` (PostToolUse): `on_post_tool(tool_name, tool_input, data)`, observe only. `master.py event-hook`: SubagentStop, PreCompact, Notification, SessionEnd -> events `subagent_stop`, `pre_compact`, `notification`, `session_end` with the hook fields. `stop-hook` fires the `stop` event before its reminder. All fail open (exit 0; bad JSON = no output; callback exceptions one stderr line). Optional entries in `settings.plugin-hooks.example.json` (+ `.windows.`).
- **New kit events.** `master_claim`, `inbox_post`, `q_asked`, `brief_written`, `after_demo_queued`, `after_demo_done` (fired by the detached watcher).
- **Payload rules.** Existing events keep their fields and gain absolute `*_path` fields (`status_path`, `log_path`, `questions_path`, `tasks_path`, `ledger_path`, `handover_path`); every `*_path` field gets `*_size` (bytes, None when missing); string fields longer than 4096 characters are cut with a `[truncated N chars ...]` marker.
- **Plugin API 10.1.0.** `api.on_prompt`, `api.on_session_start`, `api.on_post_tool`; `api.emit(event, payload)` for custom events `plugin.<plugin>.<event>` (accepted by `api.on`); actions `api.post`, `api.ask` (options rendered `(a) ... (b) ...`), `api.task`, `api.spawn` (detached, registered like `proc-add`), `api.after_demo`, `api.lock` (cross-process lock context manager), `api.notify` (desktop notification; `MASTER_NO_NOTIFY=1` disables), `api.run` (short command, list args only, process group killed on timeout, output capped at 4096 characters with the rest in `*_path` files, logged to `plugin.log` and to the new optional config key `plugin_command_log`); storage `api.sqlite(name)` (private per-plugin database, WAL, busy timeout 5 s, autocommit, one cached connection per process). Actions run the CLI code with their console output in `plugin.log`, return None/False on any refusal or error; `ask`/`task` keep the master-only rule. No call starts an agent.
- `plugins` lists `prompt`, `post-tool`, `session-start` callback counts. Built-in names `prompt-hook`, `post-hook`, `session-hook`, `event-hook` (a plugin command with one of these names is refused).
- Docs: PLUGINS.md complete events table (event, trigger, payload, effect, since, example), sections 11 (hook entries), 12 (actions and storage), 13 (data in events); test template paths fixed for 10.0.0. INSTRUCTIONS "10.1.0", README.
- Tests: `tests/test-kit-1010.py` (hooks, events, path fields + cap, emit, sqlite with two writer processes, actions incl. master-only refusal and lock contention, `api.run` timeout kill / output cap / no-shell refusal / command log, settings examples), wired into `tests/test-kit.sh`.

## 10.0.0
Major: the install location changed, so the hook paths in `.claude/settings.json` change; `migrate` moves older installs.
- **One kit folder per project.** The kit installs into `<project>/session-master-kit/`: scripts, `VERSION`, `templates/`, plus the project's own `plugins/`, `briefs/` and `session-master.json`. The kit checkout has the same folder (`tools/session-master/` and `templates/` moved into `session-master-kit/`).
- **`master.py install PROJECT [--dry-run]`.** Installs or upgrades from a kit checkout: copies changed kit files atomically, skips unchanged ones, never touches `plugins/`, `briefs/`, `session-master.json`; names an older `tools/session-master/` install; refuses to install into its own folder.
- **`master.py migrate [--from DIR] [--update-settings] [--dry-run]`.** Moves an older install (default `tools/session-master/`, or a forked folder) into the kit folder: plugins, briefs, config merged into `session-master-kit/session-master.json` (paths into DIR rewritten), kit scripts at the old paths replaced by forwarders, kit data files removed, other files kept, every change backed up under `<state dir>/migrate-backup/<timestamp>/`; lists hook commands naming the old paths, `--update-settings` rewrites them. Idempotent.
- **Forwarders.** `NAME.py` at an old path runs `session-master-kit/NAME.py` in-process (`runpy`; same arguments, stdin, stdout, exit code, target `__file__`); imported, it loads the target's names. `NAME.sh` forwarders `exec` the target.
- **Project from the script location.** Scripts in `<project>/session-master-kit/` use `<project>` regardless of the cwd or `$CLAUDE_PROJECT_DIR`; other locations keep `$CLAUDE_PROJECT_DIR` / nearest `.git`/`.claude`. `doc-search.py` and `code-search.py` still follow the cwd (worktrees).
- **Config file in the kit folder.** `session-master-kit/session-master.json`, read after `.claude/session-master.json` (kit-folder keys win), by every kit script.
- **New config keys.** `state_dir` (state folder; `CLAUDE_MASTER_DIR` still wins), `messages` (rewording of hook, inbox, Stop-hook, election, brief and agent-brief-hook texts with `{fields}`; bad templates fall back to the default), `questions_head` / `tasks_head`, `tooling.brief_write` (false = print the brief skeleton only), `tooling.handover_template`. Defaults `tooling.template`, `tooling.briefs_dir` and the handover template now point into the kit folder.
- `agent-brief-hook.py` names the configured brief template in its block text (`messages.brief_hook_blocked` replaces it).
- Tests: `tests/test-kit-10.py` (install, upgrade, project resolution, config precedence, state_dir, messages, brief_write, helper scripts, migrate with forwarders, fork migration); the plugin end-to-end test installs and upgrades with `master.py install`.
- Plugin API unchanged (`api.version` 9.10.0).

## 9.10.2
Docs only (patch); no code changes.
- **`PLUGINS.md`: plugin development and adoption guide.** Purpose and trust model, quick start, folder layout and config keys, skeleton, API reference table, events table with payload fields, `hook_check` decision format, error isolation, load order, `requires`, the three example plugins walked through, a test template, adoption checklist and mapping table for a forked `master.py`, upgrading, troubleshooting, best practices. INSTRUCTIONS "Plugins" keeps the install steps and points to PLUGINS.md for the reference parts.
- Tests: doc checks in `tests/test-kit.sh` also require `PLUGINS.md` (plugins folder path, `plugins --check`, migration heading).

## 9.10.1
Fixes only (patch); no new commands, no format changes.
- **`ledger-import` keeps multi-line entries word for word.** An entry that the add/state events cannot rebuild byte for byte (extra sub-bullet lines, trailing blank lines) is stored verbatim in its `add` event (`"raw"`, plus `"raw_closed"` for an answered/done entry). The views regenerated after the import, and after later writes, are byte-identical to the source markdown; verbatim entries can still be answered, done, reopened and noted. The "differs from the old file" warning no longer appears for such entries.
- **`ledger-stats`: imported closes are not "closed today".** Close events marked `"imported": true` are excluded from the "closed today" count (they were already excluded from the time-to-close median).
- **Session detection ignores MCP node servers.** `is_claude_cmd` matches `node`/`bun` only when a script path has a path part named `claude-code` (e.g. `.../@anthropic-ai/claude-code/cli.js`), not any path containing the text `claude-code` (e.g. an MCP server script under `~/.claude-code-<name>/`, a child of a session), so such servers are no longer listed as sessions by `who` and the older-session lines. Same on Linux, macOS and Windows.
- Tests: `tests/test-kit-9101.py`, wired into `tests/test-kit.sh`.

## 9.10.0
Backward compatible (minor): one new command, one optional config key; nothing existing changes. Projects without plugins see no difference.
- **Plugins.** Every `tools/session-master/plugins/*.py` (config `"plugins": {"dirs", "files"}`) with a `register(api)` function is loaded in name order; files starting with `_` are skipped. `"enabled"` / `"disabled"` lists in `.claude/session-master.json`, env `MASTER_NO_PLUGINS=1` loads none. A plugin that fails to load (exception, no `register`, unknown event, invalid name, duplicate name) is reported in one stderr line `plugin NAME: failed: <error>` and skipped; a `requires` that does not match the plugin API version is `skipped` with a message. The kit never downloads plugins.
- **Plugin API** (`api.version` = 9.10.0): `command(name, func, help, args, min_args)` (listed in `--help`; built-in names and names taken by an earlier plugin are refused with a warning), `on_claim`, `on_status` (`status`, `status-all`), `on(event, func)` for `agent_add`, `agent_done`, `proc_add`, `proc_end`, `q_add`, `q_answer`, `t_add`, `t_done`, `handover_check` (read-only payloads with `event` and `time`), `brief_pitfalls` (lines added to `brief JOB`), `hook_check` (PreToolUse allow/deny; any deny blocks with the plugin's reason, deny wins, allow prints `permissionDecision: "allow"`), `config(section)`, `state_path(name)` (`<state dir>/plugins/<plugin>/`), `log(...)`. Exceptions in callbacks are reported in one line and never change a command's result.
- **`master.py plugins [--check]`**: loaded / failed / skipped / disabled plugins with version and registrations; `--check` loads and registers without running any plugin command or callback, exit 1 on any problem.
- **Examples** in `examples/plugins/`: `deploy_gate` (denies writes into configured folders until `deploy-gate open`), `keep_awake` (keep-awake process with claim/status line, no-op where unsupported), `activity_log` (records lifecycle events, `activity [N]`).
- INSTRUCTIONS "Plugins": folder layout, installing, migrating a forked `master.py`, upgrading with plugins, API reference, events table, troubleshooting. README "Plugins" section.
- Tests: `tests/test-kit-plugins.py` (unit), `tests/test-kit-plugins-e2e.py` (adoption steps end to end in a temp project), doc checks in `tests/test-kit.sh`.

## 9.9.0
Backward compatible (minor): new warnings, one new flag, one optional config key; nothing existing changes.
- **Long waits.** `proc-wait` docs and INSTRUCTIONS: start it with Bash `run_in_background` and `timeout` 7200000 (the harness stops background commands at its default 30-minute limit). `proc-wait` prints `re-arm: start proc-wait again` when it is stopped by SIGTERM (exit 143) and a re-arm note on `nothing to watch`.
- **One owner per shared artifact.** INSTRUCTIONS and `templates/brief-template.md`: follow-ups for an artifact an agent is already editing go to that agent (SendMessage), not to a second agent; two agents on one source file re-read the exact lines before every edit and edit only their own lines.
- **STOP POINT.** Optional brief field: an assumption to measure first; if the measurement contradicts it, the agent stops before the costly part and reports the measurement and options (a)/(b)/(c) with costs and a default.
- **Question options.** `q-add` warns when option (b) or later is labelled but (a) is not (every option is labelled, the default too). `q-add --supersedes N` moves Q N to Answered as `superseded by Q<new>`.
- **Context cap switch.** Config key `context_cap_hook` (`"off"`, `false`, `"no"`, `"disabled"`; default `"on"`) silences the `claim` warning and disables `context-cap-hook.py`; `"context_cap": false` keeps working.
- **Drop folders.** INSTRUCTIONS: add folders that hold user-supplied files (e.g. screenshots) to `additionalDirectories` or an allow rule such as `Read(//<home>/Desktop/Screenshot*)` to avoid a permission prompt per read.
- **Ledger for questions and tasks.** Append-only JSONL (`docs/ledger.jsonl` next to the questions file; config `tooling.ledger_file`, env `MASTER_LEDGER_FILE`): one object per line `{"ts","session","kind":"q"|"t","id","event",...}` with events `add`, `asked`, `note`, `status`, `answer`, `superseded`, `done`, `reopen`. Written under the existing guard lock with one flush + fsync per line, never rewritten; a partial or corrupt line is skipped with a warning. The ledger is the source of truth; `open-questions.md` and `open-tasks.md` are views regenerated after every `q-*`/`t-*` write in the previous layout (byte-identical entries). A view edited by hand is detected through a hash stored in the state dir: the next command warns, and the next write regenerates it and keeps the edited copy as `<file>.hand-edit.bak`. New commands `q-history N`, `t-history N`, `q-reopen N`, `t-reopen N`, `ledger-stats` (open counts, median time to close, most re-asked, closed today) and `ledger-import` (seeds the ledger from existing markdown, events marked `"imported": true`, backups `<file>.pre-ledger.bak`, no-op when the ledger has events). Backward compatible: a project with markdown files and no ledger keeps working on the markdown (legacy mode) and `claim`, `q-list`, `t-list` print the import hint; a new project starts with the ledger. `docs/ledger.jsonl` is in the default `protected_files`.
- Tests: `tests/test-kit-990.py`, `tests/test-kit-ledger.py` (the lessons test now creates its tasks with `t-add`/`t-done`).

## 9.8.0
Backward compatible (minor): new tool and optional config keys; nothing existing changes.
- **`feedback-ledger.py`.** Generic ledger for feedback items (one JSON file each): statuses OPEN/FAIL/PASS/QUESTION/WAIVED/LEGACY/EMPTY, commands `scan`, `verify`, `assign`, `waive`, `ack`, `waive-before`, `baseline`, `open`, `report`, `installed`, `stop-hook`. Config key `feedback_ledger` (`dir`, `glob`, `target_field`, `saved_field`, `target_file_field`, `actionable_fields`, `question_fields`, `verify` command template, `verify_timeout`). The Stop hook blocks once per new unassigned item (not while `stop_hook_active`), else prints a one-line systemMessage; fails open. Hook entry added to `settings.hooks.example.json` and the Windows variant.
- **Context cap off on purpose.** `"context_cap": false` (or `"enabled": false`) silences the `CONTEXT CAP hook NOT installed` line of `claim`; `context-cap-hook.py` accepts the boolean.
- **Short usage errors.** `master.py` subcommands with missing or wrong arguments print one usage line and what is missing, exit 2, instead of the whole module help.
- **Haiku tier.** Model tiering text (README, INSTRUCTIONS, `templates/brief-template.md`): top model = master, design, judgement, user corrections; sonnet = reviewers, checks, translations, scripted fixes; haiku = read-only mechanical sweeps with a clear pass/fail, never judgement, design, code edits or user questions. The token ledger accepts any model name, including `haiku`.
- Tests: `tests/test-kit-feedback.py`.

## 9.7.2
Patch (CI only): new `release` job in `.github/workflows/tests.yml`. On a push to `main`, after the `unix` and `windows` jobs pass, it
reads `VERSION`; if tag `v<VERSION>` does not exist it creates the tag and a GitHub release titled "Session-master kit <VERSION>"
with `session-master-kit-<VERSION>.zip` (`git archive` of the commit) attached and this file's section for that version as the
release notes. An existing tag means nothing is released, so only a `VERSION` increase publishes a new release.

## 9.7.1
Patch (CI only): in `.github/workflows/tests.yml` the `macos-latest` matrix entry is marked `optional: true`. Its test step runs with
`continue-on-error`, so a failure there no longer marks the job or the workflow run as failed; a follow-up step emits a
`::warning` annotation instead. Ubuntu and Windows jobs are unchanged and still fail the run.

## 9.7.0
Backward compatible (minor): new commands, tools, templates and optional config keys (`handover`, `start_load`, `todo_file`); nothing existing changes.
- **Handover size check.** `claim` and `handover-age` print `HANDOVER TOO BIG` when the handover file has more than 60 lines or 5000 chars (config `"handover": {"max_lines", "max_chars"}`); `handover-age` also prints `handover size ok` otherwise. The handover is loaded into every session and every sub-agent.
- **`master.py start-load`.** Characters and ~tokens (chars/4) of every file auto-loaded at start: the `CLAUDE.md` / `AGENTS.md` chain (`@file` lines followed recursively), the handover, the hard-rules file, `.claude/skills/*/SKILL.md`, the memory index (`~/.claude/projects/<project>/memory/MEMORY.md` or config) and `start_load.files`, biggest first, with a total. `claim` prints the total line.
- **Templates.** `templates/handover-template.md` (replace, never append; <= 60 lines), `templates/master-handoff.md` (a ~1.5k-char "Claim checklist" on top, the reference below: the start skill reads only the checklist, e.g. `doc-search.py section FILE "Claim checklist"`), `templates/skill-template.md` (start steps + pointers, < 3.5k chars).
- **`todo-open.py`.** Prints the user's TODO file (`--file`, config `todo_file`, default `TODO.md`) without AUDIT blocks; items whose last AUDIT says `done`/`closed` become one `done:` line; `--all` prints it unchanged. The file is never edited.
- **`quotes-check.py --before DIR`.** For moving rules safely: keep copies of the files you slim, move long text VERBATIM into a reference doc, then check that every `"quoted text"` (>= 6 chars) and every date of the old copies still exists in the docs (`missing=0`, exit 1 otherwise).
- **`close-status --all "REASON" [--min-hours H] [--dry]`.** Closes every `close-status --list` row not updated for H hours (default 24) in one call; `--dry` lists them only. `claim` names the command when more than three files are offered.
- **Compile hint sees unregistered agents.** `agent-done` / `claim` print no "compile now" while an `UNREGISTERED` status file was updated in the last hour (an agent started without `agent-add` is invisible to `code-agents`); the line names those files.
- **VERSION check.** `tests/test-kit.sh` (run by CI) fails when `VERSION` and `tools/session-master/VERSION` differ or `master.py version` prints another number.
- Tests: `tests/test-kit-slim.py` (23 checks), 6 new checks in `tests/test-kit-lessons.py`, both called by `tests/test-kit.sh`.

## 9.6.0
Backward compatible (minor): new commands and optional config keys (`tooling.agent_cache_dir`, `keep_days`, `close_scan_days`, `close_show`, `code_exts`, `build_check`, `build_cmd`, `keep_patterns`); old state files, question files and hooks keep working.
- **`keep-list [--names]`.** Names every job that an OPEN question mentions (dated job names, also inside paths, and known undated job names) or whose recent status file says "NOT installed", "ready to install" or "waiting"; `keep_match(name)` gives cleanup scripts the reasons to keep a folder. Cleanup tools must refuse to delete those.
- **Option questions carry a default.** `q-add --default "keep as is"` (or `--default b` to name an option) stores `- Default (OK =): ...`; `q-list` and `q-asked` print `OK = ...` (or `OK = ?` for options without a default), `q-add` warns when a question has options but no default, and `q-note N[,N]` prints a one-line text for demo/turn-log notes.
- **Build check names who is still editing.** `build-stale.py` adds `WAIT for agent X` when a RUNNING registered agent's status file or brief names one of the newer source files (`NOTE` for other running code agents; `--no-agents` turns it off); `master.py code-agents [FILE...]` lists them. With `tooling.build_check` set, `agent-done` and `claim` print "compile now" once no code agent is running and the build is stale (`MASTER_NO_BUILD_CHECK=1` off).
- **Context cap install check.** The opt-in hook does nothing until merged into `.claude/settings.json`. `claim` now prints `CONTEXT CAP hook NOT installed` until a settings file names `context-cap-hook.py`. `context-cap-hook.py --check TRANSCRIPT` is a dry run (exit 0 = would fire). Verified on real transcripts: hooks inside a sub-agent get `agent_id`, and the agent's transcript is `<session>/subagents/agent-<id>.jsonl`; the hook fires for both possible `transcript_path` values and never for the main session.
- **`close-status JOB "reason"`.** Appends a dated line and `STATUS: DONE` (keeps the file's line endings; a file that already ends with a STATUS line is left alone). `claim` prints a summary and `status-all` one line per file (newest 10; `close-status --list` for all) for status files without a STATUS line whose task in the tasks file is done or that have been quiet for over 24 h; files ending in an older `Status: DONE` form are not offered.
- **Main-session context check on every message.** New `main-context-hook.py` (UserPromptSubmit, in both `settings.hooks*.example.json`): over the soft limit (200k) it suggests a new session at the next break, over the hard limit (300k) it tells the session to end every output with `TIME FOR NEW SESSION!` and hand over. Sub-agents are skipped. Optional config `main_context` (`soft`, `hard`, `banner`, `enabled`), env `MAIN_CONTEXT_SOFT/HARD/OFF`; `--check TRANSCRIPT` dry run.
- Tests: `tests/test-kit-lessons.py` (44 checks, also runs against a project's own copy of `master.py`), called by `tests/test-kit.sh`; one 9.3.0 gap check now allows the close-status hint for a status file older than 24 h.

## 9.5.0
Backward compatible (minor): same index location for normal checkouts; new optional env `CLAUDE_RAG_DIR`, new flag `index --force-root`.
- **One shared index per project.** `code-search.py` and `doc-search.py` resolve their SQLite files through one rule: `$CLAUDE_RAG_DIR`, else `<state dir>/rag` with state dir = `$CLAUDE_MASTER_DIR` or `~/.cache/claude-master/<main checkout folder name>`. The index lives outside the repo; nothing is committed.
- **Worktrees share it.** A git worktree (`.git` is a file pointing to `<main>/.git/worktrees/<name>`) resolves to its main checkout, so agents started with worktree isolation search the main project's index and `index` refreshes that index from the main checkout instead of building a second one.
- **Root guard.** Each index remembers the folder it was built from; `index` for another folder into the same index exits 2 with a hint (`CLAUDE_RAG_DIR` for a separate index, `--force-root` to replace it).
- Tests: 7 new checks in `tests/test-kit.sh` (worktree mapping, root guard for both tools, `CLAUDE_RAG_DIR`).

## 9.4.0
Backward compatible (minor): old lock files keep working (the new fields are optional); new optional config key `tooling.briefs_dir`.
- **Sessions are identified exactly.** `claim` stores the Claude Code session id (`CLAUDE_CODE_SESSION_ID`) and the cross-session messaging socket (`CLAUDE_CODE_MESSAGING_SOCKET`) in the lock. For an older live session it prints both: the socket matches the `from="uds:..."` of its messages (a resumed session can appear in `ListAgents` under another name than it claimed with), and the session id is the exact archive target.
- **`brief` writes the brief file** to `tooling.briefs_dir`/JOB.md instead of only printing it, so the master edits sections 1-4 in place instead of retyping the whole brief; an existing brief is never overwritten. **`brief-check JOB`** exits 1 while `<placeholders>` are left.
- **`brief --continues JOB2[,JOB3]`** puts the status file of the job being continued first in "earlier status files" (the name match alone listed an unrelated job first).
- **Showcase rule in the brief template:** screenshots, demos, trailers and store material show only what a real user can do; no test data, test abilities or cheats for a better picture.
- **Stale registry entries:** the `claim` line for agents marked done without a `STATUS:` line now prints the `archive` command that closes them.
- **Shared search indexes:** `code-search.py` and `doc-search.py` open SQLite in WAL mode with a 30 s busy timeout, so the master and its agents can share one index while one of them re-indexes.
- **GitHub Actions** (`.github/workflows/tests.yml`): `tests/test-kit.sh` on Ubuntu (Python 3.12 and 3.8) and macOS, `tests/test-kit-windows.py --real` on Windows, on every push and pull request.
- Tests: 7 new checks in `tests/test-kit.sh`.

## 9.3.0
Backward compatible (minor): no new hook, no change to state files (new optional config keys `tooling.max_load`, `tooling.max_heavy_agents`).
- **Unregistered agents are shown.** `claim` and `status-all` also scan the agent status files (`tooling.status_dir`) changed in the last 24 h whose last line is not `STATUS: DONE|FAILED`; those that no registry entry names are listed as `UNREGISTERED` (with the `agent-add` command to register them).
- **Silently dead agents are shown.** A status file whose agent the registry marks done but that never got its `STATUS:` line is listed as `NO STATUS LINE`; either kind not updated for over an hour is `QUIET > 1 h`. A last line like `...; STATUS: DONE`, or `STATUS:` followed only by `TOKENS:` lines, counts as finished for this scan.
- **`brief JOB` registers the agent** (`agent-add` with the brief's status file; owner = `--from` or the master's name; `--no-register` to only print). The Agent-tool hook merges into the same entry. A job name that already ends in `-YYYYMMDD` no longer gets a second date in its status file name.
- **Flag-like text is refused.** `after-demo --list` used to queue "--list" as a command; `after-demo`, `post`, `q-add`, `t-add` and `brief` now exit with a usage error and write nothing when the text starts with `-` (hint: `after-demo-list`).
- **The after-demo watcher is detached.** It is started through a short-lived middle process (new session, parent = init; Windows: detached process group) with its own log (`after-demo.log`), and registered as detached, so it outlives the session that queued it and `claim` adopts it like other detached processes.
- **Load warnings.** `brief` and `agent-add` print a `WARNING` (never block) when the 1-minute load is above `tooling.max_load` (default 12) or at least `tooling.max_heavy_agents` (default 4) registered agents are RUNNING. Windows has no load average: the load check is skipped with a note.
- Tests: `tests/test-kit-gaps.py` (31 checks), called by `tests/test-kit.sh`; it can also test a project's own copy of `master.py` (`KIT_TEST_MASTER`, `KIT_TEST_STATE`, `KIT_TEST_COPY`).

## 9.2.0
Backward compatible (minor): nothing to migrate; no new hook, no change to state files.
- **`tools/session-master/code-search.py`** (SQLite FTS5, standard library only, no server): `index`, `q "words"`, `def NAME`, `outline CLASS [REGEX]`, `callers NAME`, `callees SYMBOL`, `uses TYPE`, `hier CLASS`, `stats`. Per symbol: file:line, signature, first doc sentence; a small graph of call names, `new T`, `T.member` uses and class hierarchy. Java has a brace parser (comments and strings blanked, so `fake(` in a comment is no call), Python an indent parser (def/class/docstrings), and a generic line scanner covers js/ts/tsx/jsx/kt/cs/go/rs/c/cpp/h/hpp/swift/php/rb/scala. Incremental by file mtime (also re-reads everything when the configuration changed).
- **Configuration instead of project rules.** `.claude/session-master.json` key `code_search` (or `index --config FILE`): `roots` (globs), `extensions`, `exclude_dirs` (default: VCS, IDE, build, vendor and cache folders), `exclude_regex`, `include_regex`, `skip_fts_owners` (e.g. a class with thousands of string constants stays out of `q`; `def` still finds it), `data_files` (scan non-code files such as XML or JSON and record a regex capture as a reference to a class, shown by `uses`), `db`. Index file: `<state dir>/rag/code.sqlite` (state dir as for `doc-search.py`; `$CODE_SEARCH_DB` overrides it).
- Brief template and INSTRUCTIONS: "`code-search` before grep over source or Reading a class > 1k lines".
- Measured on a codebase of 45.6k symbols in 4.9k files ( full build 6 s, incremental 0.2 s, 55 MB): 20 real lookups taken from agent transcripts, whole-file reads 227k tokens (capped at 25k per file), the agents' own grep 17.8k, `code-search` 6.9k (-61 % vs grep), needed symbol in the output 20/20. Same numbers from this generic version with the project's rules given as configuration. Weak spots: callers are matched by name only (common names are noisy); `q` is lexical, a paraphrase finds little.
- Tests: `tests/test-kit-features.py` (Java, Python, TypeScript fixtures, config, incremental, state dir).

## 9.1.1
Docs only (patch).
- README "Measured token savings": before/after table (sub-agent input, peak context, share of input from agents past 200k context, fixed start context, top-model share) and the doc-search lookup test. Refreshed with every release from the stats ledger, so the trend since the kit's token rules becomes visible.

## 9.1.0
Backward compatible (minor): nothing to migrate; old state and hooks keep working.
- **Token statistics.** `tools/session-master/session-stats.py` reads the Claude Code transcripts of the project (main session and every sub-agent) and keeps a ledger in the kit's state dir: requests, input / cache-read / cache-creation / output tokens, base context, peak context, tools with result size and "cost weight" (result tokens x later requests), biggest results, files read more than once. New `master.py stats` (no arguments = record + 3 summary lines; also `show`, `record [--all]`, `summary [--days N]`, `agent-tokens AGENT`). `claim` and `agent-done` run it automatically (best effort, never fail the command; `MASTER_NO_STATS=1` turns it off). `agent-done AGENT` without `--tokens` takes the agent's tokens from the stats ledger (input + cache creation + output).
- **Section search for docs.** `tools/session-master/doc-search.py` (SQLite FTS5, BM25, standard library, no server): `q "question"` returns the top 3 matching doc sections instead of whole files; `section FILE "Heading"`, `toc FILE`, `index`, `stats`. Index = `AGENTS.md`, `CLAUDE.md`, `README.md`, `docs/**/*.md` (configurable under `doc_search` in `.claude/session-master.json`), stored in the kit's state dir, refreshed automatically.
- **Context-cap hook (opt-in).** `context-cap-hook.py` + `settings.context-cap.example.json`: when a SUB-AGENT's last request has more context than the cap (default 150k tokens) it is told once to write its status file and finish; at 1.5 x the cap, once more and firmer. The main session is never touched. `STATUS: PARTIAL <what is left>` now counts as a final status line, like `DONE` and `FAILED`.
- **Smaller agent base context.** INSTRUCTIONS "9.1: fewer tokens" (keep CLAUDE.md/AGENTS.md small, move master-only parts out); the brief template says "q before Read of docs > 20 KB" and "context < 150k, else status file and finish".
- **Versioning.** `VERSION` file, `master.py version`, this header.
- Tests moved into the kit: `tests/` (`test-kit.sh`, `test-kit-features.py`, `test-kit-windows.py`, `test-kit-linux.sh`).
- Measured on 547 transcripts (29 sessions, 518 sub-agents): agents that went past 200k context were 47 % of the agents but 84 % of all agent input; the fixed start context (~50k tokens: system prompt + CLAUDE.md + handover + memory index) was 22 % of all input; whole-doc reads and long command outputs were the biggest cost; 94 % of the input ran on the top model. Doc lookup test (20 real lookups): whole-doc reads 500k tokens, the agents' own greps 26k, `doc-search q` 21k, with the needed rule in the top 3 for 18-19 of 20.

## 9.0.0
- **OS-independent.** `master.py` and the hooks run on macOS, Linux and Windows with Python 3.8+ and the standard library only. All OS differences sit in one section of `master.py` ("PLATFORM HELPERS"): file locks (`fcntl.flock` or `msvcrt.locking`), the process table (`ps` on macOS, `/proc` on Linux, one cached PowerShell call on Windows), working folder lookup, session detection (`claude`, `claude.exe`, or node running claude-code), detached processes, the shell for queued commands and keep-awake.
- **`session-procs.py`** replaces the zsh script (same output and exit codes); `session-procs.sh` stays as a thin wrapper.
- **Keep-awake everywhere.** `caffeinate` (macOS), `systemd-inhibit` (Linux), `SetThreadExecutionState` from a small Python child (Windows). No tool, no keep-awake.
- **New:** `master.py platform-check` (self-test of the OS helpers), `settings.hooks.windows.example.json`, `$CLAUDE_SESSION_PID` fallback when no `claude` ancestor is found, `$MASTER_SHELL` for queued commands.
- Text files are always UTF-8. The licence line no longer names a person.

## 8.0.0
- **Tasks file.** `t-add`, `t-list`, `t-status` and `t-done` keep the user's open work in `docs/open-tasks.md`, numbered `T1`, `T2`… with a status line and the result when done.
- **Master-only questions and tasks.** The open-questions and tasks files are protected by default, and the question and task commands refuse to write from a non-master session. Sub-agents run inside the master's process, so for them the rule is in the brief.

## 7.0.0
- **`STATUS: DONE`.** Agents end their status file with `STATUS: DONE` (or `STATUS: FAILED <why>`); `procs`, `proc-wait` and `status-all` then mark them done.
- **Auto-register hook.** A PostToolUse hook on the Agent tool registers every agent whose brief names a status file. `agent-add` is idempotent.
- **New commands.** `status-all` (one line per running agent), `archive` (hide old or orphaned agents), `handover-age` (`HANDOVER STALE` warning in `claim` and `procs`); `procs` shows the files each agent changed recently.
- **Numbered questions.** `q-add` needs `--title`; a Stop hook reminds about questions asked without a `Q<n>` number.
- **Brief template.** Milestone log lines, the `STATUS:` line and an Edit-tool pitfall.

## 6.0.0
- **Keep-awake.** `master.py caffeine [MINUTES|stop|status]` keeps the Mac awake while work is going on. Every master action renews it to one hour, so the Mac may sleep again an hour after the last action. `MASTER_NO_CAFFEINE=1` turns the auto-renew off.

## 5.0.0
- **After-demo queue.** `after-demo "cmd"` queues commands that one detached watcher runs once the open demo or app has closed.
- **Open-questions file.** `q-add`, `q-list`, `q-asked` and `q-answer` keep unanswered questions for the user in `docs/open-questions.md`, with the next one to ask.
- **Brief generator.** `brief JOB` fills in the brief template with the hard-rules line, status file, own cache, earlier status files and known pitfalls.
- **Build staleness check.** `build-stale.py` reports whether sources are newer than the last build.

## 4.0.0
- **Debounced batching.** Related user messages wait 20 seconds, and each new related message resets that group's timer, so they reach an agent as one message. Unrelated messages form their own groups; stop and cancel messages go out at once.

## 3.0.0
- **Token savings.** Model tiering, one owner agent per job while its history stays under about 150k tokens, numbers before pictures, short HOW TO sections, and a fixed six-line report.
- **Token ledger.** `agent-done --tokens` records each finished agent; `tokens` shows totals by kind and model and the biggest agents.

## 2.0.0
- **Correctness of delegated work.** A hard-rules file every agent must read, enforced by `agent-brief-hook.py`; a brief template with the user's words verbatim, acceptance checks and a judgement-calls section; master re-checks; and a reviewer agent for risky jobs.
- **Optional install gate.** `write-gate-hook.py` allows writes into important output folders only through the project's install script.

## 1.0.0
- **Master session.** The newest session claims a master lock; older sessions finish their own work, report and go idle. If no master is alive, the youngest live session is elected.
- **Durable inbox** for reports and questions from older sessions.
- **Process and agent registry** with orphan and quiet detection.
- **Hook** that keeps protected files and master-only commands to the master.
- **`session-procs.sh`** to list what a session still has running before it is closed.

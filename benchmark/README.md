# Token benchmark: with and without the Session Master Kit

Keywords: compare.py, live_ab.py, offline.py, measurement, savings, A/B

Two scripts, Python 3.12+, standard library only. Every number in the reports is labelled `measured` (taken from recorded `usage` or Claude's own result) or `estimated` (needs an assumption).
Text sizes use one estimator everywhere: `tokens = ceil(chars / 4)` (the same as the kit's `providers.record_guard_event`).
Caches and results go to a per-user bench folder outside the kit checkout: `$SESSION_MASTER_BENCH_DIR`, else `$XDG_CACHE_HOME/session-master-kit/bench`, else `~/.cache/session-master-kit/bench` (below called `<bench dir>`). Output of older runs in `bench/.cache/` and `bench/results/` stays ignored by git.

| Script | Cost | What it answers |
|---|---|---|
| `offline.py` | free, no network, deterministic | What do the recorded sessions of a project show: token use, start-load, and what the kit's hooks would have saved when replayed over the recorded tool calls. |
| `live_ab.py` | real API calls (use `--max-usd`) | Same scripted tasks on a synthetic project, without kit (A) and with kit (B): tokens, cost, turns, time, success. |
| `test_bench_offline.py` | free, < 1 s | Unit test of `offline.py` on a tiny synthetic transcript. |

## offline.py

```
python3 -I benchmark/offline.py --project /path/to/project            # reads ~/.claude/projects/<encoded path>/*.jsonl and */subagents/*.jsonl
python3 -I benchmark/offline.py --project . --compliance 0.3 --reduction 0.5
```

Writes `<bench dir>/results/offline-<project>-<date>.md` and `.json` (and prints the markdown). Flags: `--transcripts DIR`, `--out DIR`, `--cache-dir DIR`, `--threshold` (reread-guard, default 3), `--large-lines` (400), `--large-bytes` (16384), `--compliance`, `--reduction`, `--max-files N` (newest N), `--jobs N`, `--no-cache`.
Parsed fact sheets (sizes, tool names, file paths, no transcript text) are cached in `<bench dir>/cache/` by file size and mtime; a repeat run takes about a second. Delete the folder to reset.

What the sections mean:

- **Tokens used (measured)**: sum of the transcripts' `usage` per assistant message (a message id repeated across content blocks counts once, the highest value of each field wins). Includes subagent transcripts. Cache read dominates; input, cache creation and cache read are separate columns because they are priced differently.
- **Session start**: `start-load files` is an estimate of the files auto-loaded at session start (CLAUDE.md / AGENTS.md chains with `@imports`, handover, hard rules, skills, memory index; same file set as `master.py start-load`, computed without running master.py so the project state is not touched; the total is ceil(chars/4) where master.py floors). `first request` is measured: input + cache tokens of the first request of every transcript, which also contains the system prompt and tool definitions, so it is far larger than the file estimate.
- **Hook counterfactual**: every recorded Read / Bash call is replayed through the logic of the kit's hooks. `reread-guard`: the same file (and range) read `threshold` times without an Edit/Write on it in between (the hook uses mtime; the replay assumes edits come through the Edit/Write tools). `large-file tip`: first full read of a non-doc file longer than the limit. `large-output`: Bash/Read result at or above the limit (chars stand in for bytes). Each call is counted in one category only (reread, then large file, then large output). `Exposure` = tokens of those results (measured sizes). `Upper bound` = exposure x reduction. `Estimated saved` = exposure x compliance x reduction; both factors are assumptions you can change with flags (defaults 0.5 and 0.7).
- **code-search / doc-search**: calls of `code-search.py` / `doc-search.py` through Bash. Result tokens are measured; the whole-file alternative is the **current** size on disk of the first project file named in the command, so it is an estimate and only exists for calls whose file still exists. Saved = max(0, whole-file - result) per call.
- **Nudges emitted**: how many hook messages (`REREAD GUARD`, `LARGE OUTPUT`, ...) really appear in the recorded sessions (only present if the kit hooks were active then).

Caveats: the counterfactual assumes the model reacts to a nudge the way `compliance`/`reduction` say; a recorded session never shows the other branch. A token removed from context early also removes its later cache reads, which the table does not count, so savings may be understated for that reason. They are overstated if the model would have needed the content anyway. Claude Code itself returns short stubs for unchanged re-reads, so reread exposure can be small. Transcripts exist only for projects where claude was started with that working directory (kit work run from another project's directory leaves none).

## live_ab.py

```
python3 -I benchmark/live_ab.py --dry-run                                   # builds the fixtures, prints plan and estimate, calls nothing
python3 -I benchmark/live_ab.py --model haiku --tasks 2 --repeats 1 --max-usd 0.50
python3 -I benchmark/live_ab.py --model sonnet --tasks 4 --repeats 5 --max-usd 8
```

Flags: `--model`, `--tasks N` (1-4, first N of the list), `--repeats R`, `--max-usd`, `--est-usd-per-run`, `--timeout`, `--no-kit-docs`, `--no-token-hooks`, `--out`, `--keep`, `--dry-run`.

How it works:

1. A synthetic shop library (a 900-line catalog module, pricing, cart, store, tests, docs, CLAUDE.md) is built in a temp dir. Four scripted tasks: `find-function` (read-only search), `change-tax` (edit + run tests), `add-shipping` (new function + tests), `read-docs` (docs question). Each task has a programmatic success check (answer text, file content, tests, a python snippet).
2. Arm A = the fixture. Arm B = the fixture + `master.py install` + `.claude/settings.json` hooks merged from `templates/hooks.claude.example.json` (hooks whose script is missing are dropped and reported) + the token hooks the example file leaves out (`master.py post-hook` for Bash|Read, `reread-guard-hook.py`; turn off with `--no-token-hooks`) + `docs/handover.md` and `docs/hard-rules.md` from the templates imported by CLAUDE.md (turn off with `--no-kit-docs`). The prompt of a task is identical in both arms and never mentions the kit.
3. Every run is `claude -p PROMPT --output-format json --model M --permission-mode acceptEdits --allowedTools Bash,Read,Edit,Write,Grep,Glob --no-session-persistence --setting-sources project,local --max-budget-usd REMAINING` in a fresh copy of the fixture, with `SESSION_MASTER*`, `MASTER_*`, `REREAD_GUARD*`, `CONTEXT_CAP*`, `CLAUDE_PROJECT_DIR`, `CLAUDECODE`, ... removed from the environment, plus every prefix listed in `BENCH_EXTRA_ENV_PREFIXES` (comma-separated, for the host project's own variables, e.g. `BENCH_EXTRA_ENV_PREFIXES=MYAPP_,BUILD_`). `--setting-sources project,local` keeps the user's own hooks, CLAUDE.md and permissions out of both arms. Arm order alternates per repeat.
4. Budget: the estimate (table value per model, `--est-usd-per-run` overrides; marked as estimate) is printed first. Before every run the script projects the next run as the highest observed cost so far (the table value for the first run); if `spent + projected > --max-usd` it stops and the report says `STOPPED EARLY`. Each call also gets `--max-budget-usd` = remaining budget.

Report (`<bench dir>/results/live-<model>-<timestamp>.md` + `.json`, or `--out DIR`): per arm and per task, mean (min-max) of input / cache creation / cache read / output tokens, cost (claude's `total_cost_usd`), turns, wall seconds, success count (a run that times out or returns no readable result counts as failed; the token, cost and time cells leave it out); then the mean total tokens and cost difference of B against A. The JSON has every run (no response text, only its length).

Caveats: tiny synthetic project (the kit mostly adds start-load there and rarely triggers a nudge); small N, so a single extra turn changes a run by tens of percent; model variance is large (repeat 3-5 times and compare means, not single runs); cost per token differs between input, cache creation, cache read and output, so compare the cost column, not only total tokens; `--setting-sources project,local` removes user-level configuration, which a real session would also carry. A smoke run with 1 repeat only shows that both arms run and are measured.

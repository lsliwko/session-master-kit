#!/bin/bash
# Checks the session-master kit (10.0.0; the kit checkout, or a zip of it; the installable folder is session-master-kit/) in a temp folder: usage, commands against a temp registry, hook pipe-tests,
# platform helpers (locks, process table, keep-awake, after-demo, session-procs.py), Windows code paths (mock), no names.
# Usage: tests/test-kit.sh [KIT_FOLDER|ZIP]   (default: the folder above tests/)   (touches nothing outside its temp folder; Linux: also runs in Docker)
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${1:-$HERE/..}"
T=$(mktemp -d); P="$T/proj"; mkdir -p "$P/.claude" "$P/docs/agent-status"
if [ -d "$SRC" ]; then
	(cd "$SRC" && tar -c --exclude=.git --exclude=.DS_Store --exclude=__pycache__ .) | tar -x -C "$P" || exit 1
else
	python3 -c "import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$SRC" "$P" || exit 1
fi
export CLAUDE_SESSION_PID=$$ CLAUDE_PROJECT_DIR="$P" CLAUDE_MASTER_DIR="$T/state" MASTER_NO_CAFFEINE=1 MASTER_QUESTIONS_FILE="$T/q.md"
export SESSION_MASTER_KIT_LEDGER_OK=1	# $P is a temp copy of a kit checkout: its ledger may be written (10.8.1 kit-checkout guard)
M() { python3 -I "$P/session-master-kit/master.py" "$@"; }
fail=0
# 10.8.1: grep -q that names the missing pattern and file when it fails (a docs check FAIL then says what is missing)
has() { grep -q "$@" && return 0; echo "  not found: grep -q $*"; return 1; }
ok() {
	if [ "$1" = 0 ]; then
		echo "PASS $2"
	else
		echo "FAIL $2"
		# Surface only the fixed test label when Actions logs require sign-in.
		if [ "${GITHUB_ACTIONS:-}" = true ]; then echo "::warning title=Kit test failed::$2"; fi
		fail=1
	fi
}
cmp -s "$P/VERSION" "$P/session-master-kit/VERSION" && [ "$(M version 2>&1 | grep -o '[0-9]*\.[0-9]*\.[0-9]*' | head -1)" = "$(tr -d ' \r\n' <"$P/VERSION")" ]; ok $? "VERSION files equal and master.py version matches ($(tr -d ' \r\n' <"$P/VERSION"))"
M --help 2>&1 | grep -q "status-all"; ok $? "usage lists v7 commands"
M --help 2>&1 | grep -q "t-add"; ok $? "usage lists v8 t-add"
python3 -I -c "import json,sys; json.load(open(sys.argv[1]))" "$P/examples/hooks/claude.settings.hooks.example.json"; ok $? "settings example is valid JSON"
grep -q '"Stop"' "$P/examples/hooks/claude.settings.hooks.example.json" && grep -q 'agent-hook' "$P/examples/hooks/claude.settings.hooks.example.json"; ok $? "settings example has Stop + agent-hook"
M q-add "untitled?" >/dev/null 2>&1; [ $? != 0 ]; ok $? "q-add without --title refused"
M q-add --title "first" "is it ok?" | grep -q "added Q1: first"; ok $? "q-add --title"
printf 'Hard rules read: docs/hard-rules.md\n- 2026-12-03 10:00 step one\n' > "$P/docs/agent-status/job-a.md"
echo '{"tool_name":"Agent","tool_input":{"description":"job a","prompt":"Read docs/hard-rules.md first. Status file: docs/agent-status/job-a.md"},"tool_response":{"status":"async_launched","agentId":"abc123"}}' | M agent-hook; ok $? "agent-hook exit 0"
M procs | grep -q "agent job-a RUNNING"; ok $? "agent-hook registered job-a"
M agent-add --from me job-a "manual" --status docs/agent-status/job-a.md >/dev/null
[ "$(grep -c '"agent": "job-a"' "$T/state/procs.json")" = 1 ]; ok $? "agent-add after hook: one entry"
M status-all | grep -q "job-a RUNNING.*step one"; ok $? "status-all"
printf 'STATUS: DONE\n' >> "$P/docs/agent-status/job-a.md"
M procs | grep -q "job-a DONE (status file)"; ok $? "STATUS: DONE -> done"
M agent-add --from me old-job "old" --status docs/agent-status/old.md >/dev/null
M archive old-job | grep -q "archived 1"; ok $? "archive"
M procs --all | grep -q "old-job.*archived"; ok $? "procs --all shows archived"
M handover-age >/dev/null 2>&1; ok $? "handover-age runs (no handover file, no git)"
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"Done.\nShould I deploy it?"}]}}' > "$T/tr.jsonl"
echo '{"transcript_path":"'"$T"'/tr.jsonl"}' | M stop-hook | grep -q "q-add before asking"; ok $? "stop-hook reminder"
echo 'garbage' | M stop-hook; ok $? "stop-hook fails open"
M brief jobx 2>/dev/null | grep -q "skeleton written to session-master-kit/briefs/jobx.md"; ok $? "brief writes the brief file (9.4.0)"
grep -q "STATUS: DONE" "$P/session-master-kit/briefs/jobx.md"; ok $? "brief has STATUS: DONE rule"
grep -q "Edit tool" "$P/session-master-kit/briefs/jobx.md"; ok $? "brief has Edit-tool pitfall"
grep -q "SHOWCASE RULE" "$P/session-master-kit/briefs/jobx.md"; ok $? "brief has showcase rule (9.4.0)"
M brief jobx 2>&1 | grep -q "NOT overwritten"; ok $? "brief never overwrites an existing brief (9.4.0)"
M brief-check jobx >/dev/null 2>&1; [ $? = 1 ]; ok $? "brief-check fails while placeholders are left (9.4.0)"
grep -q "MODEL: sonnet" "$P/session-master-kit/briefs/jobx.md"; ok $? "brief uses the default mid model"
M brief jobf --no-register --model fable 2>&1 | grep -q "needs --fable-reason"; ok $? "brief --model fable without a reason refused (10.3.0)"
[ ! -f "$P/session-master-kit/briefs/jobf.md" ]; ok $? "refused fable brief wrote nothing (10.3.0)"
M brief jobg --no-register --model fable --fable-reason "proof of save compatibility across 4 versions" >/dev/null 2>&1
grep -q "MODEL: fable (reason: proof of save compatibility" "$P/session-master-kit/briefs/jobg.md"; ok $? "brief --model fable with a reason writes it into MODEL (10.3.0)"
M report --weekly >/dev/null 2>&1; ok $? "report --weekly runs (10.3.0)"
M report --daily --monthly >/dev/null 2>&1; [ $? = 2 ]; ok $? "report with two period flags refused (10.3.0)"
printf '%s\n' "# x" "STATUS: DONE" > "$P/docs/agent-status/older-job.md"
M brief jobz --continues older-job --no-register 2>/dev/null; grep -q "read the newest 2-3): docs/agent-status/older-job.md" "$P/session-master-kit/briefs/jobz.md"; ok $? "brief --continues puts that status file first (9.4.0)"
export MASTER_TASKS_FILE="$T/t.md"
M t-add "untitled" >/dev/null 2>&1; [ $? != 0 ]; ok $? "t-add without --title refused"
M t-add --title "ship it" --source TODO "release the build" | grep -q "added T1: ship it"; ok $? "t-add"
M t-add --title "second" "more work" >/dev/null
M t-status 1 "doing: packaging" >/dev/null; M t-list | grep -q "T1 \[doing: packaging"; ok $? "t-status + t-list"
M t-done 2 "finished" | grep -q "T2 done"; ok $? "t-done"
M t-list --all | grep -q "T2 DONE second -> finished"; ok $? "t-list --all shows done"
grep -q "^## Done" "$T/t.md" && grep -q "^### T1 | ship it" "$T/t.md"; ok $? "tasks file format"
# a live master that is not this session -> q-/t- writes and protected-file edits blocked
sleep 60 & SPID=$!
mkdir -p "$T/state"; echo '{"name": "other-master", "pid": '$SPID', "since": "2026-12-07 10:00:00"}' > "$T/state/master.json"
M t-add --title "x" "y" 2>&1 | grep -q "BLOCKED (master lock)"; ok $? "t-add blocked for non-master"
M q-add --title "x" "y?" 2>&1 | grep -q "BLOCKED (master lock)"; ok $? "q-add blocked for non-master"
echo '{"tool_name":"Edit","tool_input":{"file_path":"'"$P"'/docs/open-tasks.md"}}' | M hook 2>/dev/null; [ $? = 2 ]; ok $? "hook blocks Edit of tasks file"
echo '{"tool_name":"Write","tool_input":{"file_path":"'"$P"'/docs/open-questions.md"}}' | M hook 2>/dev/null; [ $? = 2 ]; ok $? "hook blocks Write of questions file"
echo '{"tool_name":"Edit","tool_input":{"file_path":"C:\\proj\\docs\\open-tasks.md"}}' | M hook 2>/dev/null; [ $? = 2 ]; ok $? "hook blocks Edit with a Windows backslash path"
grep -c "^### T" "$T/t.md" | grep -q '^2$'; ok $? "blocked t-add wrote nothing"
kill $SPID 2>/dev/null
M t-add --title "after" "master gone" | grep -q "added T3"; ok $? "dead master -> fails open"
# ---- v9: platform helpers ----
M platform-check >"$T/pc.txt" 2>&1; ok $? "platform-check (locks, process table, own process, cwd)"
grep -q "^FAIL" "$T/pc.txt" && cat "$T/pc.txt"
M --help 2>&1 | grep -q "platform-check"; ok $? "usage lists platform-check"
python3 -I -c "import json,sys; json.load(open(sys.argv[1]))" "$P/examples/hooks/claude.settings.hooks.windows.example.json"; ok $? "windows settings example is valid JSON"
grep -q '"python -I' "$P/examples/hooks/claude.settings.hooks.windows.example.json"; ok $? "windows settings example uses python"
[ -x "$P/session-master-kit/session-procs.sh" ] || chmod +x "$P/session-master-kit/session-procs.sh"
python3 -I "$P/session-master-kit/session-procs.py" >/dev/null 2>&1; [ $? = 2 ]; ok $? "session-procs.py usage exit 2"
"$P/session-master-kit/session-procs.sh" >/dev/null 2>&1; [ $? = 2 ]; ok $? "session-procs.sh wrapper usage exit 2"
sleep 30 & CPID=$!
python3 -I "$P/session-master-kit/session-procs.py" $$ >"$T/sp.txt" 2>&1; SPRC=$?
grep -q "CHILD  $CPID " "$T/sp.txt" && [ $SPRC = 1 ]; ok $? "session-procs.py lists a child process of the session, exit 1"
kill $CPID 2>/dev/null; wait $CPID 2>/dev/null
python3 -I "$P/session-master-kit/session-procs.py" 2147483 >"$T/sp2.txt" 2>&1
grep -q "is gone" "$T/sp2.txt"; ok $? "session-procs.py: dead session pid reported"
M caffeine 1 >"$T/caf.txt" 2>&1; ok $? "caffeine 1 runs"
M caffeine status | grep -qE "caffeine: (on until|off)"; ok $? "caffeine status"
CAFPID=$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1])).get('pid',''))" "$T/state/caffeine.json" 2>/dev/null)
M caffeine stop >/dev/null 2>&1; ok $? "caffeine stop runs"
sleep 1
if [ -n "$CAFPID" ]; then ! kill -0 "$CAFPID" 2>/dev/null; ok $? "keep-awake process gone after stop"; fi
sleep 3 & WPID=$!
M after-demo --pid $WPID "echo ran > '$T/ran.txt'" | grep -q "queued #1"; ok $? "after-demo queued"
export AFTER_DEMO_POLL=0.5
for i in $(seq 1 40); do [ -f "$T/ran.txt" ] && break; sleep 0.5; done
[ -f "$T/ran.txt" ]; ok $? "after-demo watcher ran the command after the PID ended"
sleep 2
M after-demo-list | grep -q "queue empty"; ok $? "after-demo queue empty afterwards"
M procs --all >/dev/null 2>&1; ok $? "procs --all"
python3 "$HERE/test-kit-windows.py" "$P" --mock >"$T/win.txt" 2>&1; ok $? "Windows code paths (mock, test-kit-windows.py)"
grep -q "^FAIL" "$T/win.txt" && cat "$T/win.txt"
PAT="A""OF|ao""f-dev|Age"" of Fear|sli""wko|lesz""ek"
! grep -r -i -n -E "$PAT" "$P" | grep -v "github.com/lsliwko/session-master-kit" >"$T/names.txt"; ok $? "no project or author names in the kit (README GitHub URL excepted)"
cat "$T/names.txt"
# 9.4.0: one shared search index per project (worktrees resolve to the main checkout; another root never replaces it)
CS="$P/session-master-kit/code-search.py"; DS="$P/session-master-kit/doc-search.py"
mkdir -p "$T/main/.git/worktrees/wt1" "$T/wt1" "$T/main/src" "$T/main/docs" "$T/other/src"
echo "gitdir: $T/main/.git/worktrees/wt1" > "$T/wt1/.git"
printf 'class Shared { void hello() {} }\n' > "$T/main/src/Shared.java"; printf 'class Other {}\n' > "$T/other/src/Other.java"
printf '# Guide\n## Shared rule\nalways share\n' > "$T/main/docs/guide.md"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" index >/dev/null 2>&1)
(cd "$T/wt1" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" def Shared 2>&1) | grep -q "Shared"; ok $? "code-search: a worktree agent finds symbols in the main checkout's shared index (9.4.0)"
[ -f "$T/home/.cache/claude-master/main/rag/code.sqlite" ] && [ ! -e "$T/home/.cache/claude-master/wt1" ]; ok $? "code-search: worktree uses the main project's index folder, no second index (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_RAG_DIR="$T/home/.cache/claude-master/main/rag" HOME="$T/home" python3 -I "$CS" index --root "$T/other" >/dev/null 2>&1); [ $? = 2 ]; ok $? "code-search: indexing another root into the shared index is refused (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" def Shared 2>&1) | grep -q "Shared"; ok $? "code-search: shared index intact after the refused run (9.4.0)"
(cd "$T/wt1" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$DS" index >/dev/null 2>&1)
[ -f "$T/home/.cache/claude-master/main/rag/docs.sqlite" ]; ok $? "doc-search: worktree indexes into the main project's shared index (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$DS" index --root "$T/other" >/dev/null 2>&1); [ $? = 2 ]; ok $? "doc-search: indexing another root into the shared index is refused (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= CLAUDE_RAG_DIR="$T/rag2" HOME="$T/home" python3 -I "$CS" index --root "$T/other" >/dev/null 2>&1) && [ -f "$T/rag2/code.sqlite" ]; ok $? "CLAUDE_RAG_DIR gives a separate index (9.4.0)"
python3 "$HERE/test-kit-features.py" "$P" >"$T/feat.txt" 2>&1; ok $? "9.2.0 features (version, stats, doc-search, code-search, context-cap hook; test-kit-features.py)"
grep -v "^PASS" "$T/feat.txt"
python3 "$HERE/test-kit-gaps.py" "$P" >"$T/gaps.txt" 2>&1; ok $? "9.3.0 gaps (unregistered/quiet status files, brief registers, flag text refused, detached watcher, load warnings; test-kit-gaps.py)"
grep -v "^PASS" "$T/gaps.txt"
python3 "$HERE/test-kit-lessons.py" "$P" >"$T/lessons.txt" 2>&1; ok $? "9.6.0 lessons (keep-list, close-status, q-add --default/q-note, build-stale WAIT + compile hint, context-cap check; test-kit-lessons.py)"
grep -v "^PASS" "$T/lessons.txt"
python3 "$HERE/test-kit-slim.py" "$P" >"$T/slim.txt" 2>&1; ok $? "9.7.0 slim handover (size check, start-load, todo-open, quotes-check, templates; test-kit-slim.py)"
grep -v "^PASS" "$T/slim.txt"
python3 "$HERE/test-kit-feedback.py" "$P" >"$T/feedback.txt" 2>&1; ok $? "9.8.0 (feedback-ledger.py, short usage errors, context_cap off, haiku in the token ledger; test-kit-feedback.py)"
grep -v "^PASS" "$T/feedback.txt"
python3 "$HERE/test-kit-990.py" "$P" >"$T/k990.txt" 2>&1; ok $? "9.9.0 (q-add option labels + --supersedes, context_cap_hook off, proc-wait re-arm hint, template texts; test-kit-990.py)"
grep -v "^PASS" "$T/k990.txt"
python3 "$HERE/test-kit-ledger.py" "$P" >"$T/ledger.txt" 2>&1; ok $? "9.9.0 ledger (append-only JSONL for questions/tasks, views, history, stats, import, hand-edit warning, corrupt line, concurrency; test-kit-ledger.py)"
grep -v "^PASS" "$T/ledger.txt"
python3 "$HERE/test-kit-plugins.py" "$P" >"$T/plugins.txt" 2>&1; ok $? "9.10.0 plugins (discovery, load order, broken/incompatible/disabled plugins, commands, claim/status lines, events, brief pitfalls, hook decisions, config, state, plugins --check, examples; test-kit-plugins.py)"
grep -v "^PASS" "$T/plugins.txt"
python3 "$HERE/test-kit-plugins-e2e.py" "$P" >"$T/plugins-e2e.txt" 2>&1; ok $? "9.10.0 plugins end-to-end (install, example plugins, claim/status-all, hook deny/allow, custom event plugin, broken/disabled plugins, fork migration, kit upgrade; test-kit-plugins-e2e.py)"
grep -v "^PASS" "$T/plugins-e2e.txt"
python3 "$HERE/test-kit-9101.py" "$P" >"$T/k9101.txt" 2>&1; ok $? "9.10.1 fixes (verbatim ledger-import, imported closes not counted today, MCP node servers are not sessions; test-kit-9101.py)"
grep -v "^PASS" "$T/k9101.txt"
python3 "$HERE/test-kit-10.py" "$P" >"$T/k10.txt" 2>&1; ok $? "10.0.0 (install into <project>/session-master-kit/, project from the script location, kit-folder config + state_dir + messages, brief_write, migrate with forwarders; test-kit-10.py)"
grep -v "^PASS" "$T/k10.txt"
python3 "$HERE/test-kit-1010.py" "$P" >"$T/k1010.txt" 2>&1; ok $? "10.1.0 (plugin hooks prompt-hook/post-hook/session-hook/event-hook, new kit events, *_path payload fields + 4 KB cap, api.emit, api.sqlite, api.post/ask/task/spawn/after_demo/lock/notify; test-kit-1010.py)"
grep -v "^PASS" "$T/k1010.txt"
python3 "$HERE/test-kit-1020.py" "$P" >"$T/k1020.txt" 2>&1; ok $? "10.2.0 (tokens/time/model per task, task + question ledger fields, ts offset/kit/batch, views only when present, report, session-stats activities, master-only; test-kit-1020.py)"
grep -v "^PASS" "$T/k1020.txt"
python3 "$HERE/test-kit-1040.py" "$P" >"$T/k1040.txt" 2>&1; ok $? "10.4.0 multi-provider (Claude, Gemini/Antigravity, GPT/Codex detection, hooks, transcripts, model tiers; test-kit-1040.py)"
grep -v "^PASS" "$T/k1040.txt"
python3 "$HERE/test-kit-handover-skills.py" "$P" >"$T/handover-skills.txt" 2>&1; ok $? "provider takeover skills + Codex hook discovery/fallback; test-kit-handover-skills.py"
grep -v "^PASS" "$T/handover-skills.txt"
python3 -I "$HERE/test-kit-host-telemetry.py" "$P"; ok $? "host telemetry integration and session isolation"
python3 -I "$HERE/test-kit-restart.py" "$P"; ok $? "dashboard restart from disk and rejected invalid edits"
python3 -I "$HERE/test-kit-ownership.py" "$P"; ok $? "master ownership, process visibility and fencing"
python3 -I "$HERE/test-kit-lock-lease.py" "$P" 2>&1 | grep -v "Warning\|^  \|^$"; ok ${PIPESTATUS[0]} "T63 lease locks: contention, SIGKILL reclaim, live/unknown holders preserved"
python3 -I "$HERE/test-task-loop-check.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "T60 task loop push, task-loop start/stop, autostart"
python3 -I "$HERE/test-kit-provider-models.py" "$P"; ok $? "verified provider model discovery (offline Codex and Ollama)"
# Stream each dashboard case, retaining the Python exit status even if tee succeeds.
python3 -u "$HERE/test-kit-1050.py" "$P" -v 2>&1 | tee "$T/k1050.txt"
ok "${PIPESTATUS[0]}" "10.5.0 enhancements (reread guard, per-provider caps, mailbox, file locks, shell default, USD/efficiency report, dashboard, auto-size; test-kit-1050.py)"
if [ "${GITHUB_ACTIONS:-}" = true ]; then
	sed -nE 's/^(FAIL|ERROR): (test_[[:alnum:]_]+) .*/::warning file=tests\/test-kit-1050.py::\1 \2/p' "$T/k1050.txt"
fi
python3 -I "$P/tests/test-dashboard-metrics.py"; ok $? "10.7.0 dashboard session timing and index reuse"
python3 -I "$P/tests/test-kit-1090.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "T85 sub-agents named after task numbers (brief --task rename, hook hint; test-kit-1090.py)"
python3 -I "$P/tests/test-kit-1090-project.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "10.9.0 question projects (q-add --project, q-list/t-list --project, dashboard data-project; test-kit-1090-project.py)"
python3 -I "$P/tests/test-kit-ollama-host.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Ollama host from config/env, IPv4-first lookup, cached probe (test-kit-ollama-host.py)"
python3 -I "$P/tests/test-kit-config-scripts.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "JSON5 config, config file names/precedence, install keeps config, add-task/dashboard/update scripts (test-kit-config-scripts.py)"
python3 -I "$P/tests/test-kit-agent-output.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Dashboard sub-agent console (transcript tail summaries, bounds, status fallback, /api/agent-output; test-kit-agent-output.py)"
python3 -I "$P/tests/test-kit-1081.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "10.8.1 fixes (atomic writes with retry, corrupt state recovery, ps start times, token records, kit-checkout guard, quota probe, guards; test-kit-1081.py)"
python3 -I "$P/tests/test-kit-1080.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "T80 log-analysis improvements (compact help, t-show, inbox, brief --repo, watchdog, close --auto, drift, nudge TTL; test-kit-1080.py)"
python3 -I "$P/tests/test-task-loop-check.py"; ok $? "Task loop check for pending work, stalled tasks, quota and ownership"
python3 -I "$P/tests/test-kit-task-owner.py"; ok $? "T83 task owner: finished agent returns its in_progress task to idle"
python3 -I "$P/tests/test-kit-pause.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "PAUSED task state (t-pause/t-resume, bulk by project, views, loop skips paused, old ledgers, dashboard card; test-kit-pause.py)"
python3 -I "$P/tests/test-provider-routing.py"; ok $? "Provider model tiers, routing, context limits and settings"
python3 -I "$P/tests/test-kit-compact.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Per-model context limits and compaction safety (restart-cost formula, floor/ceiling/window, smoothing + threshold, history, opt-in, context-tune, hook at/below the limits per provider, state re-injection; test-kit-compact.py)"
has "^## Context limits and compaction" "$P/INSTRUCTIONS.md" && has "context-tune --history" "$P/INSTRUCTIONS.md" && has '"context_tuning"' "$P/INSTRUCTIONS.md" && has "context-tune" "$P/README.md" && has '`post_compact`' "$P/PLUGINS.md"; ok $? "INSTRUCTIONS/README/PLUGINS document context-tune, tuning settings, history and compaction"
has "^## 10.5.0" "$P/CHANGELOG.md" && has "dashboard.py" "$P/README.md" && has "^## 10.5.0: token optimization" "$P/INSTRUCTIONS.md"; ok $? "CHANGELOG/INSTRUCTIONS/README document 10.5.0"
has "^## 10.4.0" "$P/CHANGELOG.md" && has "providers.py" "$P/README.md" && has "^## 10.4.0: multi-provider" "$P/INSTRUCTIONS.md"; ok $? "CHANGELOG/INSTRUCTIONS/README document 10.4.0 (multi-provider)"
has "^## 10.2.0" "$P/CHANGELOG.md" && has "^## 10.2.0: tokens per task" "$P/INSTRUCTIONS.md" && has "t-tokens" "$P/README.md" && has '`t_tokens`' "$P/PLUGINS.md"; ok $? "CHANGELOG/INSTRUCTIONS/README/PLUGINS document 10.2.0 (tokens per task)"
has "^## 14. Master notes and sub-agent question requests" "$P/PLUGINS.md" && has "Append-only improvement ledger" "$P/INSTRUCTIONS.md" && has "master-improvement-ledger.jsonl" "$P/README.md"; ok $? "PLUGINS/INSTRUCTIONS/README document master notes and question requests (10.7.0)"
has "Every code change needs concise in-code documentation" "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require in-code behavior and rationale documentation"
grep -Fqx '15. The master must delegate all code writing to sub-agents, including fixes and tests. The master coordinates the work, handles communication, and reviews the results or assigns another sub-agent to review them.' "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require the master to delegate all coding and arrange review"
grep -Fqx '16. The master must keep context use low. Delegate broad investigations, large file and log reads, lengthy checks and detailed reviews early. Ask for concise findings with references. Keep details in agent status files and retrieve only what the master needs to decide or verify.' "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require early delegation to conserve master context"
has "^## 13. Data in events" "$P/PLUGINS.md" && has "plugins never start agents" "$P/PLUGINS.md" && has "prompt-hook" "$P/INSTRUCTIONS.md" && has "^## 10.1.0" "$P/CHANGELOG.md"; ok $? "PLUGINS/INSTRUCTIONS/CHANGELOG document 10.1.0 (data in events, no agents from plugins, plugin hooks)"
has "master.py install" "$P/README.md" && has "master.py migrate" "$P/README.md" && has "^## 10.0.0" "$P/INSTRUCTIONS.md" && has "master.py migrate" "$P/INSTRUCTIONS.md" && has "session-master-kit/master.py" "$P/PLUGINS.md"; ok $? "README/INSTRUCTIONS/PLUGINS: install + migrate documented, 10.0.0 section (10.0.0)"
has "session-master-kit/plugins/" "$P/README.md" && has "plugins --check" "$P/README.md" && has "INSTRUCTIONS.md#plugins" "$P/README.md"; ok $? "README: plugins folder path, plugins --check, link to the INSTRUCTIONS section (9.10.0)"
has "session-master-kit/plugins/" "$P/INSTRUCTIONS.md" && has "plugins --check" "$P/INSTRUCTIONS.md" && has "^### Migrating a forked master.py to plugins" "$P/INSTRUCTIONS.md"; ok $? "INSTRUCTIONS: plugins folder path, plugins --check, migration section (9.10.0)"
has "session-master-kit/plugins/" "$P/PLUGINS.md" && has "plugins --check" "$P/PLUGINS.md" && has "^## 7. Adopting plugins in an existing project" "$P/PLUGINS.md" && has "PLUGINS.md" "$P/README.md" && has "PLUGINS.md" "$P/INSTRUCTIONS.md"; ok $? "PLUGINS.md: plugins folder path, plugins --check, adoption heading, linked from README and INSTRUCTIONS (9.10.2)"
python3 "$HERE/test-kit-master-notes.py" "$P" >"$T/master-notes.txt" 2>&1; ok $? "10.7.0 question requests and cross-provider master improvement ledger (test-kit-master-notes.py)"
grep -v "^PASS" "$T/master-notes.txt"
rm -rf "$T"
[ $fail = 0 ] && echo "ALL PASS" || { echo "SOME FAILED"; exit 1; }

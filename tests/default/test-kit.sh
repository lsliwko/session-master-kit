#!/bin/bash
# Checks the session-master kit (10.0.0; the kit checkout, or a zip of it; the installable folder is session-master-kit/) in a temp folder: usage, commands against a temp registry, hook pipe-tests,
# platform helpers (locks, process table, session-procs.py), Windows code paths (mock), no names.
# Usage: tests/default/test-kit.sh [--summary] [--jobs N] [KIT_FOLDER|ZIP]   (default: the folder above tests/)   (touches nothing outside its temp folder; Linux: also runs in Docker)
#   --summary: print only FAIL lines (with every failed check and the last 20 lines of the output above), per-test-file totals and one final count line.
#   --jobs N: run the Python files in N isolated sandboxes (default: device budget). One worker runs after the shell checks.
# The shell checks and all they start run without variables that look like secrets (a failing check may print its environment): the
# script starts once more with the cleaned environment. A rule that cannot be loaded stops the run.
if [ "${1:-}" != --cleaned-env ]; then
	exec python3 -I -c 'import os, runpy, sys; os.execvpe(sys.argv[2], sys.argv[2:], runpy.run_path(sys.argv[1])["clean"](os.environ)[0])' "$(dirname "$0")/../../session-master-kit/smk/project/agent_env.py" bash "$0" --cleaned-env "$@"
fi
shift
HERE="$(cd "$(dirname "$0")/.." && pwd)"
ARGS=()
SUMMARY=0
JOBS=""
while [ $# -gt 0 ]; do
	case "$1" in
		--summary) SUMMARY=1 ;;
		--jobs) JOBS="${2:-}"; shift ;;
		--jobs=*) JOBS="${1#--jobs=}" ;;
		*) ARGS+=("$1") ;;
	esac
	shift
done
case "$JOBS" in ""|[1-9]|[1-9][0-9]) ;; *) echo "--jobs needs a number of 1 or more" >&2; exit 2 ;; esac
if [ "$SUMMARY" = 1 ] && [ -z "${TEST_KIT_INNER:-}" ]; then
	# The inner run ends with a marker line carrying its exit status; the verdict is ALL PASS only for exit 0, no FAIL line and the
	# final line of the inner run being "ALL PASS" (an aborted run prints its last step and output lines instead).
	{ TEST_KIT_INNER=1 bash "$0" ${JOBS:+--jobs "$JOBS"} ${ARGS[@]+"${ARGS[@]}"} 2>&1; echo "@@KIT-EXIT $?"; } | awk '
		/^@@KIT-EXIT / { rc = $2; next }
		{ raw[++nraw] = $0; last = $0 }
		/^WARNING: checkout files changed/ { print; next }
		/^PASS / { pass++; lastok = $0; if (match($0, /[a-z0-9-]+\.py/)) { f = substr($0, RSTART, RLENGTH); fp[f]++ } n = 0; show = 0; next }
		/^FAIL / { fail++; if (match($0, /[a-z0-9-]+\.py/)) { f = substr($0, RSTART, RLENGTH); ff[f]++ }
			for (i = 1; i <= n; i++) if (i > n - 20 || buf[i] ~ /^ *(FAIL|ERROR|[A-Za-z]+(Error|Exception))([ :(]|$)/) print buf[i]; print; n = 0; show = 20; next }
		{ if (show > 0) { print; show-- } else buf[++n] = $0 }
		END {
			for (f in fp) printf "file %s: %d PASS, %d FAIL\n", f, fp[f], ff[f] + 0
			for (f in ff) if (!(f in fp)) printf "file %s: 0 PASS, %d FAIL\n", f, ff[f]
			ok = (rc == 0 && fail == 0 && last == "ALL PASS")
			if (!ok && fail == 0) {
				printf "ABORTED: the run ended with exit status %s without finishing (last passed step: %s)\n", rc, lastok
				for (i = (nraw > 20 ? nraw - 19 : 1); i <= nraw; i++) print "  " raw[i]
			}
			printf "%d PASS, %d FAIL: %s\n", pass, fail, ok ? "ALL PASS" : (fail > 0 ? "SOME FAILED" : "ABORTED")
			exit (rc != 0 ? rc : (ok ? 0 : 1))
		}'
	exit "${PIPESTATUS[1]}"
fi
SRC="${ARGS[0]:-$HERE/..}"
if [ -d "$SRC" ] && [ ! -f "$SRC/INSTRUCTIONS.md" ]; then echo "not a kit checkout (no INSTRUCTIONS.md): $SRC" >&2; exit 2; fi
T=$(python3 -I "$HERE/run-parallel.py" --run-folder $$) && [ -d "$T" ] || exit 1	# also removes the folders of killed runs of this checkout
P="$T/proj"
trap 'kill $(jobs -p) 2>/dev/null; [ -z "${RUNNER:-}" ] || wait "$RUNNER" 2>/dev/null; rm -rf "$T"' EXIT
mkdir -p "$P/.claude" "$P/docs/agent-status"
: > "$T/started"	# files of this checkout newer than this marker changed during the run (warning at the end)
if [ -d "$SRC" ]; then
	(cd "$SRC" && tar -c --exclude=.git --exclude=.DS_Store --exclude=__pycache__ --exclude=.state --exclude=benchmark/results .) | tar -x -C "$P" || exit 1
else
	python3 -c "import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$SRC" "$P" || exit 1
fi
export CLAUDE_SESSION_PID=$$ CLAUDE_PROJECT_DIR="$P" CLAUDE_MASTER_DIR="$T/state" MASTER_NO_CAFFEINE=1 MASTER_QUESTIONS_FILE="$T/q.md"
export SESSION_MASTER_SERVER="${SESSION_MASTER_SERVER:-off}"	# writes run in-process; the server checks turn it on for their own copy
export SESSION_MASTER_KIT_LEDGER_OK=1	# $P is a temp copy of a kit checkout: its ledger may be written (10.8.1 kit-checkout guard)
mkdir "$T/bin" && printf '#!/bin/sh\nexit 1\n' > "$T/bin/claude" && chmod +x "$T/bin/claude"	# no test starts the installed CLI
export PATH="$T/bin:$PATH"
export TMPDIR="$T/tmp" TEMP="$T/tmp" TMP="$T/tmp"; mkdir -p "$TMPDIR"	# everything the tests create in the temp folder goes away with $T
export HOME="$T/home" USERPROFILE="$T/home"; mkdir -p "$HOME"	# and so do the default state folders and everything else below the home folder
unset SESSION_MASTER_STATE_ROOT AGENT_ROOT SESSION_MASTER_DIR SESSION_MASTER_PROJECT_DIR CODEX_MASTER_DIR GEMINI_MASTER_DIR CODEX_PROJECT_DIR GEMINI_PROJECT_DIR
unset SESSION_MASTER_RAG_DIR CLAUDE_RAG_DIR MASTER_LEDGER_FILE MASTER_TASKS_FILE
[ -n "$JOBS" ] || JOBS=$(python3 -I "$HERE/run-parallel.py" --default-jobs)
# Keep a pristine copy for discovered Python files while shell checks mutate their project.
cp -R "$P" "$T/pristine" || exit 1
ONLY=""
if [ -n "${TEST_KIT_ONLY_FILE:-}" ]; then
	ONLY=$(grep -vE '^(#|[[:space:]]*$)' "$TEST_KIT_ONLY_FILE" | tr -d '\r' | tr '\n' ,) || exit 1
	ONLY="${ONLY%,}"
fi
PY_TESTS=(python3 -I "$HERE/run-parallel.py" --kit "$T/pristine" --jobs "$JOBS" --verbose)
[ -z "$ONLY" ] || PY_TESTS+=(--only "$ONLY")
if [ "$JOBS" -gt 1 ]; then
	"${PY_TESTS[@]}" >"$T/python.log" 2>&1 &
	RUNNER=$!
fi
M() { python3 -I "$P/session-master-kit/master.py" "$@"; }
fail=0
# The output of every test file is printed in full, indented by two spaces: PASS and FAIL at the start of a line are the checks of this script.
show() { sed 's/^/  /'; }
hits() { show < "$1"; }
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
M procs | grep -q "agent job-a UNKNOWN"; ok $? "agent-hook registered job-a"
M agent-add --from me job-a "manual" --status docs/agent-status/job-a.md >/dev/null
[ "$(grep -c '"agent": "job-a"' "$T/state/procs.json")" = 1 ]; ok $? "agent-add after hook: one entry"
M status-all | grep -q "job-a UNKNOWN.*No verified worker"; ok $? "status-all"
printf 'STATUS: DONE\n' >> "$P/docs/agent-status/job-a.md"
M procs | grep -q "job-a DONE (status file)"; ok $? "STATUS: DONE -> done"
M agent-add --from me old-job "old" --status docs/agent-status/old.md >/dev/null
M archive old-job --force | grep -q "archived 1"; ok $? "archive"
M procs --all | grep -q "old-job.*archived"; ok $? "procs --all shows archived"
M procs >/dev/null 2>&1; ok $? "procs runs (no handover file, no git)"
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"Done.\nShould I deploy it?"}]}}' > "$T/tr.jsonl"
echo '{"transcript_path":"'"$T"'/tr.jsonl"}' | M stop-hook | grep -q "q-add before asking"; ok $? "stop-hook reminder"
echo 'garbage' | M stop-hook; ok $? "stop-hook fails open"
# The Sonnet default and the Fable rule belong to the Claude provider.
MASTER_LEDGER_FILE="$T/brief-ledger.jsonl" MASTER_TASKS_FILE="$T/brief-tasks.md" MASTER_QUESTIONS_FILE="$T/brief-questions.md" SESSION_MASTER_PROVIDER=claude M brief jobx 2>/dev/null | grep -q "skeleton written to session-master-kit/briefs/t1-jobx.md"; ok $? "brief writes the brief file (9.4.0)"
grep -q "STATUS: DONE" "$P/session-master-kit/briefs/t1-jobx.md"; ok $? "brief has STATUS: DONE rule"
grep -q "Edit tool" "$P/session-master-kit/briefs/t1-jobx.md"; ok $? "brief has Edit-tool pitfall"
grep -q "PRODUCT ACCURACY RULE" "$P/session-master-kit/briefs/t1-jobx.md"; ok $? "brief has product accuracy rule (9.4.0)"
MASTER_LEDGER_FILE="$T/brief-ledger.jsonl" MASTER_TASKS_FILE="$T/brief-tasks.md" MASTER_QUESTIONS_FILE="$T/brief-questions.md" SESSION_MASTER_PROVIDER=claude M brief jobx 2>&1 | grep -q "NOT overwritten"; ok $? "brief never overwrites an existing brief (9.4.0)"
M brief-check t1-jobx >/dev/null 2>&1; [ $? = 1 ]; ok $? "brief-check fails while placeholders are left (9.4.0)"
grep -q "MODEL: sonnet" "$P/session-master-kit/briefs/t1-jobx.md"; ok $? "brief uses the default mid model"
SESSION_MASTER_PROVIDER=claude M brief jobf --no-register --model fable 2>&1 | grep -q "needs --fable-reason"; ok $? "brief --model fable without a reason refused (10.3.0)"
[ ! -f "$P/session-master-kit/briefs/jobf.md" ]; ok $? "refused fable brief wrote nothing (10.3.0)"
SESSION_MASTER_PROVIDER=claude M brief jobg --no-register --model fable --context-limit 200000 --fable-reason "proof of save compatibility across 4 versions" >/dev/null 2>&1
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
sleep 600 & SPID=$!
mkdir -p "$T/state"; echo '{"name": "other-master", "pid": '$SPID', "since": "2026-12-07 10:00:00"}' > "$T/state/master.json"
M t-add --title "x" "y" 2>&1 | grep -q "BLOCKED (master lock)"; ok $? "t-add blocked for non-master"
M q-add --title "x" "y?" 2>&1 | grep -q "BLOCKED (master lock)"; ok $? "q-add blocked for non-master"
echo '{"tool_name":"Edit","tool_input":{"file_path":"'"$P"'/docs/open-tasks.md"}}' | M hook 2>/dev/null; [ $? = 2 ]; ok $? "hook blocks Edit of tasks file"
echo '{"tool_name":"Write","tool_input":{"file_path":"'"$P"'/docs/open-questions.md"}}' | M hook 2>/dev/null; [ $? = 2 ]; ok $? "hook blocks Write of questions file"
echo '{"tool_name":"Edit","tool_input":{"file_path":"C:\\proj\\docs\\open-tasks.md"}}' | M hook 2>/dev/null; [ $? = 2 ]; ok $? "hook blocks Edit with a Windows backslash path"
grep -c "^### T" "$T/t.md" | grep -q '^2$'; ok $? "blocked t-add wrote nothing"
kill $SPID 2>/dev/null; wait $SPID 2>/dev/null
M t-add --title "after" "master gone" | grep -q "added T3"; ok $? "dead master -> fails open"
# ---- v9: platform helpers ----
M platform-check >"$T/pc.txt" 2>&1; ok $? "platform-check (locks, process table, own process, cwd)"
hits "$T/pc.txt"
M --help 2>&1 | grep -q "platform-check"; ok $? "usage lists platform-check"
python3 -I -c "import json,sys; json.load(open(sys.argv[1]))" "$P/examples/hooks/claude.settings.hooks.windows.example.json"; ok $? "windows settings example is valid JSON"
grep -q 'session-master-kit/hook.sh' "$P/examples/hooks/claude.settings.hooks.windows.example.json"; ok $? "windows settings example uses the hook launcher"
python3 -I "$P/session-master-kit/session-procs.py" >/dev/null 2>&1; [ $? = 2 ]; ok $? "session-procs.py usage exit 2"
sleep 600 & CPID=$!
python3 -I "$P/session-master-kit/session-procs.py" $$ >"$T/sp.txt" 2>&1; SPRC=$?
grep -q "CHILD  $CPID " "$T/sp.txt" && [ $SPRC = 1 ]; ok $? "session-procs.py lists a child process of the session, exit 1"
kill $CPID 2>/dev/null; wait $CPID 2>/dev/null
python3 -I "$P/session-master-kit/session-procs.py" 2147483 >"$T/sp2.txt" 2>&1
grep -q "is gone" "$T/sp2.txt"; ok $? "session-procs.py: dead session pid reported"
M procs --all >/dev/null 2>&1; ok $? "procs --all"
PAT="A""OF|ao""f-dev|Age"" of Fear|sli""wko|lesz""ek"
! grep -r -i -n -E --exclude-dir=.state --exclude-dir=__pycache__ "$PAT" "$P" | grep -v "github.com/lsliwko/session-master-kit" >"$T/names.txt"; ok $? "no project or author names in the kit (README GitHub URL excepted)"
hits "$T/names.txt"
# 9.4.0: one shared search index per project (worktrees resolve to the main checkout; another root never replaces it)
CS="$P/session-master-kit/code-search.py"; DS="$P/session-master-kit/doc-search.py"
mkdir -p "$T/main/.git/worktrees/wt1" "$T/wt1" "$T/main/src" "$T/main/docs" "$T/other/src"
echo "gitdir: $T/main/.git/worktrees/wt1" > "$T/wt1/.git"
printf 'class Shared { void hello() {} }\n' > "$T/main/src/Shared.java"; printf 'class Other {}\n' > "$T/other/src/Other.java"
printf '# Guide\n## Shared rule\nalways share\n' > "$T/main/docs/guide.md"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" index >/dev/null 2>&1)
(cd "$T/wt1" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" def Shared 2>&1) | grep -q "Shared"; ok $? "code-search: a worktree agent finds symbols in the main checkout's shared index (9.4.0)"
[ -f "$T/main/.smk/db/code.sqlite" ] && [ ! -e "$T/wt1/.smk/db" ] && [ ! -e "$T/home/.cache/claude-master/wt1" ]; ok $? "code-search: worktree uses the main project's index folder, no second index (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_RAG_DIR="$T/main/.smk/db" HOME="$T/home" python3 -I "$CS" index --root "$T/other" >/dev/null 2>&1); [ $? = 2 ]; ok $? "code-search: indexing another root into the shared index is refused (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" def Shared 2>&1) | grep -q "Shared"; ok $? "code-search: shared index intact after the refused run (9.4.0)"
(cd "$T/wt1" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$DS" index >/dev/null 2>&1)
[ -f "$T/main/.smk/db/docs.sqlite" ] && [ ! -e "$T/wt1/.smk/db" ]; ok $? "doc-search: worktree indexes into the main project's shared index (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$DS" index --root "$T/other" >/dev/null 2>&1); [ $? = 2 ]; ok $? "doc-search: indexing another root into the shared index is refused (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= CLAUDE_RAG_DIR="$T/rag2" HOME="$T/home" python3 -I "$CS" index --root "$T/other" >/dev/null 2>&1) && [ -f "$T/rag2/code.sqlite" ]; ok $? "CLAUDE_RAG_DIR gives a separate index (9.4.0)"
has "^## Helper LLM" "$P/INSTRUCTIONS.md" && has "helper_llm" "$P/session-master-config.json" && has "master.py helper" "$P/README.md"; ok $? "INSTRUCTIONS/README/config example document the helper LLM"
has "^## Parallel working copies" "$P/INSTRUCTIONS.md" && has "merge-copies" "$P/README.md"; ok $? "INSTRUCTIONS/README document copy and merge-copies"
has "^## Context limits and compaction" "$P/INSTRUCTIONS.md" && has "context-tune --history" "$P/INSTRUCTIONS.md" && has '"context_tuning"' "$P/INSTRUCTIONS.md" && has "context-tune" "$P/README.md" && has '`post_compact`' "$P/PLUGINS.md"; ok $? "INSTRUCTIONS/README/PLUGINS document context-tune, tuning settings, history and compaction"
has "^## 10.5.0" "$P/CHANGELOG.md" && has "dashboard.py" "$P/README.md"; ok $? "CHANGELOG/INSTRUCTIONS/README document 10.5.0"
has "^## 10.4.0" "$P/CHANGELOG.md" && has "providers/" "$P/README.md"; ok $? "CHANGELOG/INSTRUCTIONS/README document 10.4.0 (multi-provider)"
has "^## 10.2.0" "$P/CHANGELOG.md" && has "t-tokens" "$P/INSTRUCTIONS.md" && has "t-tokens" "$P/README.md" && has '`t_tokens`' "$P/PLUGINS.md"; ok $? "CHANGELOG/INSTRUCTIONS/README/PLUGINS document 10.2.0 (tokens per task)"
has "^## 14. Master notes and sub-agent question requests" "$P/PLUGINS.md" && has "Append-only improvement ledger" "$P/INSTRUCTIONS.md" && has "master-improvement-ledger.jsonl" "$P/README.md"; ok $? "PLUGINS/INSTRUCTIONS/README document master notes and question requests (10.7.0)"
has "Every code change needs concise in-code documentation" "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require in-code behavior and rationale documentation"
grep -Fqx '15. The master must delegate all code writing to sub-agents, including fixes and tests. The master coordinates the work, handles communication, and reviews the results or assigns another sub-agent to review them.' "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require the master to delegate all coding and arrange review"
grep -Fqx '16. The master must keep context use low. Delegate broad investigations, large file and log reads, lengthy checks and detailed reviews early. Ask for concise findings with references. Keep details in agent status files and retrieve only what the master needs to decide or verify.' "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require early delegation to conserve master context"
has "20. Make minimal code changes: change only the lines the task needs." "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules require minimal code changes"
has "Preserve line endings and leave unrelated lines unchanged" "$P/session-master-kit/templates/agent-ground-rules.md"; ok $? "agent-run ground rules preserve line endings and unrelated lines"
has "21. Fix found bugs first: every bug found" "$P/session-master-kit/templates/hard-rules.md"; ok $? "hard rules put found bugs first"
has "Report every bug you see, also outside your scope" "$P/session-master-kit/templates/brief-template.md"; ok $? "brief template asks agents to report every bug"
has "^## 13. Data in events" "$P/PLUGINS.md" && has "plugins never start agents" "$P/PLUGINS.md" && has "prompt-hook" "$P/INSTRUCTIONS.md" && has "^## 10.1.0" "$P/CHANGELOG.md"; ok $? "PLUGINS/INSTRUCTIONS/CHANGELOG document 10.1.0 (data in events, no agents from plugins, plugin hooks)"
has "master.py install" "$P/README.md" && has "master.py install" "$P/INSTRUCTIONS.md" && has "session-master-kit/master.py" "$P/PLUGINS.md"; ok $? "README/INSTRUCTIONS/PLUGINS document the install command"
has "session-master-kit/plugins/" "$P/README.md" && has "plugins --check" "$P/README.md" && has "INSTRUCTIONS.md#plugins" "$P/README.md"; ok $? "README: plugins folder path, plugins --check, link to the INSTRUCTIONS section (9.10.0)"
has "session-master-kit/plugins/" "$P/INSTRUCTIONS.md" && has "plugins --check" "$P/INSTRUCTIONS.md"; ok $? "INSTRUCTIONS: plugins folder path, plugins --check (9.10.0)"
has "session-master-kit/plugins/" "$P/PLUGINS.md" && has "plugins --check" "$P/PLUGINS.md" && has "^## 7. Adopting plugins in an existing project" "$P/PLUGINS.md" && has "PLUGINS.md" "$P/README.md" && has "PLUGINS.md" "$P/INSTRUCTIONS.md"; ok $? "PLUGINS.md: plugins folder path, plugins --check, adoption heading, linked from README and INSTRUCTIONS (9.10.2)"
if [ -n "${RUNNER:-}" ]; then
	wait "$RUNNER" || fail=1
	RUNNER=""
	cat "$T/python.log"
else
	"${PY_TESTS[@]}" || fail=1
fi
CHANGED="$(find "$HERE" "$HERE/../session-master-kit" -type f -newer "$T/started" ! -path '*/__pycache__/*' ! -path '*/.state/*' ! -name .DS_Store 2>/dev/null | head -n 5 | tr '\n' ' ')"
[ -z "$CHANGED" ] || echo "WARNING: checkout files changed during this run, failures may come from that: $CHANGED"
rm -rf "$T"
[ $fail = 0 ] && echo "ALL PASS" || { echo "SOME FAILED"; exit 1; }

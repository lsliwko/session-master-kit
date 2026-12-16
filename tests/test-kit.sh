#!/bin/bash
# Checks the session-master kit (10.0.0; the kit checkout, or a zip of it; the installable folder is session-master-kit/) in a temp folder: usage, commands against a temp registry, hook pipe-tests,
# platform helpers (locks, process table, keep-awake, after-demo, session-procs.py), Windows code paths (mock), no names.
# Usage: tests/test-kit.sh [--summary] [--jobs N] [KIT_FOLDER|ZIP]   (default: the folder above tests/)   (touches nothing outside its temp folder; Linux: also runs in Docker)
#   --summary: print only FAIL lines (with their capped detail lines), per-test-file totals and one final count line.
#   --jobs N: run the Python test files in N parallel sandboxes (tests/run-parallel.py; default: CPU count, at most 6); --jobs 1 = one after the other
#   in this script's own order. The shell checks below run as one more job next to the sandboxes; the output order is the same in both modes.
#   Failure detail lines are cut to 160 characters and capped at 20 per check ("N more"), so a failing check never floods the log.
HERE="$(cd "$(dirname "$0")" && pwd)"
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
			for (i = (n > 20 ? n - 19 : 1); i <= n; i++) print substr(buf[i], 1, 160); print; n = 0; show = 20; next }
		{ if (show > 0) { print substr($0, 1, 160); show-- } else buf[++n] = $0 }
		END {
			for (f in fp) printf "file %s: %d PASS, %d FAIL\n", f, fp[f], ff[f] + 0
			for (f in ff) if (!(f in fp)) printf "file %s: 0 PASS, %d FAIL\n", f, ff[f]
			ok = (rc == 0 && fail == 0 && last == "ALL PASS")
			if (!ok && fail == 0) {
				printf "ABORTED: the run ended with exit status %s without finishing (last passed step: %s)\n", rc, lastok
				for (i = (nraw > 20 ? nraw - 19 : 1); i <= nraw; i++) print "  " substr(raw[i], 1, 160)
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
export SESSION_MASTER_KIT_LEDGER_OK=1	# $P is a temp copy of a kit checkout: its ledger may be written (10.8.1 kit-checkout guard)
mkdir "$T/bin" && printf '#!/bin/sh\nexit 1\n' > "$T/bin/claude" && chmod +x "$T/bin/claude"	# no test starts the installed CLI
export PATH="$T/bin:$PATH"
export TMPDIR="$T/tmp" TEMP="$T/tmp" TMP="$T/tmp"; mkdir -p "$TMPDIR"	# everything the tests create in the temp folder goes away with $T
export HOME="$T/home" USERPROFILE="$T/home"; mkdir -p "$HOME"	# and so do the default state folders and everything else below the home folder
unset SESSION_MASTER_STATE_ROOT
[ -n "$JOBS" ] || JOBS=$(python3 -I "$HERE/run-parallel.py" --default-jobs)
# TEST_KIT_ONLY_FILE=LIST: run only the Python test files named in LIST (one per line, # comments); the checks of the others print SKIP.
# The filter lives in the parallel mode, so a single worker becomes two.
ONLY=""
if [ -n "${TEST_KIT_ONLY_FILE:-}" ]; then
	ONLY=$(grep -vE '^(#|[[:space:]]*$)' "$TEST_KIT_ONLY_FILE" | tr -d '\r' | tr '\n' ,) || exit 1
	ONLY="${ONLY%,}"
	[ "$JOBS" -gt 1 ] || JOBS=2
fi
if [ "$JOBS" -gt 1 ]; then
	# Parallel mode: tests/run-parallel.py runs every Python test file in its own sandbox (kit copy, state, home, temp folder) from a pristine
	# snapshot of $P and writes NAME.out / NAME.rc into $T/par. The python3 function below hands a test file's stored output and exit status to
	# the unchanged `python3 FILE ... | filter; ok ${PIPESTATUS[0]}` lines of this script, so labels and order stay as in a serial run.
	mkdir -p "$T/par" && cp -R "$P" "$T/pristine" || exit 1
	python3 -I "$HERE/run-parallel.py" --kit "$T/pristine" --jobs "$JOBS" --out "$T/par" ${ONLY:+--only "$ONLY"} &
	RUNNER=$!
	python3() {
		local a s="" b
		for a in "$@"; do case "$a" in -*) ;; *) s="$a"; break ;; esac; done
		b="${s##*/}"
		case "$s" in *.py) [ "${s%/*}" = "$P/tests" ] || [ "${s%/*}" = "$HERE" ] || { command python3 "$@"; return $?; } ;; *) command python3 "$@"; return $? ;; esac
		[ -z "$ONLY" ] || case ",$ONLY," in *",$b,"*) ;; *) : > "$T/skipped"; return 0 ;; esac
		while [ ! -f "$T/par/$b.rc" ]; do
			kill -0 "$RUNNER" 2>/dev/null || { [ -f "$T/par/$b.rc" ] || { command python3 "$@"; return $?; }; break; }	# runner gone: run it here
			sleep 0.2
		done
		cat "$T/par/$b.out"
		return "$(cat "$T/par/$b.rc")"
	}
fi
M() { python3 -I "$P/session-master-kit/master.py" "$@"; }
fail=0
# 10.10.0: failure detail output is compact: each line cut to 160 characters, at most 20 lines per check
hits() { cut -c1-160 "$1" | head -20; local n; n=$(wc -l < "$1"); [ "$n" -gt 20 ] && echo "  ... $((n - 20)) more"; return 0; }
rest() { grep -v "^PASS" "$1" | cut -c1-160 | head -20; return 0; }
# 10.8.1: grep -q that names the missing pattern and file when it fails (a docs check FAIL then says what is missing)
has() { grep -q "$@" && return 0; echo "  not found: grep -q $*"; return 1; }
ok() {
	if [ -f "$T/skipped" ]; then
		rm -f "$T/skipped"
		echo "SKIP $2"
	elif [ "$1" = 0 ]; then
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
M archive old-job --force | grep -q "archived 1"; ok $? "archive"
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
grep -q "^FAIL" "$T/pc.txt" && rest "$T/pc.txt"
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
grep -q "^FAIL" "$T/win.txt" && rest "$T/win.txt"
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
[ -f "$T/home/.cache/claude-master/main/rag/code.sqlite" ] && [ ! -e "$T/home/.cache/claude-master/wt1" ]; ok $? "code-search: worktree uses the main project's index folder, no second index (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_RAG_DIR="$T/home/.cache/claude-master/main/rag" HOME="$T/home" python3 -I "$CS" index --root "$T/other" >/dev/null 2>&1); [ $? = 2 ]; ok $? "code-search: indexing another root into the shared index is refused (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$CS" def Shared 2>&1) | grep -q "Shared"; ok $? "code-search: shared index intact after the refused run (9.4.0)"
(cd "$T/wt1" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$DS" index >/dev/null 2>&1)
[ -f "$T/home/.cache/claude-master/main/rag/docs.sqlite" ]; ok $? "doc-search: worktree indexes into the main project's shared index (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= HOME="$T/home" python3 -I "$DS" index --root "$T/other" >/dev/null 2>&1); [ $? = 2 ]; ok $? "doc-search: indexing another root into the shared index is refused (9.4.0)"
(cd "$T/main" && env -u CLAUDE_PROJECT_DIR -u SESSION_MASTER_PROJECT_DIR -u SESSION_MASTER_DIR CLAUDE_MASTER_DIR= CLAUDE_RAG_DIR="$T/rag2" HOME="$T/home" python3 -I "$CS" index --root "$T/other" >/dev/null 2>&1) && [ -f "$T/rag2/code.sqlite" ]; ok $? "CLAUDE_RAG_DIR gives a separate index (9.4.0)"
python3 "$HERE/test-kit-features.py" "$P" >"$T/feat.txt" 2>&1; ok $? "9.2.0 features (version, stats, doc-search, code-search, context-cap hook; test-kit-features.py)"
rest "$T/feat.txt"
python3 "$HERE/test-kit-gaps.py" "$P" >"$T/gaps.txt" 2>&1; ok $? "9.3.0 gaps (unregistered/quiet status files, brief registers, flag text refused, detached watcher, load warnings; test-kit-gaps.py)"
rest "$T/gaps.txt"
python3 "$HERE/test-kit-lessons.py" "$P" >"$T/lessons.txt" 2>&1; ok $? "9.6.0 lessons (keep-list, close-status, q-add --default/q-note, build-stale WAIT + compile hint, context-cap check; test-kit-lessons.py)"
rest "$T/lessons.txt"
python3 "$HERE/test-kit-slim.py" "$P" >"$T/slim.txt" 2>&1; ok $? "9.7.0 slim handover (size check, start-load, todo-open, quotes-check, templates; test-kit-slim.py)"
rest "$T/slim.txt"
python3 "$HERE/test-kit-feedback.py" "$P" >"$T/feedback.txt" 2>&1; ok $? "9.8.0 (feedback-ledger.py, short usage errors, context_cap off, haiku in the token ledger; test-kit-feedback.py)"
rest "$T/feedback.txt"
python3 "$HERE/test-kit-990.py" "$P" >"$T/k990.txt" 2>&1; ok $? "9.9.0 (q-add option labels + --supersedes, context_cap_hook off, proc-wait re-arm hint, template texts; test-kit-990.py)"
rest "$T/k990.txt"
python3 "$HERE/test-kit-ledger.py" "$P" >"$T/ledger.txt" 2>&1; ok $? "9.9.0 ledger (append-only JSONL for questions/tasks, views, history, stats, import, hand-edit warning, corrupt line, concurrency; test-kit-ledger.py)"
rest "$T/ledger.txt"
python3 "$HERE/test-kit-plugins.py" "$P" >"$T/plugins.txt" 2>&1; ok $? "9.10.0 plugins (discovery, load order, broken/incompatible/disabled plugins, commands, claim/status lines, events, brief pitfalls, hook decisions, config, state, plugins --check, examples; test-kit-plugins.py)"
rest "$T/plugins.txt"
python3 "$HERE/test-kit-plugins-e2e.py" "$P" >"$T/plugins-e2e.txt" 2>&1; ok $? "9.10.0 plugins end-to-end (install, example plugins, claim/status-all, hook deny/allow, custom event plugin, broken/disabled plugins, fork migration, kit upgrade; test-kit-plugins-e2e.py)"
rest "$T/plugins-e2e.txt"
python3 "$HERE/test-kit-9101.py" "$P" >"$T/k9101.txt" 2>&1; ok $? "9.10.1 fixes (verbatim ledger-import, imported closes not counted today, MCP node servers are not sessions; test-kit-9101.py)"
rest "$T/k9101.txt"
python3 "$HERE/test-kit-10.py" "$P" >"$T/k10.txt" 2>&1; ok $? "10.0.0 (install into <project>/session-master-kit/, project from the script location, kit-folder config + state_dir + messages, brief_write, migrate with forwarders; test-kit-10.py)"
rest "$T/k10.txt"
python3 "$HERE/test-kit-1010.py" "$P" >"$T/k1010.txt" 2>&1; ok $? "10.1.0 (plugin hooks prompt-hook/post-hook/session-hook/event-hook, new kit events, *_path payload fields + 4 KB cap, api.emit, api.sqlite, api.post/ask/task/spawn/after_demo/lock/notify; test-kit-1010.py)"
rest "$T/k1010.txt"
python3 "$HERE/test-kit-1020.py" "$P" >"$T/k1020.txt" 2>&1; ok $? "10.2.0 (tokens/time/model per task, task + question ledger fields, ts offset/kit/batch, views only when present, report, session-stats activities, master-only; test-kit-1020.py)"
rest "$T/k1020.txt"
python3 "$HERE/test-kit-1040.py" "$P" >"$T/k1040.txt" 2>&1; ok $? "10.4.0 multi-provider (Claude, Gemini/Antigravity, GPT/Codex detection, hooks, transcripts, model tiers; test-kit-1040.py)"
rest "$T/k1040.txt"
python3 "$HERE/test-kit-handover-skills.py" "$P" >"$T/handover-skills.txt" 2>&1; ok $? "provider takeover skills + Codex hook discovery/fallback; test-kit-handover-skills.py"
rest "$T/handover-skills.txt"
python3 -I "$HERE/test-kit-host-telemetry.py" "$P"; ok $? "host telemetry integration and session isolation"
python3 -I "$HERE/test-kit-restart.py" "$P"; ok $? "dashboard restart from disk and rejected invalid edits"
python3 -I "$HERE/test-kit-ownership.py" "$P"; ok $? "master ownership, process visibility and fencing"
python3 -I "$HERE/test-kit-lock-lease.py" "$P" 2>&1 | grep -v "Warning\|^  \|^$"; ok ${PIPESTATUS[0]} "T63 lease locks: contention, SIGKILL reclaim, live/unknown holders preserved"
python3 -I "$HERE/test-kit-provider-models.py" "$P"; ok $? "verified provider model discovery (offline Codex and Ollama)"
python3 -I "$HERE/test-kit-t253-fixes.py" "$P"; ok $? "core audit fixes: tolerant JSONL, archive keeps damaged lines, merge-copies revert, dashboard --stop, feedback merge/no shell, write gate, hook merge, small scripts (test-kit-t253-fixes.py)"
python3 -I "$HERE/test-kit-tier-question.py" "$P"; ok $? "tier question at claim: one question per provider with missing tier models, recommendations, no repeat (test-kit-tier-question.py)"
python3 -I "$HERE/test-kit-state-fixes.py" "$P"; ok $? "state fixes: agent claims, archive, inbox, after-demo watcher, agent finished step, protected paths (test-kit-state-fixes.py)"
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
python3 -I "$P/tests/test-kit-helper-llm.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Optional helper LLM (config, chat/generate/embed endpoints, deadline, skip marker, one-request lock, doc/code-search reranking with keyword fallback, master.py helper; test-kit-helper-llm.py)"
has "^## Helper LLM" "$P/INSTRUCTIONS.md" && has "helper_llm" "$P/session-master-config.json" && has "master.py helper" "$P/README.md"; ok $? "INSTRUCTIONS/README/config example document the helper LLM"
python3 -I "$P/tests/test-kit-config-scripts.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "JSON5 config, config file names/precedence, install keeps config, tasks-add/tasks-list/dashboard/update scripts (test-kit-config-scripts.py)"
python3 -I "$P/tests/test-kit-agent-output.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Dashboard sub-agent console (transcript tail summaries, bounds, status fallback, /api/agent-output; test-kit-agent-output.py)"
python3 -I "$P/tests/test-kit-1081.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "10.8.1 fixes (atomic writes with retry, corrupt state recovery, ps start times, token records, kit-checkout guard, quota probe, guards; test-kit-1081.py)"
python3 -I "$P/tests/test-kit-1080.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "T80 log-analysis improvements (compact help, t-show, inbox, brief --repo, watchdog, close --auto, drift, nudge TTL; test-kit-1080.py)"
python3 -I "$P/tests/test-kit-agent-watch.py" "$P" 2>&1 | grep -v "Warning\|open(\|json\.\|_warn" | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Watchdog live signs (processes, changed work files, long limit) and DONE reports forwarded to the current master once (test-kit-agent-watch.py)"
python3 -I "$P/tests/test-kit-cli.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "compact test-kit.sh failure output + --summary, brief --register-only/--write, clearer CLI errors (test-kit-cli.py)"
python3 -I "$P/tests/test-task-loop-check.py"; ok $? "Task loop check for pending work, stalled tasks, quota and ownership"
python3 -I "$P/tests/test-kit-task-trace.py" "$P" 2>&1 | tail -12; ok ${PIPESTATUS[0]} "t-trace: joined history of one task, named missing links, --md/--json (test-kit-task-trace.py)"
python3 -I "$P/tests/test-kit-task-owner.py"; ok $? "T83 task owner: finished agent returns its in_progress task to idle"
python3 -I "$P/tests/test-kit-pause.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "PAUSED task state (t-pause/t-resume, bulk by project, views, loop skips paused, old ledgers, dashboard card; test-kit-pause.py)"
python3 -I "$P/tests/test-kit-qtasks.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Question task links (q-add --task N[,N], Tasks line, t-show) and unlabelled entries (--unassigned, t-project, q-project; test-kit-qtasks.py)"
python3 -I "$P/tests/test-kit-claim-push.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "claim names the older session by title, post hint, handover skill vs installed plugins, plugin command notice, daily push counter; test-kit-claim-push.py"
python3 -I "$P/tests/test-kit-machine-runs.py" "$P" 2>&1 | grep -v "^PASS"; ok ${PIPESTATUS[0]} "several projects on one machine: live masters, heavy runs (queue, stale slots, exit codes, quiet), inbox posts, hook, agent limit (test-kit-machine-runs.py)"
python3 -I "$P/tests/test-kit-copies.py" "$P" 2>&1 | grep -v "^PASS"; ok ${PIPESTATUS[0]} "Parallel working copies (copy, copies, merge-copies: manifest scan, 3-way line merge, conflicts + resume, deleted/new-on-both-sides, ignore list, tests, dry run; no git; test-kit-copies.py)"
python3 -I "$P/tests/test-kit-hour-table.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Dashboard tokens-per-hour table (rows and cells from hourly buckets, empty hours, provider and series views, day boundaries, ranges; test-kit-hour-table.py)"
python3 -I "$P/tests/test-kit-token-chart-15min.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Dashboard 24 hours token chart in 15-minute buckets replaces the hour table (bucketing, ranges; test-kit-token-chart-15min.py)"
has "^## Parallel working copies" "$P/INSTRUCTIONS.md" && has "merge-copies" "$P/README.md"; ok $? "INSTRUCTIONS/README document copy and merge-copies"
python3 -I "$P/tests/test-kit-bench-dirs.py" "$P" 2>&1 | grep -v "^PASS"; ok ${PIPESTATUS[0]} "Benchmark cache and results outside the kit checkout (bench folder, --out, --cache-dir, .gitignore; test-kit-bench-dirs.py)"
python3 -I "$P/tests/test-provider-routing.py"; ok $? "Provider model tiers, routing, context limits and settings"
python3 -I "$P/tests/test-kit-compact.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Per-model context limits and compaction safety (restart-cost formula, floor/ceiling/window, smoothing + threshold, history, opt-in, context-tune, hook at/below the limits per provider, state re-injection; test-kit-compact.py)"
python3 -I "$P/tests/test-kit-compact-idle.py" "$P" 2>&1 | grep -v "^\.*$" | tail -30; ok ${PIPESTATUS[0]} "Idle-and-ready compaction (compact-ready READY and each deferral reason, readiness function, config defaults, hook deferred/ready/off/failed check, native window margin; test-kit-compact-idle.py)"
python3 -I "$P/tests/test-kit-weekly-report.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Weekly report: one name per model, question wait line, waste lines (test-kit-weekly-report.py)"
python3 -I "$P/tests/test-kit-summary.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "--summary reports an aborted run as ABORTED, never as ALL PASS (test-kit-summary.py)"
python3 -I "$P/tests/test-kit-prerelease.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "DONE, PRE-RELEASE task state: t-prerelease, loop and dashboard skip, scoped t-release and dry run (test-kit-prerelease.py)"
python3 -I "$P/tests/test-kit-only-provider.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Tasks bound to one provider: t-add/t-set --only-provider, derived BLOCKED state (every reason), brief and Agent hook refusal, task loop and t-progress --next skip, dashboard and API v2 (test-kit-only-provider.py)"
python3 -I "$P/tests/test-kit-task-block.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Tasks that wait for questions and tasks: t-block, derived BLOCKED state, refusals, freed tasks printed, archive, task loop, dashboard and API v2 (test-kit-task-block.py)"
python3 -I "$P/tests/test-kit-dashboard-autorestart.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Dashboard restarts itself after kit files changed: same port, one process, failed startup check keeps the old server, off switch (test-kit-dashboard-autorestart.py)"
python3 -I "$P/tests/test-kit-dashboard-port.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Dashboard port: first free port from the start port, explicit taken port exits 1, running dashboard announced, --stop, restart keeps the port (test-kit-dashboard-port.py)"
python3 -I "$P/tests/test-kit-task-actions.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Task buttons: every action in every task state (allowed or 409 and unchanged), page buttons, inbox posts, clock stops at a pause (test-kit-task-actions.py)"
python3 -I "$P/tests/test-kit-search-refresh.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "doc-search and code-search refresh a stale index before a query, --no-index skips it (test-kit-search-refresh.py)"
python3 -I "$P/tests/test-kit-search-mcp-via.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "MCP search metrics via=mcp, dashboard CLI/MCP split, setup --mcp merge, reread-guard search_dir (test-kit-search-mcp-via.py)"
python3 -I "$P/tests/test-kit-code-search.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "code-search: index lifecycle, parsers, every query command, config keys, metrics (test-kit-code-search.py)"
python3 -I "$P/tests/test-kit-doc-search.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "doc-search: index lifecycle, sections, chunking, ranking, non-ASCII, metrics (test-kit-doc-search.py)"
python3 -I "$P/tests/test-kit-project-root.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Project discovery and index root safety (test-kit-project-root.py)"
python3 -I "$P/tests/test-kit-index-use.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Index usage, search hints, MCP registration and read-only indexes (test-kit-index-use.py)"
python3 -I "$P/tests/test-kit-search-mcp.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "search-mcp: protocol, both tools, malformed requests (test-kit-search-mcp.py)"
python3 -I "$P/tests/test-kit-compact-context.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "context size after a compact boundary uses its postTokens, not the pre-compact usage (test-kit-compact-context.py)"
python3 -I "$P/tests/test-kit-compaction-counter.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Context window compaction counts and incremental transcript reads (test-kit-compaction-counter.py)"
python3 -I "$P/tests/test-kit-dash-fix-a.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard task tokens, group USD, running subagents, unattributed row (test-kit-dash-fix-a.py)"
python3 -I "$P/tests/test-kit-dash-fix-b.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard model aliases merged, other row, provider window from row start (test-kit-dash-fix-b.py)"
python3 -I "$P/tests/test-kit-dash-fix-c.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "task progress on prerelease/resume, capped proc rows, sqlite totals (test-kit-dash-fix-c.py)"
python3 -I "$P/tests/test-kit-dash-double-count.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "ledger + session-stats agent rows counted once (test-kit-dash-double-count.py)"
python3 -I "$P/tests/test-kit-dash-b1-b9.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard calendar-day bars, ledger cap, hourly cache key (test-kit-dash-b1-b9.py)"
python3 -I "$P/tests/test-kit-claude-allowance.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Claude allowance from the status line: statusline.py, file probe, expiry, staleness, transcript fallback (test-kit-claude-allowance.py)"
python3 -I "$P/tests/test-kit-dash-data-tasks.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard data: tasks panel states, projects, tokens, API entries (test-kit-dash-data-tasks.py)"
python3 -I "$P/tests/test-kit-dashboard-cache.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard snapshot cache: changed/deleted source, mutation, minute bucket, threads, cache == no cache (test-kit-dashboard-cache.py)"
python3 -I "$P/tests/test-kit-dash-data-questions.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard data: questions panel counts, projects, API entries (test-kit-dash-data-questions.py)"
python3 -I "$P/tests/test-kit-question-pictures.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "question picture validation, metadata and discovery (test-kit-question-pictures.py)"
python3 -I "$P/tests/test-kit-dash-data-providers.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard data: providers usage, allowance, self-test, context gauges (test-kit-dash-data-providers.py)"
python3 -I "$P/tests/test-kit-provider-sqlite-usage.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "provider SQLite usage and allowance (test-kit-provider-sqlite-usage.py)"
python3 -I "$P/tests/test-kit-dash-data-tokens.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard data: usage windows, task groups, agents, hourly chart (test-kit-dash-data-tokens.py)"
python3 -I "$P/tests/test-kit-dash-data-system.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard data: processes, SQLite, guard savings (test-kit-dash-data-system.py)"
python3 -I "$P/tests/test-kit-precompact-guard.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "no compaction before the handover is rewritten past the soft limit (test-kit-precompact-guard.py)"
python3 -I "$P/tests/test-kit-compact-margin.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Claude autoCompactWindow = hard limit + context_tuning.compact_buffer (default 45000, configured, 0 = old, dry run writes nothing; test-kit-compact-margin.py)"
python3 -I "$P/tests/test-kit-dashboard-api.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard POST API over HTTP: routes, bad JSON, oversize body, Origin/Host, CLI agreement (test-kit-dashboard-api.py)"
python3 -I "$P/tests/test-kit-context-limits-api.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "recommended per-model context limits over HTTP: providers panel rows, apply route, validation, native window, provider-wide soft limit (test-kit-context-limits-api.py)"
python3 -I "$P/tests/test-kit-limits-seen.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "new limit recommendations on the provider row: badge data, seen marker route, threshold, damaged file, guards (test-kit-limits-seen.py)"
python3 -I "$P/tests/test-kit-installer-merge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "installer over foreign hooks, invalid JSON, read-only dir, rerun, killed install, odd paths (test-kit-installer-merge.py)"
python3 -I "$P/tests/test-kit-install-rollback.py" "$P" 2>&1 | grep -v "^PASS" | tail -5; ok ${PIPESTATUS[0]} "install self-test, previous version back after a failure, --rollback, killed install, failed restore (test-kit-install-rollback.py)"
python3 -I "$P/tests/test-kit-crash-safety.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "crash safety: cut state files, torn inbox lines, killed writers (test-kit-crash-safety.py)"
python3 -I "$P/tests/test-kit-archiver.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "archiver: watermark ids, repeated archives (test-kit-archiver.py)"
python3 -I "$P/tests/test-kit-provider-quota-parsers.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "provider quota parsers (test-kit-provider-quota-parsers.py)"
python3 -I "$P/tests/test-kit-copies-edge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "agent copies edge cases (test-kit-copies-edge.py)"
python3 -I "$P/tests/test-kit-copies-refresh.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "agent copies: keep_both files, one-line merges, conflict report, copy-refresh, overlap (test-kit-copies-refresh.py)"
python3 -I "$P/tests/test-kit-estimates.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Estimate accuracy: size bands, too-few-data limit, report --by estimates, derived expectation by category/size (test-kit-estimates.py)"
python3 -I "$P/tests/test-kit-state-files.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "state_files.py: damaged and unreadable files, locks for commands and hooks, parallel writers, kept lines (test-kit-state-files.py)"
python3 -I "$P/tests/test-kit-state-bugs.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "busy guard lock, fence tokens, damaged lines, one-time announcements, dashboard pid file, plugin output files (test-kit-state-bugs.py)"
python3 -I "$P/tests/test-kit-concurrency.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "parallel writers on shared state (test-kit-concurrency.py)"
python3 -I "$P/tests/test-kit-master-state-units.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "master state units (test-kit-master-state-units.py)"
python3 -I "$P/tests/test-kit-claim-reown.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "claim re-owns the agents of a restarted master (test-kit-claim-reown.py)"
python3 -I "$P/tests/test-kit-claim-name.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "claim rejects an option-like NAME (test-kit-claim-name.py)"
python3 -I "$P/tests/test-kit-upgrade-hints.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "who writes nothing, install names differing plugins and running processes (test-kit-upgrade-hints.py)"
python3 -I "$P/tests/test-kit-upgrade-hints2.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "COMMAND --help, install hint lines, SessionStart templates, dashboard port/title, no version in docstrings (test-kit-upgrade-hints2.py)"
python3 -I "$P/tests/test-kit-clashes.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "clashes between sessions and projects (test-kit-clashes.py)"
python3 -I "$P/tests/test-kit-auto-size-nogit.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "t-done --auto-size from the hook write log, no git, log trim (test-kit-auto-size-nogit.py)"
python3 -I "$P/tests/test-kit-nogit-core.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "handover_age folder walk + caps, kit update from a zip, no git (test-kit-nogit-core.py)"
python3 -I "$P/tests/test-kit-agent-run.py" "$P" 2>&1 | tail -12; ok ${PIPESTATUS[0]} "foreground agent jobs, sandbox and read-only git guard (test-kit-agent-run.py)"
python3 -I "$P/tests/test-kit-tier-effort.py" 2>&1 | tail -12; ok ${PIPESTATUS[0]} "tier reasoning effort, briefs, dashboard settings and offline model warnings (test-kit-tier-effort.py)"
python3 -I "$P/tests/test-kit-agent-work-dir.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "agent work dir in the registry: create, keep at agent-done, guarded removal at archive (test-kit-agent-work-dir.py)"
python3 -I "$P/tests/test-kit-agent-tasks.py" "$P" 2>&1 | grep -v "^PASS" | tail -5; ok ${PIPESTATUS[0]} "agents belong to tasks: link from name/description, unassigned, default kind, late link, one ledger row, resumed orphan (test-kit-agent-tasks.py)"
python3 -I "$P/tests/test-kit-work-sweep.py" "$P" 2>&1 | grep -v "^PASS" | tail -5; ok ${PIPESTATUS[0]} "work-folder and copy clean-up of finished agents: reasons to keep, removal, loop step, interval, off switch, delete errors (test-kit-work-sweep.py)"
python3 -I "$P/tests/test-kit-maintenance.py" "$P" 2>&1 | grep -v "^PASS" | tail -5; ok ${PIPESTATUS[0]} "periodic maintenance: interval, new fence, off switches, dry run, failing part, repeated warnings, silent hooks, archive in the task loop, health, search indexes, index watcher (test-kit-maintenance.py)"
python3 -I "$P/tests/test-kit-maintenance-files.py" "$P" 2>&1 | grep -v "^PASS" | tail -5; ok ${PIPESTATUS[0]} "maintenance of files: log rotation, old temp and state folders, stale leases, locks and pid records, reasons to keep, dry run (test-kit-maintenance-files.py)"
python3 -I "$P/tests/test-kit-project-identity.py" "$P" 2>&1 | tail -5; ok ${PIPESTATUS[0]} "two projects of one name: own state folder, lock, inbox and process list, moved project, damaged owner file, parallel claims, shared state_dir, worktree, processes of the other project left alone (test-kit-project-identity.py)"
python3 -I "$P/tests/test-kit-mcp-protocol.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "MCP protocol transport (test-kit-mcp-protocol.py)"
python3 -I "$P/tests/test-kit-ci-workflow.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "CI workflow shape (test-kit-ci-workflow.py)"
python3 -I "$P/tests/test-kit-hook-payloads.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "every hook survives garbage payloads: exit 0, no traceback (test-kit-hook-payloads.py)"
python3 -I "$P/tests/test-kit-clock-skew.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "leases and claims under clock skew: future heartbeats, clock set back (test-kit-clock-skew.py)"
python3 -I "$P/tests/test-kit-code-search-data.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "code-search data entries: formats, filters, limits, parser_sig re-parse (test-kit-code-search-data.py)"
python3 -I "$P/tests/test-kit-index-watch.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "index-watch: start/stop/takeover, rounds index code+docs without metrics, rag_index plugin (test-kit-index-watch.py)"
python3 -I "$P/tests/test-kit-model-feedback.py" 2>&1 | tail -12; ok ${PIPESTATUS[0]} "quota routing and model feedback (test-kit-model-feedback.py)"
python3 -I "$P/tests/test-kit-model-quality.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "model_quality: normalisation, store, validation, summary, hint, CLI (test-kit-model-quality.py)"
python3 -I "$P/tests/test-kit-rules-per-type.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "hard rules by kind of job: tags, inheritance, doubtful tags, rules command, brief --kind, brief hook (test-kit-rules-per-type.py)"
python3 -I "$P/tests/test-kit-agent-handoff.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "agent handoff at the context limit: limits per model, HANDOFF state, task loop, brief --continue (test-kit-agent-handoff.py)"
python3 -I "$P/tests/test-kit-hooks-edge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "master.py hooks edge paths: file/master lock denials, agent-hook ids, stop chain (test-kit-hooks-edge.py)"
python3 -I "$P/tests/test-kit-small-scripts.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "build-stale, quotes-check, session-procs, statusline, kit_cli (test-kit-small-scripts.py)"
python3 -I "$P/tests/test-kit-feedback-cli.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "feedback-ledger command line: scan, verify, installed, assign, waive, baseline, stop-hook (test-kit-feedback-cli.py)"
python3 -I "$P/tests/test-kit-session-stats-cli.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "session-stats command line: show, record, backfill, summary, brief, agent-tokens (test-kit-session-stats-cli.py)"
python3 -I "$P/tests/test-kit-dash-metrics-helpers.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard_metrics helpers: usage-row cache, parsed-event cache, ISO epoch, percentile (test-kit-dash-metrics-helpers.py)"
python3 -I "$P/tests/test-kit-dashboard-api-more.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard API: t-start, t-reset, general-settings, provider-quota, favicon, agent-output (test-kit-dashboard-api-more.py)"
python3 -I "$P/tests/test-kit-dashboard-index.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard v2: code and docs index queries, status and updates (test-kit-dashboard-index.py)"
python3 -I "$P/tests/test-kit-dashboard-v2.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard v2: /v2 page, pinned CDN + SRI, page calls = routes, /api/v2 contract (test-kit-dashboard-v2.py)"
python3 -I "$P/tests/test-kit-dashboard-inbox.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard v2 inbox dialog: GET /inbox counts, filters, order, limits, read-only cursor, header link (test-kit-dashboard-inbox.py)"
python3 -I "$P/tests/test-kit-dashboard-hints.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard v2 tag hints: a tooltip on every tag, a text for every state (test-kit-dashboard-hints.py)"
python3 -I "$P/tests/test-kit-compiled-cache.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "compiled-code cache: changed source of the same size and time, damaged files, unwritable folder, installer, plugins/ untouched (test-kit-compiled-cache.py)"
python3 -I "$P/tests/test-kit-dash-fix-t255.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard audit fixes: locked state files, torn lines, panel errors, task_progress races, page script (test-kit-dash-fix-t255.py)"
python3 -I "$P/tests/test-kit-helper-llm-edge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "helper_llm edges: lock expiry, log rotation, HTTP errors, config (test-kit-helper-llm-edge.py)"
python3 -I "$P/tests/test-kit-helper-clis.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "helper_llm AI CLI backends: detection, order, fallback, free-model filter, argv (fake CLIs; test-kit-helper-clis.py)"
python3 -I "$P/tests/test-kit-provider-quota-edge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "provider_quota edges: transcript scan, rank tiers, delegation check, CLI (test-kit-provider-quota-edge.py)"
python3 -I "$P/tests/test-kit-master-lock-edge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "master_lock edges (test-kit-master-lock-edge.py)"
python3 -I "$P/tests/test-kit-python-calls.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Python calls instead of ps/lsof/sleep: command lines, index-watch liveness, process cwd, keep-awake (test-kit-python-calls.py)"
python3 -I "$P/tests/test-kit-platform-compat.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "platform_compat.py: every OS branch, locks, detached spawn, process-group kill (test-kit-platform-compat.py)"
python3 -I "$P/tests/test-kit-session-stats-edge.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "session-stats edges (test-kit-session-stats-edge.py)"
python3 -I "$P/tests/test-kit-provider-self-test.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "provider self-test: gaps open one note, dedupe, resolve, in-use rule (test-kit-provider-self-test.py)"
python3 -I "$P/tests/test-kit-provider-modules.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "provider interface: same members per provider, registry + unknown fallback, a fake provider reaches every consumer (test-kit-provider-modules.py)"
python3 -I "$P/tests/test-kit-dash-providers.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard providers: known models per provider, unknown-quota text, usage from ledgers (test-kit-dash-providers.py)"
python3 -I "$P/tests/test-kit-provider-gemini.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "gemini provider: agy lookup, usage JSON parse + cache, 429 log scan, discovery, hook payloads, nudges, both transcript formats (test-kit-provider-gemini.py)"
python3 -I "$P/tests/test-kit-dash-task-groups.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard task groups inferred from job names, status text and titles (test-kit-dash-task-groups.py)"
python3 -I "$P/tests/test-kit-dash-savings.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "dashboard savings panel explains a missing guard-savings ledger (test-kit-dash-savings.py)"
python3 -I "$P/tests/test-kit-task-loop-quota.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Task loop without a local quota percentage (require_quota off, inbox line, restart; test-kit-task-loop-quota.py)"
python3 -I "$P/tests/test-kit-task-loop-e2e.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Task loop end to end with real processes: claim autostart, re-claims, master death, stop survives, stop chain (test-kit-task-loop-e2e.py)"
python3 -I "$P/tests/test-kit-loop-handoff.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Stop hook without a transcript still blocks with loop text; plugin failures logged and counted (test-kit-loop-handoff.py)"
python3 -I "$P/tests/test-kit-task-loop.py" 2>&1 | tail -30; ok ${PIPESTATUS[0]} "Task loop plugin: settings, registry, finished-agent nudge, prompt and stop hooks, inbox lines (test-kit-task-loop.py)"
python3 -I "$P/tests/test-kit-loop-close-reminder.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "task loop: close reminder when every agent of an open task is done (test-kit-loop-close-reminder.py)"
python3 -I "$P/tests/test-guard-savings.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Guard telemetry (test-guard-savings.py)"
python3 -I "$P/tests/test-setup-cli.py" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "Project-only setup (installer setup, merge backup, repeat run; test-setup-cli.py)"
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
python3 "$HERE/test-kit-master-notes.py" "$P" >"$T/master-notes.txt" 2>&1; ok $? "10.7.0 question requests and cross-provider master improvement ledger (test-kit-master-notes.py)"
rest "$T/master-notes.txt"
python3 -I "$P/tests/integration/run.py" --list >/dev/null && ! grep -rqs "integration/run" "$P/.github"; ok $? "manual integration runner lists its checks and no CI workflow runs it (tests/integration/run.py)"
python3 -I "$P/tests/test-kit-one-source.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "one source per value: model tier, state/project/transcript folders, lenient ps decoding (test-kit-one-source.py)"
python3 -I "$P/tests/test-kit-fixes-256.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "tool fixes: index runs, pid reuse, killed helper lock, archived statistics, synthetic records, cloud guard forms (test-kit-fixes-256.py)"
python3 -I "$P/tests/test-kit-parallel.py" "$P" 2>&1 | tail -3; ok ${PIPESTATUS[0]} "parallel runner: suite parsing, sandbox clean-up after pass / fail / timeout / SIGTERM, result files, --jobs check (test-kit-parallel.py)"
# Every tests/test-kit-*.py file is run above; the manual helpers are listed here (they are no tests).
UNLISTED=""
for f in "$P"/tests/test-kit-*.py; do b="${f##*/}"; case "$b" in test-kit-fixture.py) continue;; esac; grep -qF "$b" "$HERE/test-kit.sh" || UNLISTED="$UNLISTED $b"; done
[ -z "$UNLISTED" ]; ok $? "every tests/test-kit-*.py is run by this suite (manual helper: test-kit-fixture.py; not run:${UNLISTED:- none})"
CHANGED="$(find "$HERE" "$HERE/../session-master-kit" -type f -newer "$T/started" ! -path '*/__pycache__/*' ! -path '*/.state/*' ! -name .DS_Store 2>/dev/null | head -n 5 | tr '\n' ' ')"
[ -z "$CHANGED" ] || echo "WARNING: checkout files changed during this run, failures may come from that: $CHANGED"
[ -z "${RUNNER:-}" ] || wait "$RUNNER" 2>/dev/null
rm -rf "$T"
[ $fail = 0 ] && echo "ALL PASS" || { echo "SOME FAILED"; exit 1; }

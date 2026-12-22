#!/bin/bash
# Line coverage of the kit modules over the kit test suite, including the subprocesses the tests start.
# Uses `coverage` (Coverage.py) when it is found: $SMK_COVERAGE (the binary, or a venv folder holding bin/coverage or
# Scripts/coverage.exe), else `coverage` on PATH. Without it the script prints "coverage not installed" and exits 0.
# SMK_COVERAGE_MISSING=1 adds the uncovered line numbers to the report.
# Usage: tests/coverage.sh [--jobs N] [--min PERCENT] [--modules m1,m2,...] [-- TEST-COMMAND...]   (default test command: tests/run-packs.py --integration)
#        tests/coverage.sh --collect DIR [--jobs N] [-- TEST-COMMAND...]   run the tests under coverage, keep one data file in DIR, no report
#        tests/coverage.sh --report DIR[,DIR...] [--min PERCENT] [--modules m1,m2,...]   report the data collected into the DIRs, run no tests
#   --collect lets the regular packs of a release check measure coverage, so no test runs twice; its exit status is the test command's.
#   --min PERCENT      exit 1 when any module of --modules is below PERCENT (default modules: smk/session,smk/ledger,smk/hooks; a name with a slash is a package folder of the kit, measured over all its files)
#   --modules all      check every top-level module, provider and smk package
# A private interpreter environment starts coverage even under python -I. Each process writes a separate data file.
HERE="$(cd "$(dirname "$0")" && pwd)"
KIT="$(cd "$HERE/.." && pwd)"
MIN=""
MODS="smk/session,smk/ledger,smk/hooks"
CMD=()
JOBS=""
COLLECT=""
REPORT=""
while [ $# -gt 0 ]; do
	case "$1" in
		--jobs) JOBS="${2:-}"; case "$JOBS" in [1-9]|[1-9][0-9]) ;; *) echo "invalid --jobs" >&2; exit 2 ;; esac; shift 2 ;;
		--min) MIN="$2"; shift 2 ;;
		--modules) MODS="$2"; shift 2 ;;
		--collect) COLLECT="${2:-}"; [ -n "$COLLECT" ] || { echo "--collect needs a folder" >&2; exit 2; }; shift 2 ;;
		--report) REPORT="${2:-}"; [ -n "$REPORT" ] || { echo "--report needs a folder list" >&2; exit 2; }; shift 2 ;;
		--) shift; CMD=("$@"); break ;;
		*) echo "usage: coverage.sh [--jobs N] [--min PERCENT] [--modules m1,m2] [--collect DIR | --report DIR[,DIR...]] [-- TEST-COMMAND...]"; exit 2 ;;
	esac
done
if [ -n "$COLLECT" ] && [ -n "$REPORT" ]; then echo "use either --collect or --report" >&2; exit 2; fi
if [ -n "$REPORT" ] && { [ ${#CMD[@]} -gt 0 ] || [ -n "$JOBS" ]; }; then echo "--report runs no tests" >&2; exit 2; fi
if [ -z "$REPORT" ]; then
	python3 -I -B "$HERE/run-packs.py" --coverage-guard "$MODS" "$JOBS" "${CMD[@]}" || exit $?
fi
find_cov() {
	local c="${SMK_COVERAGE:-}"
	if [ -n "$c" ]; then
		if [ -d "$c" ]; then
			for f in "$c/bin/coverage" "$c/Scripts/coverage.exe" "$c/Scripts/coverage"; do [ -x "$f" ] && { echo "$f"; return; }; done
		elif [ -x "$c" ]; then echo "$c"; return; fi
	fi
	command -v coverage 2>/dev/null
}
COV="$(find_cov)"
if [ -z "$COV" ]; then
	echo "coverage not installed (set SMK_COVERAGE to the coverage binary or its venv folder, or put coverage on PATH)"
	[ -z "$COLLECT$REPORT" ] || exit 2	# --collect stands in for a test pack: never pass without running it
	exit 0
fi
PY="$(dirname "$COV")/python3"
[ -x "$PY" ] || PY="$(dirname "$COV")/python"
[ -x "$PY" ] || PY="$(command -v python3)"
SITE="$("$PY" -B -c 'import coverage,os; print(os.path.dirname(os.path.dirname(coverage.__file__)))' 2>/dev/null)"
if [ -z "$SITE" ]; then
	echo "coverage not installed for $PY (import coverage failed)"
	[ -z "$COLLECT$REPORT" ] || exit 2
	exit 0
fi
TMPROOT="${TMPDIR:-/tmp}"
W="$(mktemp -d "${TMPROOT%/}/kitcov-run-XXXXXXXX")" || exit 1
cleanup() { rm -rf "$W"; }
trap cleanup EXIT
cat > "$W/coveragerc" <<RC
[run]
parallel = True
data_file = $W/.coverage
include = */session-master-kit/*.py, */session-master-kit/providers/*.py, */session-master-kit/smk/*/*.py, */session-master-kit/smk/*.py
omit = */tests/*, */examples/*, */__pycache__/*
[paths]
source =
    $KIT/session-master-kit
    */session-master-kit
[report]
skip_empty = True
ignore_errors = True
RC
if [ -n "$REPORT" ]; then
	DATA=()
	IFS=, read -r -a DIRS <<< "$REPORT"
	for d in "${DIRS[@]}"; do
		found=("$d"/.coverage.*)
		[ -e "${found[0]}" ] || { echo "no coverage data in $d" >&2; exit 1; }
		DATA+=("${found[@]}")
	done
	echo "coverage: $COV ($("$COV" --version | head -1)); report of ${#DATA[@]} data files from: $REPORT"
	"$COV" combine --keep --rcfile="$W/coveragerc" "${DATA[@]}" > "$W/combine.log" || { cat "$W/combine.log"; exit 1; }
	rc=0
else
	"$PY" -I -B -m venv --without-pip "$W/python" || exit 1
	BIN="$W/python/bin"
	[ -x "$BIN/python" ] || BIN="$W/python/Scripts"
	PRIVATE="$("$BIN/python" -I -B -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" || exit 1
	PTH="$PRIVATE/smk-coverage.pth"
	printf '%s\n' "$SITE" > "$PTH" || exit 1
	echo "import os; exec('import coverage; coverage.process_startup()') if os.environ.get('COVERAGE_PROCESS_START') else None" >> "$PTH" || exit 1
	if [ ${#CMD[@]} -eq 0 ]; then
		CMD=(python3 -I -X utf8 "$KIT/tests/run-packs.py" --integration)
		[ -z "$JOBS" ] || CMD+=(--jobs "$JOBS")
	elif [ -n "$JOBS" ]; then
		echo "pass --jobs to the custom test command after --" >&2
		exit 2
	fi
	echo "coverage: $COV ($("$COV" --version | head -1)); running: ${CMD[*]}"
	export COVERAGE_PROCESS_START="$W/coveragerc"
	PATH="$BIN:$PATH" "${CMD[@]}"
	rc=$?
	unset COVERAGE_PROCESS_START
	"$COV" combine --rcfile="$W/coveragerc" "$W" > "$W/combine.log" || { cat "$W/combine.log"; exit 1; }
	if [ -n "$COLLECT" ]; then
		mkdir -p "$COLLECT" && cp "$W/.coverage" "$COLLECT/.coverage.${HOSTNAME:-host}.$$" || exit 1
		echo "coverage data kept in $COLLECT"
		exit $rc
	fi
fi
"$COV" report --rcfile="$W/coveragerc" --data-file="$W/.coverage" --sort=cover ${SMK_COVERAGE_MISSING:+--show-missing} || exit 1
"$COV" json --rcfile="$W/coveragerc" --data-file="$W/.coverage" -o "$W/cov.json" >/dev/null || exit 1
if [ -n "$MIN" ]; then
	if [ "$MODS" = all ]; then
		MODS=$("$PY" -I -B -c 'from pathlib import Path
import sys
kit = Path(sys.argv[1])
rows = [p.stem for pattern in ("*.py", "providers/*.py") for p in kit.glob(pattern)]
rows.extend("smk/" + p.name for p in (kit / "smk").iterdir() if p.is_dir() and p.name != "__pycache__")
print(",".join(sorted(set(rows))))' "$KIT/session-master-kit") || exit 1
	fi
	"$PY" -I - "$W/cov.json" "$MIN" "$MODS" <<'PYEOF'
import json, os, sys
data = json.load(open(sys.argv[1]))["files"]
low = []
for mod in sys.argv[3].split(","):
	if "/" in mod:	# a package folder: all its files together
		hit = [v["summary"] for k, v in data.items() if "/session-master-kit/" + mod + "/" in "/" + k.replace(os.sep, "/")]	# keys may be relative
		total = sum(h["num_statements"] for h in hit)
		pct = 100.0 * sum(h["covered_lines"] for h in hit) / total if total else None
	else:
		hit = [v for k, v in data.items() if os.path.basename(k) == mod + ".py"]
		pct = hit[0]["summary"]["percent_covered"] if hit else None
	if pct is None:
		print("%-16s no coverage data" % mod)
		low.append(mod)
		continue
	print("%-16s %5.1f%%" % (mod, pct))
	if pct < float(sys.argv[2]):
		low.append(mod)
if low:
	print("BELOW %s%%: %s" % (sys.argv[2], ", ".join(low)))
	sys.exit(1)
PYEOF
	[ $? -eq 0 ] || exit 1
fi
exit $rc

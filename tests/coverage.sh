#!/bin/bash
# Line coverage of the kit modules over the kit test suite, including the subprocesses the tests start.
# Uses `coverage` (Coverage.py) when it is found: $SMK_COVERAGE (the binary, or a venv folder holding bin/coverage or
# Scripts/coverage.exe), else `coverage` on PATH. Without it the script prints "coverage not installed" and exits 0.
# SMK_COVERAGE_MISSING=1 adds the uncovered line numbers to the report.
# Usage: tests/coverage.sh [--min PERCENT] [--modules m1,m2,...] [-- TEST-COMMAND...]   (default test command: ./tests.sh --integration)
#   --min PERCENT      exit 1 when any module of --modules is below PERCENT (default modules: smk/session,ledger,smk/hooks; a name with a slash is a package folder of the kit, measured over all its files)
# How subprocesses are measured: a temporary `smk-coverage.pth` in the site-packages of the coverage interpreter calls
# coverage.process_startup() (also under `python -I`); the interpreter is put first on PATH as `python3`. The .pth is removed at the end.
HERE="$(cd "$(dirname "$0")" && pwd)"
KIT="$(cd "$HERE/.." && pwd)"
MIN=""
MODS="smk/session,ledger,smk/hooks"
CMD=()
while [ $# -gt 0 ]; do
	case "$1" in
		--min) MIN="$2"; shift 2 ;;
		--modules) MODS="$2"; shift 2 ;;
		--) shift; CMD=("$@"); break ;;
		*) echo "usage: coverage.sh [--min PERCENT] [--modules m1,m2] [-- TEST-COMMAND...]"; exit 2 ;;
	esac
done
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
	exit 0
fi
PY="$(dirname "$COV")/python3"
[ -x "$PY" ] || PY="$(dirname "$COV")/python"
[ -x "$PY" ] || PY="$(command -v python3)"
SITE="$("$PY" -c 'import coverage,site,sys; print([p for p in site.getsitepackages() if p.endswith("site-packages")][0])' 2>/dev/null)"
if [ -z "$SITE" ]; then
	echo "coverage not installed for $PY (import coverage failed)"
	exit 0
fi
TMPROOT="${TMPDIR:-/tmp}"
W="$(mktemp -d "${TMPROOT%/}/kitcov-run-XXXXXXXX")"
PTH="$SITE/smk-coverage.pth"
cleanup() { rm -f "$PTH"; rm -rf "$W"; }
trap cleanup EXIT
mkdir -p "$W/bin"
printf '#!/bin/sh\nexec "%s" "$@"\n' "$PY" > "$W/bin/python3"
chmod +x "$W/bin/python3"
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
echo "import os; exec('import coverage; coverage.process_startup()') if os.environ.get('COVERAGE_PROCESS_START') else None" > "$PTH"
[ ${#CMD[@]} -gt 0 ] || CMD=("$KIT/tests.sh" --integration)
echo "coverage: $COV ($("$COV" --version | head -1)); running: ${CMD[*]}"
export COVERAGE_PROCESS_START="$W/coveragerc"
PATH="$W/bin:$PATH" "${CMD[@]}"
rc=$?
unset COVERAGE_PROCESS_START
"$COV" combine --rcfile="$W/coveragerc" --keep >/dev/null 2>&1 || "$COV" combine --rcfile="$W/coveragerc" >/dev/null 2>&1
"$COV" report --rcfile="$W/coveragerc" --data-file="$W/.coverage" --sort=cover ${SMK_COVERAGE_MISSING:+--show-missing} | tee "$W/report.txt"
"$COV" json --rcfile="$W/coveragerc" --data-file="$W/.coverage" -o "$W/cov.json" >/dev/null 2>&1
if [ -n "$MIN" ]; then
	"$PY" -I - "$W/cov.json" "$MIN" "$MODS" <<'PYEOF'
import json, os, sys
data = json.load(open(sys.argv[1]))["files"]
low = []
for mod in sys.argv[3].split(","):
	if "/" in mod:	# a package folder: all its files together
		hit = [v["summary"] for k, v in data.items() if "/session-master-kit/" + mod + "/" in "/" + k.replace(os.sep, "/")]	# keys may be relative
		total = sum(h["num_statements"] for h in hit)
		pct = 100.0 * sum(h["covered_lines"] for h in hit) / total if total else 0.0
	else:
		hit = [v for k, v in data.items() if os.path.basename(k) == mod + ".py"]
		pct = hit[0]["summary"]["percent_covered"] if hit else 0.0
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

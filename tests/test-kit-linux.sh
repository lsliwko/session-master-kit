#!/bin/bash
# Runs test-kit.sh (+ test-kit-windows.py --mock) on Linux in Docker: python:3.12-slim WITHOUT procps (no `ps`: /proc path),
# python:3.12-slim WITH procps (only the test files of tests/procps-files.txt: the process-table tests), and python:3.8-slim (oldest supported Python).
# Usage: tests/test-kit-linux.sh [KIT_FOLDER]   (needs Docker running; images are pulled on first use)
HERE="$(cd "$(dirname "$0")" && pwd)"
KIT="${1:-$(cd "$HERE/.." && pwd)}"
rc=0
run() { # IMAGE LABEL PRE-COMMAND
	echo "=== $2 ($1)"
	docker run --rm --name "session-master-kit-tests-$(printf %s "$2" | tr -c 'a-zA-Z0-9' '-')-$$" --platform linux/amd64 -v "$KIT:/kit:ro" "$1" bash -c "sleep 3000 & sleep 3000 & $3 bash /kit/tests/test-kit.sh /kit > /tmp/out.txt 2>&1; r=\$?; grep -v '^PASS' /tmp/out.txt; echo \"ps present: \$(command -v ps || echo no)\"; python3 --version; exit \$r" | tail -15
	[ "${PIPESTATUS[0]}" = 0 ] || rc=1
}
run python:3.12-slim "no procps" ""
run python:3.12-slim "with procps" "apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq procps >/dev/null 2>&1; export TEST_KIT_ONLY_FILE=/kit/tests/procps-files.txt;"
run python:3.8-slim "python 3.8" ""
exit $rc

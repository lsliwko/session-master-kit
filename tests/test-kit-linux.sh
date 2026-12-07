#!/bin/bash
# Runs test-kit.sh (+ test-kit-windows.py --mock) on Linux in Docker: python:3.12-slim WITHOUT procps (no `ps`: /proc path),
# python:3.12-slim WITH procps, and python:3.8-slim (oldest supported Python).
# Usage: tests/test-kit-linux.sh [KIT_FOLDER]   (needs Docker running; images are pulled on first use)
HERE="$(cd "$(dirname "$0")" && pwd)"
KIT="${1:-$(cd "$HERE/.." && pwd)}"
rc=0
run() { # IMAGE LABEL PRE-COMMAND
	echo "=== $2 ($1)"
	docker run --rm --platform linux/amd64 -v "$KIT:/kit:ro" -v "$HERE:/t:ro" "$1" bash -c "$3 bash /t/test-kit.sh /kit 2>&1 | grep -v '^PASS'; echo \"ps present: \$(command -v ps || echo no)\"; python3 --version" | tail -15
	[ "${PIPESTATUS[0]}" = 0 ] || rc=1
}
run python:3.12-slim "no procps" ""
run python:3.12-slim "with procps" "apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq procps >/dev/null 2>&1;"
run python:3.8-slim "python 3.8" ""
exit $rc

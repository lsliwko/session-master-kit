#!/bin/sh
# Run smoke and default, --smoke only, or --integration for all three.
if command -v python3 >/dev/null 2>&1; then py=python3; else py=python; fi
case $0 in */*) here=${0%/*} ;; *) here=. ;; esac
exec "$py" -I -X utf8 "$here/tests/run-packs.py" "$@"

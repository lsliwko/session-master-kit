#!/usr/bin/env bash
# List the current (open) tasks of a project (wraps `master.py t-list`); --all adds the closed ones.
# Usage: tasks-list.sh [--dir PROJECT] [--project LABEL] [--all] [--full | --flat] [--paused] [--only-provider PROVIDER]
#   PROJECT = folder the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory).
# Run it from this kit checkout; implementation: session-master-kit/kit_cli.py.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if command -v python3 >/dev/null 2>&1; then PY=python3; elif command -v python >/dev/null 2>&1; then PY=python; else echo "python 3 not found" >&2; exit 127; fi
exec "$PY" -I "$HERE/session-master-kit/kit_cli.py" tasks-list "$@"

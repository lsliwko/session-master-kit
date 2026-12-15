#!/usr/bin/env bash
# Update a project's kit from the newest GitHub archive (no git; --no-pull: from this checkout), then master.py install PROJECT (project configuration kept).
# Usage: update.sh [--dir PROJECT] [--no-pull] [--dry-run]
#   PROJECT = folder the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory).
# Run it from this kit checkout; implementation: session-master-kit/kit_cli.py.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if command -v python3 >/dev/null 2>&1; then PY=python3; elif command -v python >/dev/null 2>&1; then PY=python; else echo "python 3 not found" >&2; exit 127; fi
exec "$PY" -I "$HERE/session-master-kit/kit_cli.py" update "$@"

#!/usr/bin/env bash
# Start the SMK server of a project (dashboard + API, the one writer of the ledger) and print its address.
# Already running: prints the address and pid, exit 0. Every attempt writes a start log (<state folder>/server-start/).
# Usage: smk-server.sh [--dir PROJECT] [--port N] [--stop [--all] | --status]
#   PROJECT = folder the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory).
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$HERE/kit_cli.py" ] || HERE="$HERE/session-master-kit"
PY=""
for c in python3.14 python3.13 python3.12 python3 python; do
	if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then echo "SMK server did not start: no Python 3.12 or newer found. Install Python 3.12+ and run again." >&2; exit 127; fi
exec "$PY" -I "$HERE/kit_cli.py" server "$@"

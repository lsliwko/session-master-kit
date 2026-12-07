#!/bin/sh
# Thin wrapper (v9): the checker is session-procs.py (macOS, Linux, Windows). Usage: session-procs.sh SESSION_PID [JOB ...]
exec python3 -I "$(dirname "$0")/session-procs.py" "$@"

#!/bin/sh
# Hook launcher of the kit: the hook settings of every host run `sh "<kit>/hook.sh" NAME` (NAME: see smk/hooks/served.py).
# Sends the hook input and this environment to the SMK server with curl: 3 tries with the same request id, at most ~5 s.
# `env -0` ends every variable with a zero byte, so a value of several lines stays one value; the server refuses a call without it.
# The server key is read from the curl config file of the state folder (owner-only), never from the command line.
# No curl, no server or no answer: hook_client.py (starts the server, runs guards here, keeps the records of the other hooks
# in the waiting folder). Errors of other hooks never fail the host. The safety checks (git and write protection) refuse the call
# (exit 2) when they cannot run. Way out when the kit is broken: INSTRUCTIONS.md, "When a safety check cannot run".
N=$1
case "$N" in hook|write-gate|codex-patch) G=1 ;; *) G= ;; esac	# the safety checks (smk/session/hook_calls.py)
finish() {	# $1 = the exit code of the hook
	[ -n "$G" ] && [ "$1" != 0 ] || exit "$1"
	W="the safety check '$N' refused the call or could not run (exit code $1). If the kit is broken, the user removes this hook from the hook settings of the host."
	if grep -q '"toolCall"' "$T" 2>/dev/null; then	# Antigravity ignores a failed hook: only an answer refuses the call
		echo "{\"decision\":\"deny\",\"reason\":\"BLOCKED: the safety check could not run. If the kit is broken, the user removes this hook from the hook settings.\"}"
		exit 0
	fi
	[ "$1" = 2 ] || echo "BLOCKED: $W" >&2
	exit 2
}
case "$0" in */*) K=${0%/*} ;; *) K=. ;; esac	# no subshells or extra programs: every process start costs time
umask 077
set -C	# the temp files are new files of this user: an existing name (another user's link) is never written through
D="$K/../.smk"	# the project's temporary folder, when the kit has made it; builtins only
if [ -d "$D/tmp" ] && [ -w "$D/tmp" ] && [ -s "$D/.gitignore" ] && [ ! -L "$D" ] && [ ! -L "$D/tmp" ]; then D="$D/tmp"; else D=${TMPDIR:-/tmp}; fi
T="$D/smk-hook.$$"
trap '[ "$T" = - ] || rm -f "$T" "$T.h" "$T.o"' EXIT
trap 'finish 1' HUP INT TERM
if ! cat > "$T" 2>/dev/null; then
	T=$(mktemp "${TMPDIR:-/tmp}/smk-hook.XXXXXX" 2>/dev/null) || T=-	# no temp file (disk full): the Python client reads the input itself
	[ "$T" = - ] || cat >| "$T"
fi
set +C
I="h$$x${RANDOM:-0}x${RANDOM:-0}"	# request id: pid and two random numbers (the server pairs it with a hash of the body)
if [ -n "${SESSION_MASTER_DIR:-}" ]; then
	C="$SESSION_MASTER_DIR/server.curl"
else	# kit_loader.side_folder(): the real path of the kit folder with "+" for "/"; a path with a "+" goes to the Python client
	O=$PWD C=
	if CDPATH= cd -P "$K" >/dev/null 2>&1; then	# with CDPATH cd takes another folder and prints it
		R=${PWD#/} S=
		cd "$O" >/dev/null 2>&1 || R=+
		case "$R" in *+*) ;; *)
			while :; do case "$R" in */*) S="$S${R%%/*}+" R=${R#*/} ;; *) break ;; esac; done
			C="${SESSION_MASTER_STATE_ROOT:-$HOME/.cache/claude-master}/machine/files/$S$R/server.curl" ;;
		esac
	fi
fi
Z=
[ ! -e "$K/../.smk/noservices" ] && [ ! -e "$K/../.smk/noservices.resuming" ] && [ -r "$C" ] && read -r _ _ Z < "$C"	# first line: "# pid N" of the server (a killed server leaves this file behind)
A=$$ W=
if [ -r "/proc/$$/winpid" ]; then	# Git Bash, Cygwin: the server and the hooks see Windows pids
	read -r A < "/proc/$$/winpid"
	W=1
fi
if [ -n "$Z" ] && [ "$T" != - ] && { [ -n "$W" ] || kill -0 "$Z" 2>/dev/null; } && command -v curl >/dev/null 2>&1; then
	{ cat "$T"; printf '\036'; env -0 2>/dev/null; } | curl -sS -K "$C" -H "X-SMK-Hook-Name: $N" -H "X-SMK-Id: $I" -H "X-SMK-Pid: $A" \
		-H "Content-Type: application/octet-stream" --data-binary @- -D "$T.h" -o "$T.o" \
		--retry 2 --retry-connrefused --retry-delay 1 --connect-timeout 1 --max-time 4.5 --retry-max-time 4 2>/dev/null
	E=$?
	R=; O=0; X=0
	if [ "$E" = 0 ]; then
		while IFS= read -r L; do	# X-SMK-Rc comes only with an answer of the hook (HTTP 200)
			case "$L" in [Xx]-[Ss][Mm][Kk]-[Rr][Cc]:*) R=${L#*: } ;; [Xx]-[Ss][Mm][Kk]-[Oo][Uu][Tt]-[Bb][Yy][Tt][Ee][Ss]:*) O=${L#*: } ;;
				[Xx]-[Ss][Mm][Kk]-[Ee][Rr][Rr]-[Bb][Yy][Tt][Ee][Ss]:*) X=${L#*: } ;; esac
		done < "$T.h"
	fi
	R=${R%%[!0-9]*}; O=${O%%[!0-9]*}; X=${X%%[!0-9]*}	# drop the CR of the header lines
	if [ -n "$R" ]; then
		if [ "${X:-0}" -gt 0 ]; then
			[ "${O:-0}" -gt 0 ] && head -c "$O" "$T.o"
			tail -c +"$((${O:-0} + 1))" "$T.o" >&2
		elif [ "${O:-0}" -gt 0 ]; then
			cat "$T.o"
		fi
		finish "$R"
	fi
	# the server took the whole budget (or, on Windows, curl waited for a dead port): the client only asks once more (same id)
	{ [ "$E" = 28 ] || [ -n "$W" ]; } && export SMK_HOOK_BUDGET=1
fi
for P in python3.14 python3.13 python3.12 python3 python; do
	if command -v "$P" >/dev/null 2>&1 && "$P" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
		"$P" -I "$K/hook_client.py" "$N" "$I" "$T"
		E=$?
		if [ "$E" != 0 ] && [ ! -f "$K/hook_client.py" ]; then	# Python's own exit code for a missing file is 2, without a reason
			[ -z "$G" ] || finish 127
			exit 0
		fi
		finish "$E"
	fi
done
echo "SMK hooks: no Python 3.12 or newer found; hook $N did not run" >&2
[ -z "$G" ] || finish 127
exit 0

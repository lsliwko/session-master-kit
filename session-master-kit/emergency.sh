#!/bin/sh
# Set the latch even when Python and the rest of the installation cannot start.
set -u
umask 077
case $# in
	0) printf '%s\n' 'stop   suspend services and work' 'check  inspect recovery blockers' 'resume restore idle services after a green check'; exit 0 ;;
	1) ;;
	*) exit 2 ;;
esac
case $1 in stop|check|resume) ;; *) echo 'usage: emergency.sh [stop|check|resume]' >&2; exit 2 ;; esac
case $0 in /*) script=$0 ;; *) script=$PWD/$0 ;; esac
[ ! -L "$script" ] || { echo 'Run the installed script directly.' >&2; exit 1; }
kit=$(CDPATH= cd -P "${script%/*}" && pwd -P) || exit 1
home=${kit%/*}
mark=$home/.smk/noservices
if [ "$1" = stop ]; then
	if [ -L "$home/.smk" ] || [ -L "$mark" ] || { [ ! -d "$home/.smk" ] && ! mkdir "$home/.smk"; }; then
		echo 'Cannot set the marker safely.' >&2; exit 1
	fi
	if [ -f "$mark" ]; then PATH=/usr/bin:/bin touch -h "$mark" || [ ! -e "$mark" ] || exit 1; fi
	if [ ! -e "$mark" ]; then (set -C; : > "$mark") 2>/dev/null || :; fi
	[ -f "$mark" ] && [ ! -L "$mark" ] || { echo 'Cannot confirm marker.' >&2; exit 1; }
	echo 'marker set, stop not yet confirmed'
fi
[ -f "$kit/master.py" ] && command -v python3 >/dev/null 2>&1 || {
	echo 'Python 3.12+ and the installed kit are needed for confirmation, check and resume.' >&2; exit 1
}
SESSION_MASTER_PROJECT_DIR="$home" exec python3 -I "$kit/master.py" emergency "$1"

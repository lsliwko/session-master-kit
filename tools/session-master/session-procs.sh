#!/bin/zsh
# List work processes left by a Claude session before closing it (INSTRUCTIONS.md of the session-master kit).
# Usage: tools/session-procs.sh SESSION_PID [JOB ...]
#   SESSION_PID = the old session's `claude` process (its cross-session socket is /tmp/cc-socks/<PID>.sock).
#   JOB = agent job names (status file names, e.g. board-paint-village-20261201); also finds DETACHED processes
#         (parent 1) whose command line or environment mentions <JOB> (any env/command mention).
# Prints descendants of the session (minus its own MCP servers) and orphaned project work processes. Exit 0 = nothing left.
setopt null_glob
pid=$1; shift
[[ -z $pid ]] && { echo "usage: $0 SESSION_PID [JOB ...]"; exit 2; }
found=0
if ps -p $pid >/dev/null; then
	# descendants, breadth-first
	typeset -a queue all
	queue=($pid)
	while (( ${#queue} )); do
		p=${queue[1]}; shift queue
		for c in $(ps -axo pid=,ppid= | awk -v p=$p '$2==p {print $1}'); do
			queue+=($c); all+=($c)
		done
	done
	# skip this checker's own process chain (a session checking itself: its Bash shell is a child too)
	typeset -A mine
	a=$$
	while (( a > 1 )); do mine[$a]=1; a=$(ps -o ppid= -p $a | tr -d ' '); [[ -z $a ]] && break; done
	for c in $all; do
		[[ -n ${mine[$c]} ]] && continue
		cmd=$(ps -o command= -p $c 2>/dev/null) || continue
		[[ $cmd == *mcp* ]] && continue   # the session's own MCP servers
		echo "CHILD  $c  $(ps -o etime= -p $c | tr -d ' ')  ${cmd[1,160]}"; found=1
	done
else
	echo "session process $pid is gone"
fi
# detached work (parent 1): project java/python/node/caffeinate/curl processes; match job names when given
ps -axo pid=,ppid=,command= | awk '$2==1' | while read -r p pp cmd; do
	[[ $cmd == *java* || $cmd == *python* || $cmd == *caffeinate* || $cmd == *curl* || $cmd == *nohup* || $cmd == *.sh* || $cmd == *node* ]] || continue
	envcmd=$(ps eww -o command= -p $p 2>/dev/null)
	if (( $# )); then
		hit=0; for j in "$@"; do [[ $envcmd == *$j* ]] && hit=1; done
		(( hit )) || continue
	else
		[[ $envcmd == *${CLAUDE_PROJECT_DIR:-$PWD}* ]] || continue
	fi
	echo "DETACHED  $p  ${cmd[1,160]}"; found=1
done
(( found )) && exit 1
echo "no work processes left"
exit 0

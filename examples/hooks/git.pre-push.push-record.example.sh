#!/bin/sh
# Example git pre-push hook (copy to .git/hooks/pre-push, make it executable): refuse a push over the daily limit and
# record the pushed commit in the ledger. Runs from the repository that holds session-master-kit/. Adjust MASTER if needed.
MASTER="python3 -I session-master-kit/master.py"
$MASTER push-check || { echo "daily push limit reached" >&2; exit 1; }
# Record the commit being pushed (the hook gets "local_ref local_sha remote_ref remote_sha" lines on stdin).
while read -r local_ref local_sha remote_ref remote_sha; do
	[ "$local_sha" = "0000000000000000000000000000000000000000" ] && continue
	$MASTER push-record "$local_sha" || true
done
exit 0

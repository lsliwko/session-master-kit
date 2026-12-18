"""One detached controller per worker. Only the target runner manages the command group."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

if __name__ == "__main__":
	sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from smk.base import platform_compat as PC
from smk.workers import records, runner


def transport(spec):
	"""Construct a fixed target invocation. Worker arguments travel as JSON, never as shell source."""
	if spec["transport"] == "local":
		return [sys.executable, "-I", "-B", runner.__file__]
	target = ["python3", "-I", "-B", spec["runner"]]
	if spec["transport"] == "ssh":
		alias = spec.get("alias")
		if not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", alias):
			raise ValueError("expected a configured ssh alias")
		return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", alias, shlex.join(target)]
	if spec["transport"] == "container":
		prefix = spec.get("container")
		if isinstance(prefix, list) and prefix and all(isinstance(s, str) and s for s in prefix):
			return prefix + target
		raise ValueError("expected container entry argv")
	raise ValueError("unknown transport")


def send(proc, data):
	"""Flush one JSON frame to the target."""
	proc.stdin.write((json.dumps(data) + "\n").encode("ascii"))
	proc.stdin.flush()


def update(store, wid, **fields):
	"""Merge an observation with any concurrent request, retaining the original agent and device."""
	with store.guard():
		row = store.read(wid)
		row.pop("request", None)
		row.update(heartbeat=time.time(), **fields)
		store.save(row)
		return row


def supervise(master, store, wid, proc, request):
	"""Alternate commands and observations. The target's monotonic lease bounds a broken connection."""
	lines = runner.messages(proc.stdout)
	send(proc, request)
	next_check = 0
	while True:
		row = store.read(wid)
		action = row["want"]
		if action == "run" and row["device"] in store.holds():
			action = "pause"
		now = time.monotonic()
		if now >= next_check:
			entry = records.owners(master).get((row["job"], row["run_id"]))
			if not records.owner_alive(master, entry):
				action = "stop"
				update(store, wid, reason="agent ended")
			next_check = now + 3
		if action == "run" and row["state"] in ("paused", "frozen") and not row["note"]:
			update(store, wid, state="continuing")
		try:
			send(proc, action)
		except BrokenPipeError:
			# A freeze deadline can close stdin between frames. Drain the terminal receipt.
			pass
		reply = runner.receive(lines)
		fields = {k: reply[k] for k in ("state", "note", "pid", "lstart", "last_line", "checkpoint", "frozen_until")}
		fields["observed"] = row.get("revision", 0)
		if "rc" in reply:
			fields["rc"] = reply["rc"]
		if row["transport"] != "local":
			fields["remote_pid"] = fields.pop("pid")
		if (reply["state"] in runner.TERMINAL or time.time() - row["heartbeat"] >= 5 or
		    any(row.get(k) != fields[k] for k in ("state", "note", "observed"))):
			update(store, wid, **fields)
		if reply["state"] in runner.TERMINAL:
			return
		time.sleep(0.25)


def run(master, wid):
	"""Claim the one-shot request before connecting, including for a local target."""
	store = records.Records(master)
	with store.guard():
		row = store.read(wid)
		if "request" not in row or row["state"] != "starting":
			return
		argv, request = row.pop("request")
		row.update(controller_pid=os.getpid(), controller_start=master.proc_start_time(os.getpid()))
		store.save(row)
	try:
		proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
		try:
			PC.lower_priority()  # The target applies the configured increment once to each command.
			supervise(master, store, wid, proc, request)
		finally:
			try:
				proc.stdin.close()
			except OSError:
				pass
			try:
				proc.wait(timeout=runner.LEASE + 2)
			except subprocess.TimeoutExpired:
				proc.kill()
				proc.wait()
			proc.stdout.close()
	except Exception as ex:
		update(store, wid, state="failed", note=str(ex) or type(ex).__name__)


if __name__ == "__main__":
	import master
	run(master, sys.argv[1])

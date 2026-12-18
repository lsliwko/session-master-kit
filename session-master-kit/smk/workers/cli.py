"""Command boundary for test workers."""
import argparse
from datetime import datetime
import json
import math
import os
import posixpath
import sys
import time

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.workers import controller, records, runner


def settings(device):
	"""Validate all execution settings before reserving a slot or launching a transport."""
	spec = dict(transport="local", max_workers=1, max_load=0, priority=20, lock_path=".smk-workers/slot",
	            pause_timeout=5, freeze_seconds=300)
	spec.update(device)
	for key, high in (("max_workers", 1024), ("priority", 20), ("pause_timeout", 300), ("freeze_seconds", 300)):
		if type(spec[key]) is not int or not 1 <= spec[key] <= high:
			raise ValueError("%s must be an integer from 1 to %d" % (key, high))
	limit = spec["max_load"]
	if type(limit) not in (int, float) or not math.isfinite(limit) or limit < 0:
		raise ValueError("invalid max_load")
	if spec["transport"] == "local":
		spec.setdefault("work_root", os.getcwd())
	for key in ("work_root", "lock_path"):
		if not isinstance(spec.get(key), str) or not spec[key]:
			raise ValueError("expected %s" % key)
	if spec["transport"] == "local":
		spec["work_root"] = os.path.abspath(os.path.expanduser(spec["work_root"]))
	else:
		spec.setdefault("runner", posixpath.join(spec["work_root"], "session-master-kit/smk/workers/runner.py"))
		if not isinstance(spec["runner"], str) or not spec["runner"]:
			raise ValueError("expected target runner path")
	return spec


def start(master, store, opts, command):
	"""Bind to the current attempt and remove the command from the record when the controller claims it."""
	job = opts.job or os.environ.get("SMK_AGENT_JOB")
	run = os.environ.get("SMK_AGENT_RUN")
	entry = next((e for (name, rid), e in records.owners(master).items() if name == job and (not run or rid == run)), None)
	if not records.owner_alive(master, entry) or not entry.get("run_id"):
		raise ValueError("a current agent is required, supply --job JOB or launch via agent-run")
	tasks = entry.get("tasks") or []
	task = opts.task if opts.task is not None else tasks[0] if len(tasks) == 1 else None
	if task is not None and (task < 1 or (tasks and task not in tasks)):
		raise ValueError("expected a positive task number linked to this job")
	spec = settings(allowed(master, opts.device))
	argv = controller.transport(spec)
	wid = os.urandom(8).hex()
	request = {k: spec[k] for k in ("work_root", "lock_path", "max_workers", "max_load", "priority", "pause_timeout", "freeze_seconds")}
	request.update(id=wid, command=command, checkpoint_cmd=PC.split_command(opts.checkpoint_cmd),
	               resume=PC.split_command(opts.continue_cmd))
	row = dict(id=wid, job=job, run_id=entry["run_id"], task=task, label=opts.label or "", device=opts.device,
	           transport=spec["transport"], host=spec.get("alias") if spec["transport"] == "ssh" else opts.device,
	           heartbeat=time.time(), state="starting", pid=None, lstart=None, checkpoint=None, last_line="",
	           note="", want="run", request=[argv, request], pause_timeout=spec["pause_timeout"])
	store.reserve(row, spec["max_workers"])
	try:
		PC.spawn_detached([sys.executable, "-I", "-B", controller.__file__, wid], str(store.root / (wid + ".log")))
	except Exception:
		controller.update(store, wid, state="failed", note="controller launch failed")
		raise
	print(wid, flush=True)
	wait(store, wid, "start", time.monotonic() + runner.LEASE + 3)


def allowed(master, name):
	"""Require explicit execution permission for this device."""
	spec = records.devices(master).get(name)
	if not spec:
		raise ValueError("device not allowed: " + name)
	return spec


def wait(store, wid, action, deadline):
	"""Do not report success until the target has confirmed the requested state."""
	accepted = {"pause": ("paused", "frozen"), "freeze": ("frozen",), "run": ("running",),
	            "stop": ("stopped",), "start": ("running", "pausing", "paused", "frozen", "done")}
	while True:
		row = store.read(wid)
		state = row["state"]
		current = row.get("revision", 0) == row.get("observed", 0)
		if current and state in accepted[action]:
			return row
		if state in runner.TERMINAL or (current and row["note"]) or time.monotonic() >= deadline:
			raise ValueError("%s %s: %s" % (wid, state, row["note"] or "request not confirmed"))
		time.sleep(0.1)


def expiry(text):
	"""Parse an optional future epoch or ISO timestamp."""
	if not text:
		return None
	try:
		until = float(text)
	except ValueError:
		until = datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
	if not math.isfinite(until) or until <= time.time():
		raise ValueError("--until requires a future timestamp")
	return until


def command(master, args):
	"""Keep arguments after the delimiter byte-for-byte as argv."""
	parser = argparse.ArgumentParser(prog="master.py worker", allow_abbrev=False)
	sub = parser.add_subparsers(dest="verb", required=True)
	p = sub.add_parser("start", allow_abbrev=False)
	p.add_argument("--device", required=True)
	p.add_argument("--job")
	p.add_argument("--task", type=int)
	for option in ("--label", "--checkpoint-cmd", "--continue-cmd"):
		p.add_argument(option, default="")
	for verb in ("list", "status"):
		sub.add_parser(verb).add_argument("id", nargs="?")
	for verb in ("pause", "continue", "freeze", "thaw", "stop"):
		sub.add_parser(verb).add_argument("id")
	p = sub.add_parser("pause-device")
	p.add_argument("device")
	p.add_argument("--reason", default="")
	p.add_argument("--until")
	sub.add_parser("continue-device").add_argument("device")
	child = []
	if args[:1] == ["start"] and "--" in args:
		i = args.index("--")
		args, child = args[:i], args[i + 1:]
	opts = parser.parse_args(args)
	store = records.Records(master)
	try:
		if opts.verb == "start":
			if not child or not child[0]:
				raise ValueError("start requires -- COMMAND ...")
			return start(master, store, opts, child)
		if opts.verb in ("status", "list"):
			rows = [store.read(opts.id)] if opts.id else store.rows()
			for row in rows:
				row.pop("request", None)
			print(json.dumps(rows[0] if opts.id else dict(workers=rows, holds=store.holds())))
			return
		if opts.verb.endswith("-device"):
			allowed(master, opts.device)
			hold = dict(reason=opts.reason, until=expiry(opts.until)) if opts.verb == "pause-device" else None
			rows = store.device(opts.device, hold)
			requests = [(row, "pause" if hold and row["want"] != "stop" else row["want"]) for row in rows]
		else:
			action = "run" if opts.verb in ("continue", "thaw") else opts.verb
			requests = [(store.control(opts.id, action), action)]
		now = time.monotonic()
		for row, action in requests:
			result = wait(store, row["id"], action, now + row["pause_timeout"] + runner.LEASE)
			print(result["id"], result["state"])
	except (OSError, ValueError, OverflowError) as ex:
		raise KitError("worker: " + str(ex)) from ex

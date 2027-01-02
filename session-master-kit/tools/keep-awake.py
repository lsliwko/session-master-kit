#!/usr/bin/env python3
"""Keep the computer awake for long runs.

keep-awake.py HOURS     keep it awake for HOURS (0.5 = 30 minutes); replaces the run this tool started before
keep-awake.py stop      end the run this tool started
keep-awake.py status    is it running, and until when (also without an argument)
Uses caffeinate (macOS), systemd-inhibit (Linux) or Python with ctypes (Windows); without one: a SKIP line. The program runs detached and
ends by itself. Only the process that this tool started is ever ended."""
import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.dirname(KIT)



def kit():
	"""(process helpers, the record file of this tool)."""
	sys.dont_write_bytecode = True
	if KIT not in sys.path:
		sys.path.insert(0, KIT)
	from smk.base import platform_compat as PC
	import kit_loader
	kit_loader.install()
	kit_loader.providers(KIT)
	from smk.providers import environment  # noqa: F401  (names the hosts' folder variables)
	from smk.project import config, folders
	return PC, os.path.join(folders.state_dir(PROJECT, config.load_config(PROJECT, KIT)), "keep-awake.json")


def command(seconds):
	"""The command of this system that blocks sleep for SECONDS, None without one."""
	sys.dont_write_bytecode = True
	if KIT not in sys.path:
		sys.path.insert(0, KIT)
	from smk.base import platform_compat
	return platform_compat.system_awake_argv(seconds)


def running(PC, record):
	"""The record of the run that is still alive, else None. The start time tells a reused process id apart."""
	try:
		with open(record, encoding="utf-8") as f:
			r = json.load(f)
		pid, start = int(r["pid"]), r["start"]
	except (OSError, ValueError, KeyError, TypeError):
		return None
	if not start or PC.lock_process_start(pid) != start or PC.pid_zombie(pid):
		return None
	return r


def stop(PC, record):
	"""End the recorded run -> True when there was one."""
	r = running(PC, record)
	if r:
		try:
			PC.end_group(r["pid"])	# also the sleep below systemd-inhibit
		except OSError:
			pass
	try:
		os.remove(record)
	except OSError:
		pass
	return bool(r)


def status(PC, record):
	"""Print the state."""
	r = running(PC, record)
	if not r:
		print("keep-awake: not running")
		return 0
	left = max(0, int(r["until"] - time.time()))
	print("keep-awake: running (pid %d), %dh %dm left, ends %s" % (
		r["pid"], left // 3600, left % 3600 // 60, time.strftime("%H:%M", time.localtime(r["until"]))))
	return 0


def start(PC, record, seconds):
	"""Start a detached run for SECONDS."""
	argv = command(seconds)
	from smk.base import state_files, suspension
	def held():
		status, rows, _ = state_files.load_json(os.path.join(os.path.dirname(record), "services.json"), dict)
		rec = (rows or {}).get("keep-awake", {})
		return status not in ("ok", "missing") or not isinstance(rec, dict) or rec.get("stop_v", 1) != 1 or rec.get("stopped")
	if suspension.active() or held():
		print(suspension.ERROR if suspension.active() else "keep-awake stopped on purpose", file=sys.stderr)
		return 1
	if argv and argv[-2:-1] == ["sleep"]:	# systemd-inhibit needs a child that observes the stop marker
		argv = argv[:-2] + [sys.executable, "-I", "-c", "import time;time.sleep(%d)" % seconds]
	argv = suspension.awake_command(seconds, argv)
	if not argv:
		print("SKIP: no caffeinate or systemd-inhibit on this system")
		return 0
	stop(PC, record)
	if suspension.active() or held():
		return 1
	child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **PC.detach_kwargs())
	try:
		code = child.wait(timeout=0.5)
	except subprocess.TimeoutExpired:
		code = None
	if code:
		print("SKIP: %s ended at once (exit %d): sleep cannot be blocked here" % (os.path.basename(argv[0]), code))
		return 0
	os.makedirs(os.path.dirname(record), exist_ok=True)
	with open(record, "w", encoding="utf-8") as f:
		json.dump({"pid": child.pid, "start": PC.lock_process_start(child.pid), "until": time.time() + seconds}, f)
	if suspension.active() or held():
		stop(PC, record)
		return 1
	return status(PC, record)


def main():
	"""Start, stop or show."""
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("what", nargs="?", default="status", help="HOURS, stop or status")
	o = ap.parse_args()
	seconds = 0
	if o.what not in ("stop", "status"):
		try:
			hours = float(o.what)
		except ValueError:
			hours = 0
		if not (math.isfinite(hours) and 0 < hours <= 168):
			ap.error("HOURS is a number above 0 and at most 168, or: stop, status")
		seconds = max(1, int(hours * 3600))
	PC, record = kit()
	if o.what == "status":
		return status(PC, record)
	if o.what == "stop":
		print("keep-awake: stopped" if stop(PC, record) else "keep-awake: was not running")
		return 0
	from smk.base import suspension
	from smk.base.errors import KitError
	try:
		suspension.manual_start(os.path.dirname(record), "keep-awake")
	except KitError as ex:
		print(ex, file=sys.stderr)
		return 1
	return start(PC, record, seconds)


if __name__ == "__main__":
	sys.exit(main())

"""Operator controls. The native stop records remain authoritative for built-in services."""
import os
import subprocess
import sys
import time
from pathlib import Path

from smk.base import identity, suspension
from smk.base import platform_compat as PC
from smk.cli import emergency_jobs as jobs
from smk.dashboard import service as dashboard
from smk.jobqueue import store
from smk.session import home, keepawake, listener, master_lock, processes, services

LOOP = Path(home.STATE, "plugins", "task_progress")
PAUSE = LOOP / "task-loop-pause.json"


def row(path):
	"""Absent is different from unreadable, partial or malformed."""
	status, data, why = PC.state_files().load_json(str(path), dict)
	if status == "missing":
		return {}
	if status != "ok":
		raise OSError("%s: %s (%s)" % (path, status, why))
	return data


def records():
	"""Never replace a damaged service inventory to make a stop look successful."""
	data = row(services._record_path())
	for name, item in data.items():
		if (not isinstance(item, dict) or item.get("stop_v", 1) != 1 or type(item.get("stopped", False)) is not bool
		        or item.get("pid") is not None and (type(item["pid"]) is not int or item["pid"] <= 1)):
			raise OSError("invalid services.json entry " + name)
	return data


def all_services():
	"""Do not swallow discovery errors when making a safety decision."""
	from smk.cli import master_entry
	found = {svc.name: svc for svc in [*services.BUILTIN, *master_entry._services()]}
	for name in ("listener", "keep-awake"):
		found[name] = None
	return found


def source(name):
	"""The service's own record, independent of the display cache."""
	return {"listener": Path(home.STATE, listener.FILE), "task-loop": LOOP / "task-loop.pid.json",
	        "queue": Path(store.location(), "service.json"), "keep-awake": Path(keepawake.CAFFEINE),
	        "standalone-awake": Path(home.STATE, "keep-awake.json"),
	        "index-watch": Path(home.STATE, "rag-index-watch.json")}.get(name)


def inspect(name, svc):
	"""Return a checked state and the original evidence. A stale record never proves a new pid belongs to us."""
	path = source(name)
	rec = row(path) if path else {}
	if name in ("listener", "task-loop", "keep-awake", "standalone-awake", "queue"):
		pid = rec.get("pid")
		if name == "queue" and rec.get("project") and rec["project"] != home.PROJECT:
			return "foreign", rec
		state = jobs.state(pid, rec.get("start" if name in ("queue", "standalone-awake") else "lstart"))
		return state, rec
	st = svc.check()
	if st["state"] == "alive" and name not in services.KIT_NAMES:
		rec = records().get(name, {})
		if st.get("pid") != rec.get("pid") or not rec.get("lstart"):
			return "unknown", st
		state = jobs.state(rec.get("pid"), rec["lstart"])
		if state != "alive":
			if state == "dead" and svc.check()["state"] in ("dead", "stopped"):
				return "dead", rec
			return "unknown", st
	return st["state"], st


def named(name, value):
	"""Native flags for existing services. The remaining services use only the approved optional fields."""
	if name == "dashboard":
		path = Path(home.KIT_STATE, "dashboard.stopped")
	elif name == "queue":
		path = Path(store.location(), "stopped")
	elif name == "task-loop":
		if value:
			PC.state_files().write_file(str(PAUSE), '{"stopped":true}\n')
		elif row(PAUSE).get("stopped"):
			PAUSE.unlink()
		return
	elif name == "index-watch":
		if value:
			services._watch_run(home.P.service_env(), "stop")
		return
	else:
		with PC.state_files().locked(services._record_path()):
			data = records()
			data.setdefault(name, {}).update(stop_v=1, stopped=value)
			services._write(data)
		return
	if value:
		path.parent.mkdir(parents=True, exist_ok=True)
		PC.state_files().write_file(str(path), "stopped\n")
	else:
		path.unlink(missing_ok=True)


def stop(name, svc, operator=False):
	"""No name searches, no guessed owner and no signals to an owner session."""
	state, st = inspect(name, svc)
	pid = st.get("pid")
	if operator and (name != "queue" or state != "foreign"):
		named(name, True)
	if name == "keep-awake":
		other = stop("standalone-awake", None)
		if state == "dead":
			return other
	if state == "foreign":
		return "foreign, left alone"
	if state in ("dead", "stopped"):
		return "already down"
	if state != "alive" or not pid or pid in jobs.protected():
		raise OSError("pid %s not confirmed, left alone" % pid)
	if name == "dashboard":
		dashboard._kit_cli(home.P.service_env(), "--stop", "--all", "--takeover")
	elif name == "index-watch":
		if not operator:
			svc.stop()
	elif name in ("queue", "listener", "task-loop", "keep-awake", "standalone-awake"):
		def matches():
			if row(source(name)).get("pid") != pid:
				return False
			if name in ("keep-awake", "standalone-awake"):
				cmd = (PC.fresh_process_row(pid) or {}).get("cmd", "")
				return (PC.KEEPAWAKE_MARKER in cmd and home.KIT_DIR in cmd and "suspension.wait_awake(" in cmd
				        and processes.keepawake_alive(pid, st.get("lstart")))
			return jobs.master_command(pid, {"listener": "listen", "task-loop": "task-loop run", "queue": "queue serve"}[name])
		jobs.terminate(pid, st.get("start" if name in ("queue", "standalone-awake") else "lstart"), matches,
		               group=name == "standalone-awake")
	else:
		rec = records()[name]
		def ended():
			"""A cooperative exit can race any of the checks below. Require both sources to agree."""
			return jobs.state(pid, rec.get("lstart")) == "dead" and svc.check()["state"] in ("dead", "stopped")
		if not operator:
			until = time.monotonic() + 1.5
			while time.monotonic() < until:
				if ended():
					return "pid %s ended" % pid
				time.sleep(.05)
		# The running program retains its launch owner after adoption. On Windows the
		# service's own check and the kit's launch receipt must agree without /proc.
		current, checked = inspect(name, svc)
		if (not svc._stop or rec.get("pid") != pid or checked.get("pid") != pid or records().get(name) != rec
		        or services._owner(checked, rec) != rec.get("owner")
		        or (PC.is_windows() and rec.get("stop_v") != 1)
		        or (not PC.is_windows() and identity.OWNER_ENV + "=" not in PC.process_environment(pid, ""))
		        or current != "alive" or jobs.state(pid, rec["lstart"]) != "alive"):
			if ended():
				return "pid %s ended" % pid
			raise OSError("no verified stop callback for pid %s" % pid)
		svc.stop()
	if inspect(name, svc)[0] not in ("dead", "stopped", "foreign"):
		raise OSError("pid %s exit unconfirmed" % pid)
	return "stopped pid %s" % pid


def start(name, svc, operator=False):
	"""Owner-bound services can be armed from a terminal but require a live master to run."""
	suspension.require_start()
	if operator:
		named(name, False)
	lock = master_lock.read_lock() or {}
	me = identity.owner_of(lock)
	if name in ("listener", "task-loop"):
		if not me or processes.owner_state(lock) != "alive":
			return "enabled, waiting for a verified claim"
		args = ["listen", "--automatic"] if name == "listener" else ["task-loop", "run"]
		env = dict(home.P.service_env(), SESSION_MASTER_PID=str(me["pid"]), SESSION_MASTER_FENCE_TOKEN=str(me["fence"]))
		subprocess.Popen([sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), *args], env=env, cwd=home.PROJECT,
		                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **PC.detach_kwargs())
	elif name == "keep-awake":
		keepawake.caffeine(60, quiet=True)
	else:
		if not svc.enabled() or not svc.managed:
			raise OSError("service disabled or has no start callback")
		if svc.check()["state"] == "alive":
			return "already running"
		with PC.state_files().locked(services._record_path()):
			data = records()
			if svc.check()["state"] not in ("dead", "stopped"):
				raise OSError("prior service state not confirmed")
			if operator and name == "index-watch":
				services._watch_run(services.start_env(me), "start", "--operator", "--every", str(services._watch_every()))
			else:
				svc.start(services.start_env(me))
			st = svc.check()
			if st["state"] != "alive":
				raise OSError("start failed (%s)" % st["state"])
			services._save(data, name, me, st.get("pid"), kit=home.kit_version(), adopted=False)
			return "started pid %s" % st.get("pid")
	end = time.monotonic() + 5
	while time.monotonic() < end:
		state, rec = inspect(name, svc)
		if state == "alive":
			return "started pid %s" % rec.get("pid")
		time.sleep(0.1)
	raise OSError("start not confirmed")

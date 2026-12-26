"""`--detach` of an agent launcher: the launcher starts itself again in its own session and returns, so no background call of
the master belongs to the agent and `master.py listen` reports its end together with the other events.

Only for a host that an ended background call wakes (MASTER_WAKE "background"): elsewhere nothing would tell the master."""
import glob
import os
import subprocess
import sys
import time

from smk.base import platform_compat as PC
from smk.session import home
from smk.session import master_lock
from smk.session import processes
from smk.session import running

ENV = "SMK_DETACHED"
NOTE_ENV = "SMK_DETACHED_NOTE"	# the file of this one launch that says who reports a failed start
WAIT = 30	# seconds the caller waits for the agent's process, so that a refused start is seen at once
_state = {"detached": False, "job": None, "note": None}


def take():
	"""In the started copy: note that this run is detached; the agent does not inherit the note. -> True when detached."""
	job, note = os.environ.pop(ENV, None), os.environ.pop(NOTE_ENV, None)
	if job:
		_state.update(detached=True, job=job, note=note)
	return _state["detached"]


def job_name():
	"""The job as the caller of --detach parsed it."""
	return _state["job"]


def detached():
	return _state["detached"]


def _log_path(job):
	return os.path.join(home.STATE, "detached", "%s.log" % job)


def _registered(job, pid):
	return any(e.get("agent") == job and e.get("launcher_pid") == pid and e.get("worker_pid") for e in running.read_procs())


def start(script, argv, job, wait=WAIT):
	"""Run SCRIPT with ARGV (without --detach) detached. -> exit code for the caller."""
	lock = master_lock.read_lock() or {}
	pid = processes.session_pid()
	provider = home.P.get_provider(lock.get("provider"))
	if not pid or lock.get("pid") != pid:
		print("--detach is for the master session: only its listener reports the end", file=sys.stderr)
		return 2
	if not provider or provider.MASTER_WAKE != "background":
		print("--detach: this host is not woken by the listener; start the agent without it", file=sys.stderr)
		return 2
	log = _log_path(job)
	os.makedirs(os.path.dirname(log), exist_ok=True)
	for old in glob.glob(glob.escape(log) + ".*.late"):	# notes of launches that started slowly, long ago
		try:
			if time.time() - os.path.getmtime(old) > 86400:
				os.remove(old)
		except OSError:
			pass
	note = "%s.%s.late" % (log, os.urandom(4).hex())
	env = dict(os.environ, SESSION_MASTER_PID=str(pid), **{ENV: job, NOTE_ENV: note})
	with open(log, "wb") as out:
		child = subprocess.Popen([sys.executable, "-I", script] + list(argv), env=env, stdin=subprocess.DEVNULL, stdout=out,
		                         stderr=subprocess.STDOUT, **PC.detach_kwargs())
	deadline = time.monotonic() + wait
	while True:
		if _registered(job, child.pid):
			break
		rc = child.poll()
		if rc is not None:
			if rc:
				_forget(note)
				with open(log, "rb") as f:
					print(f.read()[-4000:].decode("utf-8", "replace"), file=sys.stderr, end="")
				return rc
			break
		if time.monotonic() >= deadline:
			try:
				open(note, "x").close()	# a failure from now on is posted to the inbox
			except FileExistsError:	# it failed just now, before this file: its exit is reported here
				child.wait()
				continue
			print("%s is still starting" % job)
			break
		time.sleep(0.2)
	print("started detached: %s (launcher pid %s, log %s); the listener reports its end" % (job, child.pid, log))
	return 0


def _forget(note):
	try:
		os.remove(note)
	except OSError:
		pass


def failed_start(job, rc):
	"""The detached launcher of JOB ends with RC and no agent ran: tell a master whose caller left already. Never raises."""
	try:
		log = _log_path(job)
		if rc and detached() and not _registered(job, os.getpid()):
			note = _state["note"]
			try:
				open(note, "x").close()	# the first to create it: the caller still waits and gets the exit
				return
			except FileExistsError:
				_forget(note)
			from smk.session import inbox
			inbox.post("services", "agent %s did not start (exit %s): %s" % (job, rc, log), quiet=True)
	except Exception as exc:
		print("failed start not posted: %s" % exc, file=sys.stderr)

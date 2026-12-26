"""Short-lived, run-scoped evidence. No registry lock or provider credentials in sidecars."""
import contextlib
import hashlib
import os
import threading
import time

from smk.base import platform_compat as PC


def path(root, job, run, kind):
	"""Use a fixed-length filename even for externally supplied run IDs."""
	key = hashlib.sha256((job + "\0" + run).encode()).hexdigest()
	return os.path.join(root, "observations", key + "." + kind + ".json")


def read(root, entry, kind):
	"""Ignore old generations, missing and damaged observations."""
	job, run = entry.get("agent"), entry.get("run_id")
	if not (root and isinstance(job, str) and isinstance(run, str) and run):
		return {}
	row = PC.state_files().read_json(path(root, job, run, kind), default={}, kind=dict)
	return row if row.get("run_id") == run and row.get("agent") == job else {}


@contextlib.contextmanager
def pulse(root, job, run, kind, **fields):
	"""Refresh an observation until the owning operation returns, fails or is interrupted."""
	target = path(root, job, run, kind)
	stop = threading.Event()

	def beat():
		"""A reporting failure must never interrupt the supervised operation."""
		try:
			PC.state_files().write_json(target, dict(fields, agent=job, run_id=run, at=time.time()), fsync=False)
		except OSError:
			pass

	def refresh():
		"""Use an interruptible wait so clean exits do not wait for the period."""
		while not stop.wait(20):
			beat()

	thread = threading.Thread(target=refresh, daemon=True)
	try:
		beat()
		thread.start()
		yield
	finally:
		stop.set()
		if thread.ident:	# join() refuses a thread that did not start
			thread.join()
		try:
			os.unlink(target)
		except OSError:
			pass


def waiting(resource, holder="", retry=1, lease=None):
	"""Register a lock or load wait only inside a launcher-assigned run."""
	job, run = os.environ.get("SMK_AGENT_JOB"), os.environ.get("SMK_AGENT_RUN")
	if not job or not run:
		return contextlib.nullcontext()
	from smk.session import home
	# Only the ownership fields are diagnostic. Never copy a lease token into a wait.
	fields = {} if lease is None else {"lease": {k: lease.get(k) for k in ("pid", "lstart", "acquired")}}
	return pulse(home.STATE, job, run, "wait", resource=resource, holder=holder, since=time.time(), retry=retry, **fields)

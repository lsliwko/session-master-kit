"""Which agent jobs run, and which agent post asks the master: it wakes at once (batching.urgent)."""
import os
import re
import time

from smk.session import identity
from smk.session import running

ASK = re.compile(r"(QUESTION|BLOCKED):")
_procs = [None, []]


def rows():
	"""The newest registry entry of every agent job; the registry is read again only when its file changed."""
	try:
		st = os.stat(running.PROCS)
		stamp = (running.PROCS, st.st_mtime_ns, st.st_size, st.st_ino)
	except OSError:
		stamp = None
	if stamp is None or stamp != _procs[0]:
		_procs[1] = list({e.get("agent"): e for e in running.read_procs() if e.get("kind") == "agent"}.values())
		_procs[0] = stamp
	return _procs[1]


def alive(entry):
	"""True while the worker process of the registry ENTRY runs."""
	pid = entry.get("worker_pid")
	if not pid or entry.get("worker_exit"):
		return False
	return identity.identity_state(pid, entry.get("worker_lstart")) == "alive"


def _seconds(text):
	return time.mktime(time.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S"))


def of_run(entry, post):
	"""False when POST is of another run of the job than ENTRY: by the run number, for a post without one by its time."""
	if post.get("run_id") and entry.get("run_id"):
		return post["run_id"] == entry["run_id"]
	try:
		return not entry.get("added") or _seconds(post.get("ts")) >= _seconds(entry["added"])
	except ValueError:	# no time to compare
		return True


def _ran_then(entry, post):
	"""True when POST was written during the run of ENTRY, which still runs or ended since: an agent may ask and end before a
	listener reads it, and an earlier run of the same name asks for nothing."""
	if not of_run(entry, post):
		return False
	if post.get("run_id") and entry.get("run_id"):
		return True
	try:
		written = _seconds(post.get("ts"))
	except ValueError:	# no time to compare
		return alive(entry)
	end = entry.get("worker_exit")
	return alive(entry) or bool(end) and end >= written


def asks(post):
	"""True for a question or a block of a registered agent that ran when it posted it. Never raises."""
	try:
		if not ASK.match(str(post.get("text") or "")):
			return False
		return any(e.get("agent") == post.get("from") and _ran_then(e, post) for e in rows())
	except Exception:
		return False

"""The listener of the master (`master.py listen`): its settings, the rule of at most one, and who asks for a missing one.

State: STATE/listener.json, written once a listener ran here: {pid, lstart, session, asked}. A session that never used the
listener is never asked for one."""
import math
import os

from smk.base import platform_compat as PC
from smk.session import home
from smk.session import identity
from smk.session import master_lock

FILE = "listener.json"
COMMAND = "python3 -I session-master-kit/master.py listen"
DEFAULTS = {"collect_seconds": 180, "busy_max_seconds": 1800, "silent_minutes": 20}
READY_WORDS = ("READY TO INSTALL", "PART N READY", "PICTURES READY", "JOIN N READY", "QUESTION:", "BLOCKED:")


def setting(name, config=None):
	"""`listener.NAME` of the config: a number from 0 (0 turns silent notices off), or the list of ready_words (N = a number)."""
	block = (home.CONFIG if config is None else config).get("listener")
	value = block.get(name) if isinstance(block, dict) else None
	if name == "ready_words":
		if isinstance(value, list):
			return tuple(w for w in value if isinstance(w, str) and w.strip())
		return READY_WORDS
	if isinstance(value, bool) or not isinstance(value, (int, float)) or not (math.isfinite(value) and value >= 0):
		return DEFAULTS[name]
	return value


def _path():
	return os.path.join(home.STATE, FILE)


def _read():
	status, data, _why = PC.state_files().load_json(_path(), dict)
	return data if status == "ok" else None if status == "missing" else {}


def _update(change):
	"""Apply CHANGE to the record under its lock and write it when CHANGE returns True."""
	sf = PC.state_files()
	os.makedirs(home.STATE, exist_ok=True)
	with sf.locked(_path(), sf.HOOK_WAIT):
		data = _read() or {}
		if change(data):
			sf.write_json(_path(), data)
	return data


def _runs(data):
	"""True while the recorded listener may run: only a proven exit or reuse of its pid frees the place."""
	pid = data.get("pid")
	if not pid:
		return False
	state = identity.identity_state(pid, data.get("lstart"))
	if state != "unknown":
		return state == "alive"
	try:
		cmd = (PC.fresh_process_row(pid) or {}).get("cmd") or ""
	except (OSError, ValueError):
		return True
	return not cmd or "listen" in cmd.replace("\0", " ")	# else another program has the number now


def acquire(session):
	"""Make this process the listener of the master session SESSION. -> None, or the pid of the listener that runs already."""
	try:
		start = identity.process_identity(os.getpid(), "listener", home.PROJECT)["lstart"]
	except OSError:
		start = None
	other = []

	def change(data):
		if data.get("pid") != os.getpid() and data.get("session") == session and _runs(data):
			other.append(data["pid"])
			return False
		data.update(pid=os.getpid(), lstart=start, session=session, asked=False)
		return True
	_update(change)
	return other[0] if other else None


def superseded():
	"""True when another process took the listener's place (a new master session): this one ends."""
	try:
		data = _read()
		return bool(data and data.get("pid") and data["pid"] != os.getpid())
	except OSError:
		return False


def release():
	"""This listener ends; the record stays, so that a missing listener is noticed. Never raises."""
	def change(data):
		if data.get("pid") != os.getpid():
			return False
		data.update(pid=None, lstart=None)
		return True
	try:
		_update(change)
	except Exception:
		pass


def _master():
	"""(lock, provider) of the master whose host is woken by an ended background call, else (None, None)."""
	lock = master_lock.read_lock() or {}
	provider = home.P.get_provider(lock.get("provider")) if lock else None
	return (lock, provider) if provider and provider.MASTER_WAKE == "background" else (None, None)


def missing():
	"""True when a listener was used here and none runs for the present master."""
	from smk.session import services
	from smk.base import suspension
	if suspension.active() or services.held("listener"):
		return False
	lock, _provider = _master()
	data = _read() if lock else None
	return data is not None and not (data.get("session") == lock.get("pid") and _runs(data))


def state_line():
	"""The line of `status` and of the session start, or None where no listener was ever used."""
	try:
		if missing():
			return "listener: NOT RUNNING: start it as a background call: %s" % COMMAND
		data = _read()
		return "listener: runs (pid %s)" % data["pid"] if data and data.get("pid") and _master()[0] else None
	except Exception:
		return None


def ask_once():
	"""For the Stop hook of the master: the request to start the listener, once per missing listener, else None. Never raises."""
	try:
		if not missing():
			return None
		asked = []

		def change(data):
			if data.get("asked"):
				return False
			data["asked"] = True
			asked.append(True)
			return True
		_update(change)
		return ("No listener runs: start it once as a background call before you end the turn: %s" % COMMAND) if asked else None
	except Exception:
		return None

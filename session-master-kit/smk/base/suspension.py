"""Installation-wide admission and cooperative stop. Never cache either marker."""
import contextlib
import json
import os
import stat
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ERROR = "noservices marker exists"
STAGE = "SMK_RESUMING"
WARNING = "After emergency recovery, refer to the subject only by task number. Never repeat the triggering words in files, questions, posts, commands or chat. Never print the word list."


def marker(root=None):
	"""Resolve from the installed package, never from the selected project or current directory."""
	return Path(root or ROOT) / ".smk" / "noservices"


def present(path):
	"""Broken links and inaccessible paths count as present."""
	try:
		os.lstat(path)
	except FileNotFoundError:
		return False
	except OSError:
		pass
	return True


def stages(root=None):
	"""The operator alone may start idle children during the final handoff."""
	return marker(root).with_suffix(".resuming")


def active(root=None):
	"""Read both names in transfer order. Check the first again on rollback."""
	p = marker(root)
	return present(p) or present(stages(root)) or present(p)


def staging(root=None):
	"""Pin the staging ticket to this marker incarnation. An intervening stop always wins."""
	try:
		info = stages(root).lstat()
		return stat.S_ISREG(info.st_mode) and not present(marker(root)) and os.getenv(STAGE) == ticket(info)
	except OSError:
		return False


def ticket(info):
	"""For child environments only, no new persistent data."""
	return "%d.%d.%d" % (info.st_dev, info.st_ino, info.st_mtime_ns)


def require_start(root=None):
	"""Only an idle staged service may pass during a transition."""
	if active(root) and not staging(root):
		raise OSError(ERROR)


def ready():
	"""An idle child has published its pid. Do no work until release, exit on rollback or parent failure."""
	until = time.monotonic() + 120
	while staging() and time.monotonic() < until:
		time.sleep(0.1)
	return not active()


def reason(path):
	"""Validate without ever echoing marker contents."""
	info = path.lstat()
	if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096:
		raise ValueError("invalid marker")
	if not info.st_size:
		return "unknown"
	data = json.loads(path.read_bytes())
	if (not isinstance(data, dict) or set(data) != {"v", "id", "at", "by", "why"}
	        or type(data["v"]) is not int or data["v"] != 1 or not all(isinstance(data[k], str) for k in ("id", "at", "by", "why"))
	        or len(data["id"]) != 32 or any(c not in "0123456789abcdef" for c in data["id"])):
		raise ValueError("invalid marker")
	time.strptime(data["at"], "%Y-%m-%dT%H:%M:%SZ")
	return "emergency stop"


def notice():
	"""Human-readable summary without echoing arbitrary marker contents."""
	p = marker() if present(marker()) else stages()
	try:
		info = p.lstat()
		age = max(0, int(time.time() - info.st_mtime))
		return "Services stopped on purpose %ds ago (%s). Run emergency.sh check." % (age, reason(p))
	except (OSError, ValueError, RecursionError):
		return "Services stopped on purpose (age and reason unknown). Run emergency.sh check."


def dashboard(state):
	"""The native dashboard stop survives every automatic start path."""
	return active() or present(os.path.join(state, "dashboard.stopped"))


def manual_start(state, name):
	"""Release only this listener or keep-awake hold. The normal launch checks still apply."""
	from smk.base import state_files
	path = os.path.join(state, "services.json")

	def release(rows):
		rec = rows.get(name)
		if isinstance(rec, dict) and rec.get("stop_v", 1) == 1 and rec.get("stopped") is True and not active():
			rec["stopped"] = False
			return rows
	if present(path) and not active():
		try:
			state_files.update_json(path, release, sort_keys=True)
		except OSError as ex:
			from smk.base.errors import KitError
			raise KitError(str(ex)) from ex


def wait_awake(seconds):
	"""Release the local assertion promptly when the installation stops."""
	end = time.monotonic() + seconds
	while time.monotonic() < end and not active():
		time.sleep(min(.5, max(0, end - time.monotonic())))


def awake_command(seconds, argv):
	"""Use the native Python assertion where available, or the Python child of systemd-inhibit."""
	from smk.base import platform_compat as PC
	if not argv:
		return None
	argv = PC.keepawake_python_argv(seconds) or argv
	if "-c" not in argv:
		return None
	i = argv.index("-c") + 1
	code = argv[i].replace("time.sleep(", "suspension.wait_awake(")
	argv[i] = "import sys; sys.path.insert(0,sys.argv[1]); from smk.base import suspension\n" + code
	return argv + [str(Path(__file__).resolve().parents[2]), PC.KEEPAWAKE_MARKER]


@contextlib.contextmanager
def watch(callback):
	"""Wake even a blocked owner. Only the owner decides how to drain its own children."""
	done = threading.Event()
	def poll():
		while not done.wait(0.5):
			if active() and not staging():
				callback()
				return
	thread = threading.Thread(target=poll, daemon=True)
	thread.start()
	try:
		yield
	finally:
		done.set()
		thread.join(1)

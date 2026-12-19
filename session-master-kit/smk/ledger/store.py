"""Ledger projection, project write lock, atomic publication and ownership checks."""
import os
import threading
from smk.base.errors import KitError
from smk.base import timefmt
from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import places, records, revisions


_LEDGER_WARNED = set()


def read_jsonl(path, valid=None):
	"""Tolerant JSONL reader: return [(lineno, row, raw)] for the non-empty lines of PATH; each line is decoded and parsed on its own,
	so bad bytes or bad JSON make only that line `row` None (`raw` = the stripped bytes of the line). `valid(row)` false = row None.
	A missing file gives []."""
	return PC.state_files().read_jsonl(path, valid)


def _is_event(ev):
	"""True for a ledger event object (has kind, id and event)."""
	return isinstance(ev, dict) and "kind" in ev and "id" in ev and "event" in ev


def ledger_events(warn=True):
	"""Read the current facts from the single revision store. Invalid history fails closed."""
	return records.active(revisions.load(places.ledger_path()))


def project_ids(events):
	"""Latest owner of each global ledger number. Old labels never select a folder."""
	return {(e["kind"], str(e["id"])): e.get("project_id", "home") for e in events}


def ledger_damaged_lines():
	"""Diagnose malformed active lines without skipping revisions during replay."""
	path = places.ledger_path()
	try:
		revisions.load(path)
	except KitError:
		bad = []
		for number, line in enumerate(revisions._active(path).splitlines(), 1):
			try:
				row = revisions._decode(line)
				# Validate each line independently so one bad row cannot implicate the entire tail.
				probe = revisions.State()
				if isinstance(row, dict) and type(row.get("n")) is int and row["n"] > 0:
					probe.n = row["n"] - 1
				probe.apply(row)
			except KitError:
				bad.append(number)
		if not bad:
			raise	# Sequence or sealed history failure. Keep the original diagnostic.
		return bad
	return []


BATCH_SECONDS = 20	# 10.2.0: adds of one session within this many seconds share a batch id


def ts_now():
	"""Local time, ISO 8601 with the UTC offset."""
	return timefmt.format_local(offset=True)


_LEDGER_LOCK_HELD = [0]


_LEDGER_THREAD_LOCK = threading.RLock()	# threads of one process take the ledger lock one at a time


def _atomic_write_bytes(path, data):
	"""Write bytes to a sibling temp file, fsync, and atomically replace it into place (10.8.1: providers.write_atomic, which retries
	os.replace on Windows sharing violations while a reader such as the dashboard has the file open)."""
	host.up("P").write_atomic(path, data)


def _open_read(path, mode="r", **kw):
	"""10.8.1: open for reading, retried on Windows sharing violations (a concurrent atomic replace of PATH)."""
	return host.up("P").open_retry(path, mode, **kw)


def _ledger_flock_path():
	"""Co-located lock file next to ledger.jsonl so writers from different providers/state dirs serialize on the same file."""
	return places.ledger_path() + ".flock"


def _with_ledger_lock(fn):
	"""Acquire co-located ledger flock (re-entrant within the same process) and run fn(); a lock that stays busy raises state_files.LockTimeout."""
	with _LEDGER_THREAD_LOCK:
		if _LEDGER_LOCK_HELD[0] > 0:
			return fn()
		wait = host.get("LOCK_WAIT", None)	# set in a hook
		with PC.state_files().locked(_ledger_flock_path(), PC.state_files().COMMAND_WAIT if wait is None else wait, suffix=""):
			_LEDGER_LOCK_HELD[0] += 1
			try:
				return fn()
			finally:
				_LEDGER_LOCK_HELD[0] -= 1


def kit_checkout_guard(path):
	"""10.8.1: refuse ledger/view writes into the docs/ of a session-master-kit source checkout (it has tests/test-kit.sh next to
	session-master-kit/master.py): tests and tools run from a checkout must point MASTER_LEDGER_FILE (and the view files) at a temp
	dir. $SESSION_MASTER_KIT_LEDGER_OK=1 or an explicit MASTER_LEDGER_FILE / tooling.ledger_file allows it."""
	if os.environ.get("SESSION_MASTER_KIT_LEDGER_OK") == "1" or os.environ.get("MASTER_LEDGER_FILE") or host.up("TOOLING").get("ledger_file"):
		return
	proj = host.up("PROJECT")
	if not (os.path.isfile(os.path.join(proj, "tests", "test-kit.sh")) and os.path.isfile(os.path.join(proj, host.up("KIT_FOLDER"), "master.py"))):
		return
	if host.up("_under")(os.path.abspath(path), proj):
		raise KitError("refusing to write %s: %s is a session-master-kit source checkout (set MASTER_LEDGER_FILE, MASTER_TASKS_FILE and "
		         "MASTER_QUESTIONS_FILE to a temp dir, or SESSION_MASTER_KIT_LEDGER_OK=1)" % (places.rel_repo(path), proj))


def master_only_write(what, locked=False, me=None):
	"""Questions/tasks files are written only by the master session; exit with a BLOCKED message for any other session.
	ME = session_pid() when the caller has it already. Returns it."""
	try:
		me = me or host.up("session_pid")()
		owner = host.up("master_blocks")(me, locked=locked)
	except Exception:
		raise KitError(f"BLOCKED (master lock): cannot verify ownership for {what}")
	if owner:
		raise KitError(f"BLOCKED (master lock): {what} is written only by the master session. Master is {owner}: "
		         f"`master.py post --from YOU \"...\"` + SendMessage it instead.")
	return me

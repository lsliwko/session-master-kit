"""Lease locks: a file with owner, heartbeat and time to live, reclaimed only from a dead owner."""
import contextlib
import json
import math
import os
import time

from smk.session import locking, observations
from smk.session import processes
from smk.session.home import P
from smk.base import platform_compat as PC


# ---- 10.8.0 lease locks (T63): a lease is a file {pid, lstart, token, heartbeat, ttl}. The holder refreshes `heartbeat` every ttl/3.
# A lease is reclaimed only when ALL hold: heartbeat older than ttl, owner_state() == "dead" (positive evidence), and the same
# facts hold again under the reclaim guard. A live holder (even a hung one) and an unknown owner are never reclaimed.
LEASE_TTL = 30.0


def _lease_read(path):
	"""Return the lease file's dictionary, or None when it is missing, unreadable or not a JSON object."""
	try:
		with locking._open_retry(path, encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else None
	except (OSError, ValueError):
		return None


class _LeaseGuard:
	"""Short flock on PATH.guard: serializes reclaim, heartbeat and release of one lease (flock dies with the process)."""
	def __init__(self, path):
		"""Guard file lock next to PATH (PATH.guard)."""
		self.path = path + ".guard"

	def __enter__(self):
		"""Open the guard file and take its exclusive lock."""
		self.f = locking._builtins_open(self.path, "a+")
		try:
			locking.lock_ex(self.f)
		except BaseException:
			self.f.close()	# A failed __enter__ has no matching __exit__.
			raise
		return self

	def __exit__(self, *a):
		"""Release the guard lock and close the file."""
		try:
			locking.lock_un(self.f)
		finally:
			self.f.close()


def lease_state(path, ttl=None, now=None):
	"""-> 'free' | 'held' (fresh heartbeat) | 'alive' (stale heartbeat, live owner: kept) | 'unknown' (kept) | 'stale' (reclaimable)."""
	d = _lease_read(path)
	now = time.time() if now is None else now
	if d is None:
		if not os.path.exists(path):
			return "free"
		try:
			age = now - os.path.getmtime(path)
		except OSError:
			return "free"
		# unreadable/empty: a crash between the O_EXCL create and the write. A live holder rewrites it within microseconds and then
		# heartbeats (mtime moves), so an unchanged mtime older than 2 * ttl is reclaimable (10.8.1: was 10 * ttl > every caller's timeout)
		return "stale" if age > 2 * (ttl or LEASE_TTL) else "unknown"
	raw_ttl, raw_heartbeat = d.get("ttl", ttl or LEASE_TTL), d.get("heartbeat", 0)
	if isinstance(raw_ttl, bool) or isinstance(raw_heartbeat, bool):
		return "unknown"
	try:
		t, heartbeat = float(raw_ttl), float(raw_heartbeat)
	except (TypeError, ValueError, OverflowError):
		return "unknown"
	if not math.isfinite(t) or t <= 0 or not math.isfinite(heartbeat) or heartbeat < 0:
		return "unknown"
	if -t <= now - heartbeat <= t:	# a heartbeat more than a TTL in the future = the clock was stepped back: judged by the owner, not trusted
		return "held"
	st = processes.owner_state({"pid": d.get("pid"), "lstart": d.get("lstart")})
	return {"dead": "stale", "alive": "alive"}.get(st, "unknown")


def lease_acquire(path, ttl=None, holder="", timeout=None):
	"""Take the lease at PATH (creates it with O_EXCL); wait with bounded jittered backoff, reclaiming a dead holder's lease after its TTL.
	-> token dict (pass to lease_heartbeat / lease_release). TimeoutError when TIMEOUT seconds pass."""
	ttl = float(ttl or LEASE_TTL)
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	me = os.getpid()
	my_start = processes.proc_start_time(me)	# once, not one lookup per retry
	deadline = None if timeout is None else time.monotonic() + timeout	# a step of the wall clock does not stretch the wait
	with contextlib.ExitStack() as stack:
		return _wait_lease(path, ttl, holder, deadline, me, my_start, stack)


def _wait_lease(path, ttl, holder, deadline, me, my_start, stack):
	"""Publish contention until acquisition or timeout."""
	n = denied = 0
	began = time.monotonic()
	from smk.base import suspension
	while True:
		if holder == "task-loop" and suspension.active():
			from smk.base.errors import KitError
			raise KitError(suspension.ERROR)
		tok = {"pid": me, "lstart": my_start, "token": "%d-%d-%d-%s" % (me, int(time.time() * 1000), n, os.urandom(4).hex()),
		       "heartbeat": time.time(), "ttl": ttl, "holder": holder}
		fd = None
		if not os.path.exists(path):	# create and write under the guard: nobody reclaims the empty file in between
			with _LeaseGuard(path):
				try:
					fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | PC.O_BINARY)
				except FileExistsError:
					denied = 0
				except PermissionError:	# Windows: PermissionError while the file is being deleted = busy; a permanent one (read-only folder) ends in OSError
					denied = denied + 1 if not os.path.exists(path) else 0
					if denied >= 20:
						raise OSError("cannot create lease %s: permission denied" % path)
				if fd is not None:
					try:
						with os.fdopen(fd, "wb") as f:
							tok["acquired"] = tok["heartbeat"]	# Keep acquisition time across heartbeat updates.
							f.write(json.dumps(tok).encode("utf-8"))
					except OSError:	# full disk: an empty lease would block others until it is stale
						locking._unlink_retry(path)
						raise
					return tok
		if lease_state(path, ttl) == "stale":
			with _LeaseGuard(path):
				if lease_state(path, ttl) == "stale":	# recheck under the guard: the holder may have heartbeated or been replaced
					try:
						locking._unlink_retry(path)
					except PermissionError:
						pass	# still open elsewhere: treat as busy and retry
					else:
						continue
		if deadline is not None and time.monotonic() >= deadline:
			raise PC.state_files().lock_timeout(path, began, lease=_lease_read(path) or {})
		if not n:
			# Publish the initial owner sample only. Backoff and reclaim still use the live lease.
			record = _lease_read(path) or {}
			stack.enter_context(observations.waiting("lock:" + os.path.basename(path), record.get("holder", ""), 0.25, lease=record))
		time.sleep(locking._backoff(n, 0.005, 0.25))
		n += 1


def lease_heartbeat(path, tok):
	"""Refresh the heartbeat; False when the lease is no longer ours (reclaimed or replaced)."""
	with _LeaseGuard(path):
		d = _lease_read(path)
		if not d or d.get("token") != tok["token"]:
			return False
		d["heartbeat"] = tok["heartbeat"] = time.time()
		P.write_atomic(path, json.dumps(d), fsync=False)	# 10.8.1: unique tmp + replace_retry (Windows sharing violations)
		return True


def lease_release(path, tok):
	"""Delete the lease file when it still carries the token `tok` (a lease taken over by someone else is left alone)."""
	with _LeaseGuard(path):
		d = _lease_read(path)
		if d and d.get("token") == tok["token"]:
			locking._unlink_retry(path)	# 10.8.1: retried on Windows; a lease left behind would block waiters for >= ttl


class lease:
	"""with lease(path, ttl, holder): ... holds the lease; a daemon thread refreshes the heartbeat every ttl/3 while the block runs."""
	def __init__(self, path, ttl=None, holder="", timeout=None):
		"""Lease at PATH with the given TTL, holder label and acquire timeout."""
		self.path, self.ttl, self.holder, self.timeout = path, float(ttl or LEASE_TTL), holder, timeout

	def __enter__(self):
		"""Acquire the lease and start the heartbeat thread."""
		import threading
		self.tok = lease_acquire(self.path, self.ttl, self.holder, self.timeout)
		self._stop = threading.Event()
		def beat():
			"""Refresh the lease heartbeat every third of the TTL until stopped or the lease is lost."""
			while not self._stop.wait(self.ttl / 3):
				try:
					if not lease_heartbeat(self.path, self.tok):
						return
				except Exception:
					pass
		self._t = threading.Thread(target=beat, daemon=True)
		self._t.start()
		return self.tok

	def __exit__(self, *a):
		"""Stop the heartbeat and release the lease."""
		self._stop.set()
		self._t.join(2)
		lease_release(self.path, self.tok)

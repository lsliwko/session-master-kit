"""Services of the master: background programs that belong to the current master session.

A service has a name and four calls: check() describes the running program, start(env) and stop() change it, used() says whether
the project uses it at all. `claim` takes every service over (take_over "claim"): a program which the kit of this version
started is adopted and goes on, one of another version or without a record is restarted from the new master session with a clean
environment, one that already belongs to this session is left alone, a missing one is started. After a compaction or a resume the same pass only verifies (take_over "verify") and starts
just what is not running. The task loop restarts a service that died (loop_step), with back-off. A service stopped on purpose or
switched off in the configuration ("services": {"NAME": {"enabled": false}}) is never started. A failure never fails the caller.

check() returns {"state": "alive" | "dead" | "unknown" | "stopped" | "foreign", "pid": N, "owner": {...}, "detail": "..."}:
unknown = the process cannot be confirmed, stopped = stopped on purpose, foreign = served by the master of another project.
"owner" is the owner record the program carries itself (identity.OWNER_ENV); without one the record in STATE/services.json counts
while its pid matches. Services started here get OWNER_ENV in their environment. Project plugins add services with api.service().
"""
import json
import os
import subprocess
import sys
import time

from smk.base import platform_compat as PC
from smk.base import suspension
from smk.base import signals
from smk.session import home
from smk.session import identity
from smk.session import master_lock
from smk.session import processes
from smk.session.home import P

RECORD_NAME = "services.json"
OFF_ENV = "SESSION_MASTER_NO_SERVICES"	# "1": no service is checked, started or stopped (tests, read-only runs)
BACKOFF_SECONDS = (0, 300, 1800)	# wait before the 1st, 2nd and 3rd automatic restart within an hour; then report only
TICK_SECONDS = 60	# the task loop checks the services at most this often
START_TIMEOUT = 60


class Service:
	"""One service of the master. MANAGED=False: shown and verified only; its own code starts and stops it (the task loop)."""

	def __init__(self, name, check, start=None, stop=None, used=None, managed=True, origin="kit"):
		"""NAME: lower-case id; CHECK() -> state dict; START(env) and STOP() raise on failure; USED() -> bool (default True)."""
		self.name, self._check, self._start, self._stop, self._used = name, check, start, stop, used
		self.managed = bool(managed and start)
		self.origin = origin

	def check(self):
		"""The state dict of the program; an error counts as "unknown"."""
		try:
			st = self._check()
		except Exception as ex:
			return {"state": "unknown", "detail": _short(ex)}
		return st if isinstance(st, dict) and st.get("state") in ("alive", "dead", "unknown", "stopped", "foreign") else {"state": "unknown", "detail": "no state"}

	def used(self):
		"""True when the project uses this service; an error counts as not used."""
		try:
			return True if self._used is None else bool(self._used())
		except Exception:
			return False

	def enabled(self):
		"""False when the configuration switches the service off."""
		conf = (home.CONFIG.get("services") or {}).get(self.name) if isinstance(home.CONFIG.get("services"), dict) else None
		return not (conf is False or (isinstance(conf, dict) and conf.get("enabled") is False))

	def start(self, env):
		"""Start the program with the environment ENV."""
		suspension.require_start()
		if held(self.name):
			raise OSError(self.name + " stopped on purpose")
		if suspension.staging():
			env[suspension.STAGE] = os.environ[suspension.STAGE]
		self._start(env)

	def stop(self):
		"""Stop the program for a restart (not a stop on purpose)."""
		if self._stop:
			self._stop()


def _short(ex):
	"""One short line for the error EX."""
	return (" ".join(str(ex).split()) or type(ex).__name__)[:160]


def _record_path():
	"""Path of the service records in the state folder."""
	return os.path.join(home.STATE, RECORD_NAME)


def _read():
	"""The service records {name: {...}}; {} when missing or unreadable."""
	return PC.state_files().read_json(_record_path(), {}, dict)


def held(name):
	"""Named stops survive healing, claims and updates. Damaged records never authorize a start."""
	status, rows, _ = PC.state_files().load_json(_record_path(), dict)
	if status not in ("ok", "missing"):
		return True
	rec = (rows or {}).get(name, {})
	return not isinstance(rec, dict) or rec.get("stop_v", 1) != 1 or bool(rec.get("stopped"))


def _read_to_change():
	"""The service records for a caller that writes them back; {} only when there are none. A damaged file is kept as a copy first, an
	unreadable one raises OSError: the restarts and owners in it stay."""
	sf = PC.state_files()
	status, recs, why = sf.load_json(_record_path(), dict)
	if status == "unreadable":
		raise OSError("%s could not be read (%s); not overwriting it" % (_record_path(), why))
	if status == "damaged":
		sf.backup_damaged(_record_path(), why)
	return recs or {}


def _write(recs):
	"""Replace the service records (caller holds the record lock)."""
	PC.state_files().write_file(_record_path(), json.dumps(recs, sort_keys=True))


def _label(owner):
	"""Short text for the owner record OWNER."""
	if not isinstance(owner, dict):
		return "no recorded owner"
	name = owner.get("name") or ("pid %s" % owner["pid"] if owner.get("pid") else "")
	fence = "fence #%s" % owner["fence"] if owner.get("fence") is not None else ""
	return "%s (%s)" % (name, fence) if name and fence else name or fence or "no recorded owner"


def _owner(st, rec):
	"""The owner of a checked program: its own owner record, else the stored one when the pid matches."""
	mine = isinstance(rec, dict) and rec.get("pid") and rec.get("pid") == st.get("pid")
	if mine and rec.get("adopted"):	# the record the program carries itself names the master which started it
		return rec.get("owner")
	if isinstance(st.get("owner"), dict):
		return st["owner"]
	if isinstance(rec, dict) and rec.get("pid") and rec.get("pid") == st.get("pid"):
		return rec.get("owner")
	return None


def start_env(owner):
	"""Environment of a service started for OWNER: no per-session variables of any provider, the owner record added."""
	env = P.service_env()
	env[identity.OWNER_ENV] = json.dumps(owner, sort_keys=True)
	return env


# ---- built-in services (the dashboard comes from the entry file: smk.dashboard.service) ----

def _watch_script():
	"""Path of the kit's index watcher."""
	return os.path.join(home.KIT_DIR, "index-watch.py")


def _watch_rec():
	"""The index watcher record, {} when missing or unreadable."""
	return PC.state_files().read_json(os.path.join(home.STATE, "rag-index-watch.json"), {}, dict)


def _watch_check():
	"""State of the kit's index watcher."""
	rec = _watch_rec()
	if not rec.get("pid"):
		return {"state": "stopped", "detail": "index-watch.py stop"} if rec.get("stopped") else {"state": "dead"}
	state = identity.service_state(rec, "index-watch", home.PROJECT, _watch_script(), "run")
	if state == "dead" and rec.get("stopped"):
		return {"state": "stopped", "detail": "index-watch.py stop"}
	return {"state": state if state in ("alive", "dead") else "unknown", "pid": rec["pid"], "owner": rec.get("owner")}


def _watch_every():
	"""Interval of the index watcher: its record, else the rag_index plugin setting, else 10 s."""
	conf = (home.CONFIG.get("plugins") or {}).get("rag_index") if isinstance(home.CONFIG.get("plugins"), dict) else None
	for val in (_watch_rec().get("every"), conf.get("every") if isinstance(conf, dict) else None):
		try:
			return max(1, int(val))
		except (TypeError, ValueError):
			pass
	return 10


def _watch_run(env, *args):
	"""Run index-watch.py ARGS with ENV; raise OSError on failure."""
	r = subprocess.run([sys.executable, "-I", _watch_script(), *args], env=env, cwd=home.PROJECT, stdin=subprocess.DEVNULL,
	                   capture_output=True, timeout=START_TIMEOUT, **PC.text_kwargs())
	if r.returncode:
		raise OSError(" ".join((r.stdout + r.stderr).split()) or "exit %d" % r.returncode)


def _watch_used():
	"""The project uses the kit's watcher when the rag_index plugin is on, or its record says it should run."""
	if not os.path.isfile(_watch_script()):
		return False
	rec = _watch_rec()
	conf = (home.CONFIG.get("plugins") or {}).get("rag_index") if isinstance(home.CONFIG.get("plugins"), dict) else None
	plugin = os.path.isfile(os.path.join(home.KIT_DIR, "plugins", "rag_index.py")) and not (isinstance(conf, dict) and conf.get("enabled") is False)
	kit = rec.get("role") == "index-watch" or "mono" in rec	# neither: another tool's watcher wrote the same file, never the kit's to start
	return plugin or (rec.get("stopped") is False and kit) or bool(rec.get("pid") and "mono" in rec)


BUILTIN = (
	Service("index-watch", _watch_check, lambda env: _watch_run(env, "start", "--automatic", "--every", str(_watch_every())),
	        lambda: _watch_run(P.service_env(), "stop", "--restart"), _watch_used),
)
KIT_NAMES = ("dashboard", "index-watch", "queue", "listener", "keep-awake")	# names of the kit's own services; a plugin cannot take them


def registered():
	"""The kit's services (the dashboard first, from the entry file), then those of the loaded plugins; a plugin never replaces a kit
	service. Without an entry file (a bare import) only the session-level built-ins are listed."""
	try:
		extra = [s for s in signals.services() if isinstance(s, Service)]
	except Exception:
		extra = []
	out, names = [], set()
	for svc in [s for s in extra if s.origin == "kit"] + list(BUILTIN) + [s for s in extra if s.origin != "kit"]:
		if svc.name not in names and (svc.origin == "kit" or svc.name not in KIT_NAMES):
			out.append(svc)
			names.add(svc.name)
	return out


# ---- take-over at claim, compaction and resume ----

def take_over(mode="claim", lock=None):
	"""One line per used service ("service NAME: ..."). MODE "claim": adopt the programs of a former master (another kit version:
	restart); "verify": start only what is not running. Never raises."""
	if suspension.active():
		return [suspension.notice()]
	if os.environ.get(OFF_ENV) == "1":
		return []
	try:
		lock = master_lock.read_lock() if lock is None else lock
		me = identity.owner_of(lock or {})
		services = registered()
	except Exception as ex:
		return ["services: not checked (%s)" % _short(ex)]
	if not me:
		return ["services: not checked (no verified master)"] if services else []
	lines = []
	for svc in services:
		try:
			text = _take_one(svc, me, mode)
		except PC.state_files().LockTimeout:
			text = "busy (another claim checks it); checked again by the task loop"
		except Exception as ex:
			text = "check failed (%s); the claim goes on" % _short(ex)
		if text:
			lines.append("service %s: %s" % (svc.name, text))
	return lines


def _take_one(svc, me, mode):
	"""Take the service SVC over for the owner ME; return its line, or None for a service the project does not use."""
	if suspension.active() or held(svc.name):
		return "stopped on purpose"
	if not svc.enabled():
		return "off (switched off in the configuration)"
	if not svc.used():
		return None
	with PC.state_files().locked(_record_path()):	# one take-over at a time: two claims never start two programs
		if (master_lock.read_lock() or {}).get("fence_token") != me["fence"]:
			return "left to the newer master"
		recs = _read_to_change()
		rec = recs.get(svc.name) if isinstance(recs.get(svc.name), dict) else {}
		st = svc.check()
		if (master_lock.read_lock() or {}).get("fence_token") != me["fence"]:	# the check took its time
			return "left to the newer master"
		state, pid, owner = st["state"], st.get("pid"), _owner(st, rec)
		if state == "foreign":
			return "%s; left alone" % st.get("detail", "served by another project")
		if state == "stopped":
			return "stopped on purpose (%s); not started" % st.get("detail", "by hand")
		if state == "unknown":
			return "not confirmed (%s); left alone" % (st.get("detail") or "pid %s" % pid)
		if not svc.managed:
			if state == "alive":
				return "running (pid %s) for %s" % (pid, _label(owner))
			return "not running" + (" (%s)" % st["detail"] if st.get("detail") else "")
		if state == "alive":
			if identity.same_session(owner, me):
				_save(recs, svc.name, me, pid)
				return "running (pid %s), owned by this session" % pid
			if mode != "claim":
				return "running (pid %s) for %s; left alone until the next claim" % (pid, _label(owner))
			if home.install_pending():
				return "running (pid %s) for %s; restart postponed: an install is running" % (pid, _label(owner))
			if rec.get("pid") == pid and rec.get("kit") == home.kit_version():
				_save(recs, svc.name, me, pid, adopted=True)
				return "running (pid %s), adopted for this session (was %s)" % (pid, _label(owner))
			svc.stop()
			return _start(svc, recs, me, "restarted for this session (pid %s -> %%s, was %s)" % (pid, _label(owner)))
		if home.install_pending():
			return "not running; start postponed: an install is running"
		return _start(svc, recs, me, "started (pid %s)")


def _start(svc, recs, me, done):
	"""Start SVC for ME and record it; return DONE with the new pid, or the failure line."""
	try:
		svc.start(start_env(me))
	except Exception as ex:
		return "start failed (%s); the claim goes on" % _short(ex)
	st = svc.check()
	if st["state"] != "alive":
		return "start failed (state %s after the start); the claim goes on" % st["state"]
	_save(recs, svc.name, me, st.get("pid"), kit=home.kit_version(), adopted=False)
	return done % st.get("pid")


def _save(recs, name, owner, pid, **extra):
	"""Store the owner and pid of service NAME (caller holds the record lock)."""
	rec = recs.get(name) if isinstance(recs.get(name), dict) else {}
	if rec.get("owner") != owner or rec.get("pid") != pid:
		rec.update(owner=owner, pid=pid, since=time.time())
	if name not in KIT_NAMES and extra.get("adopted") is False:
		rec.update(stop_v=1, lstart=PC.process_start(pid, fresh=True) if pid else None)
	rec.update(extra)
	recs[name] = rec
	_write(recs)


# ---- task loop: restart a dead service ----

def loop_step(now=None, post=None):
	"""One task-loop round: start a managed service that died, for the current master, with back-off (BACKOFF_SECONDS within an
	hour, then one report). Never after a stop on purpose, during an install or for a stale fence. POST(text) -> inbox; returns the
	lines posted."""
	if suspension.active():
		return []
	if os.environ.get(OFF_ENV) == "1":
		return []
	now = time.time() if now is None else now
	lock = master_lock.read_lock() or {}
	me = identity.owner_of(lock)
	if not me or processes.owner_state(lock) != "alive" or home.install_pending():
		return []
	out = []
	try:
		with PC.state_files().locked(_record_path(), wait=0):
			try:
				recs = _read_to_change()
			except OSError:	# the next round reads it again
				return []
			tick = recs.get("_tick") if isinstance(recs.get("_tick"), dict) else {}
			if 0 <= now - (tick.get("time") or 0) < TICK_SECONDS:
				return []
			recs["_tick"] = {"time": now}
			_write(recs)
			for svc in registered():
				if not (svc.managed and svc.enabled() and svc.used()):
					continue
				line = _heal(svc, recs, me, now)
				if line:
					out.append("service %s: %s" % (svc.name, line))
	except PC.state_files().LockTimeout:
		return []
	for text in out:
		try:
			(post or _post)(text, lock)
		except Exception:
			pass
	return out


def _heal(svc, recs, me, now):
	"""Restart SVC when it died; return the line to post, or None."""
	if suspension.active() or held(svc.name):
		return None
	if (master_lock.read_lock() or {}).get("fence_token") != me["fence"]:
		return None
	st = svc.check()
	rec = recs.get(svc.name) if isinstance(recs.get(svc.name), dict) else {}
	if st["state"] != "dead":
		return None
	tries = [t for t in rec.get("restarts") or () if isinstance(t, (int, float)) and 0 <= now - t < 3600]
	if len(tries) >= len(BACKOFF_SECONDS):
		if rec.get("gave_up"):
			return None
		rec.update(gave_up=now)
		recs[svc.name] = rec
		_write(recs)
		return "stopped %d times within an hour; not restarted again (start it by hand)" % len(tries)
	if tries and now - max(tries) < BACKOFF_SECONDS[len(tries)]:
		return None
	if (master_lock.read_lock() or {}).get("fence_token") != me["fence"]:	# the check can take long: a new master starts its own
		return None
	rec.update(restarts=tries + [now], gave_up=None)
	recs[svc.name] = rec
	_write(recs)
	try:
		svc.start(start_env(me))
	except Exception as ex:
		return "was not running; restart failed (%s)" % _short(ex)
	st = svc.check()
	if st["state"] != "alive":
		return "was not running; restart failed (state %s)" % st["state"]
	_save(recs, svc.name, me, st.get("pid"), kit=home.kit_version(), adopted=False)
	return "was not running; restarted for %s (pid %s)" % (_label(me), st.get("pid"))


def _post(text, lock):
	"""Post TEXT to the master inbox, bound to the fence of LOCK."""
	from smk.session import inbox
	inbox.post("services", text, quiet=True, owner=lock)


# ---- procs / status-all ----

def status_lines():
	"""One line per used service with its state, pid and owner, for `procs` and `status-all`. Never raises."""
	if suspension.active():
		return []
	if os.environ.get(OFF_ENV) == "1":
		return []
	try:
		recs, me = _read(), identity.owner_of(master_lock.read_lock() or {})
		services = registered()
	except Exception as ex:
		return ["services: unavailable (%s)" % _short(ex)]
	lines = []
	for svc in services:
		try:
			if held(svc.name):
				lines.append("service %s: stopped on purpose" % svc.name)
				continue
			if not svc.enabled():
				lines.append("service %s: off (configuration)" % svc.name)
				continue
			if not svc.used():
				continue
			st = svc.check()
			owner = _owner(st, recs.get(svc.name) if isinstance(recs.get(svc.name), dict) else {})
			if st["state"] == "alive":
				mine = " = this master" if me and (identity.same_session(owner, me) or (not svc.managed and (owner or {}).get("fence") == me["fence"])) else ""
				text = "running pid %s%s, owner %s%s" % (st.get("pid"), ", " + st["detail"] if st.get("detail") else "", _label(owner), mine)
			else:
				text = st["state"] + (" (%s)" % st["detail"] if st.get("detail") else "")
			lines.append("service %s: %s" % (svc.name, text))
		except Exception as ex:
			lines.append("service %s: unavailable (%s)" % (svc.name, _short(ex)))
	return lines

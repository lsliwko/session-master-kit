"""The SessionStart hook and the resume of a restarted master."""
import os
import time

from smk.base.binding import for_master
from smk.agents import overview
from smk.hooks import common
from smk.pluginhost import loader
from smk.providers.protocol import audit_ids
from smk.search import rg_ignore
from smk.session import handover
from smk.session import home
from smk.session import inbox
from smk.session import listener
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import tier_notice
from smk.session.home import P
from smk.base.flat import submod as _submod


def resume_master(data):
	"""Give a restarted or resumed master session its role back: the hook payload DATA carries the session id of the lock and the process
	of the lock is proven dead. Returns the line for the session, or None when nothing changed. Hook input of a sub-agent (it carries the
	session id of its main session) never claims."""
	import contextlib
	import io
	sid, lock = data.get("session_id"), master_lock.read_lock() or {}
	if not isinstance(sid, str) or not sid.strip() or lock.get("session_id") != sid or data.get("agent_id") or P.hook_agent_id(data) \
	   or P.transcript_agent_id(str(data.get("transcript_path") or "")) or processes.owner_state(lock) != "dead":
		return None
	try:
		with contextlib.redirect_stdout(io.StringIO()):	# the stdout of a hook is its JSON answer
			me, start, prov, _prev = master_lock.take_lock(lock.get("name"), session_id=sid)	# inside a hook: no hints, little time
			overview.adopt(lock.get("name"))
			from smk.jobqueue import machine_runs
			for_master(machine_runs, _submod).register(lock.get("name"), me, start, prov)
	except (Exception, SystemExit):	# refused, or stopped after the lock was written: the lock tells
		pass
	new = master_lock.read_lock() or {}
	if new.get("fence_token") == lock.get("fence_token") or new.get("session_id") != sid or new.get("pid") != processes.session_pid():
		return None
	return ("Master role: RECLAIMED. This session was restarted (same session id, its old process %s is gone) and is MASTER `%s` again: pid %s, fence #%s."
	        % (lock.get("pid"), new.get("name"), new.get("pid"), new.get("fence_token")))


def service_lines():
	"""After a compaction or a resume of the master session: verify its services and start only what is not running (no restart of
	a running program). [] for any other session; never raises."""
	try:
		if master_lock.master_blocks(processes.session_pid()):
			return []
		from smk.session import services
		return services.take_over("verify")
	except Exception:
		return []


def _host(data, protocol):
	"""Provider of the host of this SessionStart call, or None."""
	if "transcript_path" in data:	# Codex SessionStart has no turn_id and reads as the default protocol; its transcript is a rollout file or null
		codex, path = P.protocol_owner("codex"), data["transcript_path"]
		if codex and (path is None or os.path.basename(str(path)).startswith(codex.SESSION_KEY_PREFIX)):
			return codex
	return P.protocol_owner(protocol)


def _imported_at_start(data, protocol):
	"""Real paths of the files the host loads through an import of an instruction file in its project folder or above.

	Empty for a host without imports or without a project folder variable. A file outside the folder of the importing file does not
	count: a host may ask before it loads one.
	"""
	owner = _host(data, protocol)
	if not owner or not owner.INSTRUCTION_IMPORTS or os.environ.get("DEVIN_PROJECT_DIR"):
		return set()
	folder = next((os.environ[k] for k in owner.PROJECT_DIR_ENVS if os.environ.get(k)), None)
	loaded = set()
	while folder:
		root = os.path.join(os.path.realpath(folder), "")
		for name in owner.INSTRUCTION_FILES:
			found = []
			handover._start_imports(os.path.join(folder, name), set(), found)
			loaded.update(p for p in map(os.path.realpath, found[1:]) if p.startswith(root))
		parent = os.path.dirname(folder)
		folder = parent if parent != folder else None
	return loaded


def _session_project(data, protocol):
	"""Key of the registered project a session belongs to for its whole life: the folder in the host's project variable of this call,
	else home for the session of the master lock, else the folder of the hook input (it can follow a `cd`)."""
	owner = _host(data, protocol)
	folder = next((os.environ[k] for k in (owner.PROJECT_DIR_ENVS if owner else ()) if os.environ.get(k)), None)
	if not folder:
		sid = data.get("session_id")
		if sid and (master_lock.read_lock() or {}).get("session_id") == sid:
			return "home"
		folder = common._hook_cwd(data)
	return home.PROJECTS.on_disk(folder) or "home"


def _first_of_start(data):
	"""False for a second call of one session start within 10 s: Devin also runs the session hook of `.claude/settings.json`."""
	key, now, seen = "%s %s" % (data.get("session_id"), data.get("source")), time.time(), []

	def note(rows):
		"""Return None for a key noted in the last 10 seconds, else the recent rows with it noted now."""
		seen.extend(k for k in rows if k == key and now - rows[k] < 10)
		return None if seen else dict({k: t for k, t in rows.items() if now - t < 10}, **{key: now})
	try:
		locking.locked_json_update(os.path.join(home.STATE, "session-starts.json"), note)
	except OSError:	# better twice than never
		return True
	return not seen


def session_hook():
	"""10.1.0 / 10.4.0: SessionStart hook. Fires session_start plugin event + on_session_start callbacks.

	A restarted master session gets its role back first (resume_master). With source `compact` the master state is added back
	(compaction_reinject_text) for the master session.
	"""
	raw = common._read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	from smk.base import suspension
	if suspension.active():
		P.emit_context_injection(proto, "SessionStart", suspension.notice())
		return 0
	if os.environ.get("DEVIN_PROJECT_DIR") and data.get("session_id") and not _first_of_start(data):
		return 0
	source = data.get("source") if isinstance(data.get("source"), str) else ""
	extra = [resume_master(data)]	# before anything that elects a new master
	sub = data.get("agent_id") or P.hook_agent_id(data)	# inside a sub-agent
	if not sub:
		if source in ("startup", "clear", "compact"):
			tier_notice.reset(home.STATE, audit_ids(data)[0])
		inbox.recover_archive()
		rg_ignore.session_shell(os.environ)
	if source != "compact" and not sub:
		try:
			from smk.upkeep import system_optimisations
			extra.append(for_master(system_optimisations, _submod).session_line())	# opt-in, time-limited, fails open
		except Exception:
			pass
	agent_of = os.environ.get("SESSION_MASTER_PROJECT_ID")	# set for a launched agent; read per call: a served hook keeps the server's modules
	if home.PROJECTS and not sub and agent_of != "home" and not os.environ.get("SMK_AGENT_JOB"):	# a launched agent needs no handover
		try:
			own = agent_of or _session_project(data, proto)
		except Exception:	# a session never ends up without a handover
			own = "home"
		try:
			loaded = _imported_at_start(data, proto)
		except Exception:	# loaded twice is better than not at all
			loaded = set()
		extra.append(home.PROJECTS.handovers(handover.HANDOVER, own if own in home.PROJECTS.rows else "home", loaded))
	if not sub and source != "compact":
		try:
			from smk.install import install_check
			extra.append(for_master(install_check, _submod).differ_line(home.KIT_DIR, home.KIT_REL))
		except Exception:
			pass
	loader.plugin_hook_event("session_start", data)
	if not sub and not master_lock.master_blocks(processes.session_pid()):
		extra.append(listener.state_line())
	if source == "compact" and os.environ.get("SMK_REVIEW_FAULTS"):
		from smk.agents import review_run
		extra.append(review_run.compaction_text())
	if source == "compact" and not sub:
		try:
			extra.append(common.compaction_reinject_text(data))
		except Exception:
			pass
	if not sub and (source == "compact" or extra[0]):
		extra.extend(service_lines())
	common._context_hook("session", "SessionStart", source, data, protocol=proto, extra=extra)
	return 0

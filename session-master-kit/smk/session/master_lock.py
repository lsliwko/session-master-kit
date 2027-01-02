"""The master lock file: fence token, guard, claim of the role and the sessions of a project."""
import glob
import json
import os
import re
import subprocess
import sys
import time

from smk.ledger import access
from smk.base.errors import KitError
from smk.base import timefmt
from smk.project import config as project_config
from smk.session import home
from smk.session import locking
from smk.session import processes
from smk.session import running
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


LOCK = os.path.join(home.STATE, "master.json")
GUARD = LOCK + ".flock"
FENCE_FILE = os.path.join(home.STATE, "master-fence.token")
INBOX = os.path.join(home.STATE, "master-inbox.jsonl")
CURSOR = os.path.splitext(INBOX)[0] + ".cursor"


UNREADABLE_LOCK_NAME = "unreadable master lock"


def read_lock():
	"""Return the master lock dictionary, None when there is no lock file, or a placeholder marked `unreadable` for a corrupt one."""
	try:
		with locking._open_retry(LOCK) as f:
			lock = json.load(f)
		if isinstance(lock, dict) and lock:
			if home.PROJECTS:
				lock.setdefault("project_id", "home")
			return lock
	except FileNotFoundError:
		return None
	except (OSError, ValueError):
		pass
	return {"name": UNREADABLE_LOCK_NAME, "pid": None, "unreadable": True}


def lock_unreadable(lock):
	"""10.8.1: True for read_lock()'s placeholder of a corrupt/empty master.json (no process facts at all)."""
	return isinstance(lock, dict) and bool(lock.get("unreadable")) and lock.get("pid") is None


def backup_unreadable_lock():
	"""10.8.1: move a corrupt master.json aside (master.json.corrupt-<ts>) so `claim` can write a fresh lock. -> backup path or None."""
	dst = "%s.corrupt-%s" % (LOCK, time.strftime("%Y%m%d-%H%M%S"))
	try:
		locking._replace_retry(LOCK, dst)
		return dst
	except FileNotFoundError:
		return None


def write_lock(data):
	"""Atomically write the master lock file."""
	if home.PROJECTS:
		data.setdefault("project_id", "home")
	locking._write_json_atomic(LOCK, data, indent=1)	# 10.8.1: unique tmp + fsync + replace_retry


def current_fence_token():
	"""Return the current monotonic master fencing token (int >= 0)."""
	lock = read_lock()
	if isinstance(lock, dict) and lock.get("fence_token") is not None:
		try:
			return int(lock["fence_token"])
		except (TypeError, ValueError):
			pass
	try:
		with open(FENCE_FILE) as f:
			return int(f.read().strip() or 0)
	except Exception:
		return 0


_FENCE_RE = re.compile(rb'"(?:actor_)?fence(?:_token)?":\s*"?(\d{1,15})\b')


def _recorded_fence_token():
	"""Return the highest fence token found in the files that record one (0 = none): the master lock and its backups, the other state
	files, the inbox, the plugins' state, the JSONL ledgers next to the task ledger, and the archives. Reads the raw bytes, so a damaged
	file counts too; an unreadable file is skipped."""
	state = glob.escape(os.path.dirname(os.path.abspath(FENCE_FILE)))
	docs = glob.escape(os.path.dirname(os.path.abspath(access.current(_submod).ledger_path())))
	top = 0
	for pattern in (glob.escape(LOCK) + "*", os.path.join(state, "*.json"), os.path.join(state, "master-inbox*.jsonl"),
	                os.path.join(state, "archive", "*.jsonl"), os.path.join(state, "plugins", "*", "*.json"),
	                os.path.join(docs, "*.jsonl"), os.path.join(docs, "archive", "*.jsonl")):
		for path in glob.glob(pattern):
			try:
				with locking._builtins_open(path, "rb") as f:
					for line in f:
						top = max([top] + [int(n) for n in _FENCE_RE.findall(line)])
			except OSError:
				continue
	return top


def _next_fence_token(old_lock=None):
	"""Allocate and persist the next strictly monotonic fencing token (caller holds GUARD lock). Without a valid number in the fence
	file it goes on after the highest recorded token; raises OSError when the fence file exists but cannot be read."""
	try:
		with locking._open_retry(FENCE_FILE, "rb") as f:
			raw = f.read().strip()
	except FileNotFoundError:
		raw = None
	if raw is not None and re.match(rb"\d{1,15}$", raw):
		cur = int(raw)
	else:
		cur = _recorded_fence_token()
		if raw is not None:
			print("WARNING: %s holds no valid number; going on after the highest recorded fence token, %d" % (FENCE_FILE, cur), file=sys.stderr)
	if isinstance(old_lock, dict) and old_lock.get("fence_token") is not None:
		try:
			cur = max(cur, int(old_lock["fence_token"]))
		except (TypeError, ValueError):
			pass
	nxt = cur + 1
	P.write_atomic(FENCE_FILE, str(nxt))	# 10.8.1: fsync + replace_retry
	return nxt


def _claim_state():
	"""Record the project as the owner of its state folder before the lock is written. When another project of the same name owns the folder
	found at start-up, the same command runs again as a child process, which finds the folder of this project."""
	folder, other = P.claim_state_dir(home.PROJECT, home.CONFIG, home.STATE)
	if other:
		print(P.shared_state_warning(home.PROJECT, folder, other), file=sys.stderr)
	if PC.path_key(folder) != PC.path_key(home.STATE):
		raise KitError(code=subprocess.call([sys.executable] + (["-I"] if sys.flags.isolated else []) + [os.path.join(home.KIT_DIR, "master.py")] + sys.argv[1:]))


def _same_session(lock, ids):
	"""True when LOCK is a named lock of a process proven dead and IDS (session_ids()) are those of the same host session: equal non-empty
	session id and provider, and the same thread id (or none on both sides)."""
	return bool(lock.get("name") and ids.get("session_id") and ids.get("provider")
	            and all(lock.get(k) == ids.get(k) for k in ("session_id", "provider", "thread_id"))
	            and processes.owner_state(lock) == "dead")


def take_lock(name, session_id=None):
	"""Make the calling session the master under `name`: the guard, the fence token and the lock, without the start-up hints.

	Under the guard lock: moves a corrupt lock aside, refuses when the previous owner cannot be verified or the fence token
	is stale, records still-running older masters and writes the lock with a new fence token. Raises KitError when the session
	process is unknown. With SESSION_ID (resume_master) it takes only a lock of that same host session whose process is dead.
	Returns (pid, start time, provider, the older masters still running).
	"""
	me, prov = processes.session_pid_and_provider()
	if not me or me == os.getpid():
		if processes.walk_unreadable():
			raise KitError("cannot find this session's agent process: the process table cannot be read here. A restricted or sandboxed "
			               "terminal does not permit `ps`. Run the claim in a terminal without restrictions (in an agent: approve running "
			               "the command outside its sandbox).")
		raise KitError("cannot find this session's agent process. Retry with host process access or a verified SESSION_MASTER_PID. Session IDs alone do not prove ownership.")
	from smk.base import suspension
	if session_id and suspension.active():
		raise KitError(suspension.ERROR)
	_claim_state()
	main = P.main_checkout(home.PROJECT)
	if main and os.path.isfile(os.path.join(main, "session-master-kit", "master.py")):
		print("WARNING: %s is a git worktree; the main checkout is %s and has its own master lock and inbox." % (home.PROJECT, main), file=sys.stderr)
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	start, ids = processes.proc_start_time(me), processes.session_ids(me)	# facts of this session: looked up before the guard
	if session_id:
		ids["session_id"] = session_id
	with open(GUARD, "a+") as g:
		locking.lock_ex(g)
		old = read_lock() or {}
		if session_id and not _same_session(old, ids):	# checked under the guard: of two processes with one session id the first wins
			raise KitError("the master lock does not belong to an ended process of this session. Lock unchanged.")
		if lock_unreadable(old):	# 10.8.1: a corrupt master.json holds no owner facts; an explicit claim moves it aside
			bak = backup_unreadable_lock()
			print("master lock was unreadable -> moved to %s; writing a new lock" % (bak or "(already gone)"), file=sys.stderr)
			old = {}
		if processes.owner_state(old) == "unknown":
			raise KitError("master ownership UNKNOWN: cannot verify the prior process. Retry with host process access. Lock unchanged.")
		if not start or start == "0":
			raise KitError("cannot verify this session's process start time. Lock unchanged.")
		expected = os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if expected and expected != str(current_fence_token()):
			raise KitError("stale fence: master changed before claim. Lock unchanged.")
		prev = [p for p in old.get("previous", []) if processes.owner_state(p) in ("alive", "unknown")]
		if old.get("pid") and old.get("pid") != me and processes.owner_state(old) == "alive":
			prev.insert(0, {k: old.get(k) for k in ("name", "pid", "since", "session_id", "socket", "lstart", "title", "provider")})
		prev = [p for p in prev if p.get("pid") != me]
		try:
			fence = _next_fence_token(old)
		except OSError as ex:
			raise KitError("cannot read or write the fence token (%s). Lock unchanged." % ex)
		write_lock({"name": name, "pid": me, "lstart": start, "fence_token": fence, "since": timefmt.format_local(), "previous": prev, **ids})
		stored_name = None
		if not suspension.active() and not session_id and "project_name" not in home.CONFIG:
			stored_name = project_config.save_project_name(home.PROJECT, home.KIT_DIR, create_only=True)
	print(f"MASTER = {name} (pid {me}, fence #{fence}" + (f", provider {prov}" if prov else "") + ")")
	if stored_name:
		project_name, settings_path = stored_name
		home.CONFIG["project_name"] = project_name
		if home.PROJECTS:
			home.PROJECTS.rows["home"]["name"] = project_name
		print(f"Stored project name {project_name!r}. Change project_name in {settings_path}.")
	if suspension.active():
		return me, start, prov, prev
	signals.emit("master_claim", name=name, pid=me, fence_token=fence, previous_master=old.get("name") if old.get("pid") != me else None,
	             older_sessions=[p.get("name") for p in prev], lock_path=LOCK, inbox_path=INBOX)	# 10.1.0
	return me, start, prov, prev


_HUB = re.compile(r"(?:^|[\s/\\])agy(?:\.exe)?\s+--hub(?:\s|$)")
_AGENT_MARK = re.compile(r"(?:^|[\s\0])SMK_AGENT_(JOB|RUN)=([^\s\0]*)")


def _agent_process(row, finished=frozenset()):
	"""True when the environment of the process of ROW marks a started agent: it holds also when no record names it (any more).
	A job name alone does not count once the registry holds that job as finished (FINISHED): a session started from such a shell
	is a session again."""
	text = PC.process_environment(row["pid"], row["cmd"])
	marks = _AGENT_MARK.findall(text[len(row["cmd"]):] if text.startswith(row["cmd"]) else text)
	return any(kind == "RUN" or value not in finished for kind, value in marks)


def repo_sessions():
	"""Live agent sessions (Claude, Gemini/Antigravity, GPT/Codex) working in this repo: [(age_seconds, pid)], youngest first. A session
	in a nested project with its own kit belongs to that project. Processes of started agents (and their children) are no sessions."""
	found, rows = [], processes.proc_rows()
	entries = running.read_procs()
	by_pid = {r["pid"]: r for r in rows}
	ended = {e.get("agent"): bool(e.get("done") or e.get("ended")) for e in entries if e.get("kind") == "agent"}	# the last run counts
	finished = {job for job, over in ended.items() if over}
	launched = {pid for e in entries if not e.get("done")
	            for pid, start in ((e.get("launcher_pid"), e.get("launcher_lstart")), (e.get("worker_pid"), e.get("worker_lstart")))
	            if type(pid) is int and pid > 1 and pid in by_pid and (not start or processes.same_start(start, by_pid[pid]["start"]))}
	for r in rows:
		if not processes.is_agent_session_cmd(r["cmd"]) or _HUB.search(r["cmd"]):	# a hub serves the window: it is no session
			continue
		up, hops = r, 0
		while up and up["pid"] not in launched and up["ppid"] > 1 and hops < 30:
			up, hops = by_pid.get(up["ppid"]), hops + 1
		if up and up["pid"] in launched:
			continue
		cwd = processes.proc_cwd(r["pid"])
		if (cwd and home.under(cwd, home.REPO) and not home._in_nested_project(cwd)) or P.cmd_mentions_repo(r["cmd"], home.REPO):
			if _agent_process(r, finished):
				continue
			found.append((r["age"], r["pid"]))
	return sorted(found)


def live_lock(locked=False, record=True):
	"""The live master lock; with no live master, ELECT the youngest repo session and record it.

	RECORD=False only names the session that would be elected (nothing is written: no lock, no fence counter)."""
	lock = read_lock()
	if lock and processes.owner_state(lock) != "dead":
		return lock
	from smk.base import suspension
	if suspension.active():
		return None
	def _elect():
		"""Elect the youngest repo session as master when the lock is missing or dead; returns the lock (runs under the guard)."""
		lk = read_lock()
		if lk and processes.owner_state(lk) != "dead":
			return lk
		sessions = repo_sessions()
		if not sessions:
			return None
		for _age, pid in sessions:
			start = processes.proc_start_time(pid)
			if (start and start != "0") or PC.pid_alive(pid) is not False:
				break
		else:
			return None	# every candidate ended meanwhile
		if not start or start == "0":
			return {"name": "unverified election candidate", "pid": None}
		if not record:
			return {"name": None, "pid": pid, "lstart": start, "elected": True, "previous": [], "dead": []}
		dead = [{"name": lk.get("name"), "pid": lk.get("pid"), "since": lk.get("since")}] if lk and lk.get("pid") else []
		try:
			fence = _next_fence_token(lk)
		except OSError:	# an unreadable fence file: ownership stays unknown, nothing is written
			return {"name": "unverified election candidate", "pid": None}
		lk = {"name": None, "pid": pid, "lstart": start, "fence_token": fence, "since": timefmt.format_local(), "elected": True,
		      "previous": [p for p in (lk or {}).get("previous", []) if processes.owner_state(p) in ("alive", "unknown") and p.get("pid") != pid],
		      "dead": dead}
		write_lock(lk)
		return lk
	if locked or not record:
		return _elect()
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	with open(GUARD, "a+") as g:
		locking.lock_ex(g)
		return _elect()


def lock_label(lock):
	"""Display name of the lock owner (an unnamed elected session is labelled by pid)."""
	return lock.get("name") or f"UNNAMED pid {lock['pid']} (elected youngest session; it must run `claim NAME`)"


def master_blocks(me, session_id=None, fence_token=None, locked=False):
	"""Return the master's label if a live master other than `me` exists, or if session_id/fence_token is stale."""
	lock = read_lock()
	state = processes.owner_state(lock)
	if state in ("none", "dead"):
		lock = live_lock(locked=locked)
		state = processes.owner_state(lock)
	if not lock:
		token = fence_token if fence_token is not None else os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if token is not None and str(token).strip():
			return "stale fence (no live master, claim before writing)"
		return None
	if lock_unreadable(lock):	# 10.8.1: name the fix instead of a dead end
		return ("UNKNOWN (master lock %s is unreadable; the master session runs `master.py claim NAME` to move it aside and "
		        "write a new lock)" % LOCK)
	if state != "alive":
		return "UNKNOWN (cannot verify master process, retry with host process access)"
	mismatch = owner_mismatch(lock, me, session_id, fence_token)
	if mismatch == lock_label(lock) and processes.walk_unreadable():
		return "UNKNOWN (process list unreadable: cannot tell whether this session is the master, retry)"
	return mismatch


def verify_owner_fence(expected):
	"""Verify a background operation's captured owner under GUARD, without electing or borrowing a session identity."""
	lock = read_lock() or {}
	if not (isinstance(expected, dict) and lock.get("pid") and lock.get("lstart") not in (None, "", "0")
	        and type(lock.get("fence_token")) is int and lock["fence_token"] > 0
	        and all(lock.get(k) == expected.get(k) for k in ("pid", "lstart", "fence_token"))
	        and processes.owner_state(lock) == "alive"):
		raise KitError("BLOCKED (master lock): recurring owner fence changed or cannot be verified; start the operation again from the master session")
	return lock


def owner_mismatch(lock, me, session_id=None, fence_token=None):
	"""Apply the same identity and fence checks to status and protected writes."""
	cur_fence = lock.get("fence_token")
	raw_ft = fence_token if fence_token is not None else os.environ.get("SESSION_MASTER_FENCE_TOKEN")
	if raw_ft is not None and str(raw_ft).strip() != "" and cur_fence is not None:
		try:
			if int(raw_ft) != int(cur_fence):
				return f"{lock_label(lock)} (stale fence #{raw_ft}, current #{cur_fence})"
		except (TypeError, ValueError):
			return f"{lock_label(lock)} (invalid fence token {raw_ft!r}, current #{cur_fence})"
	sid = session_id or os.environ.get("SESSION_MASTER_SESSION_ID")
	fork_sid, thread = P.env_fork_ids(lock.get("provider"))	# hosts whose forks share one session id (Provider.fork_ids)
	sid = sid or fork_sid
	if thread and lock.get("thread_id") and thread != lock["thread_id"]:
		return f"{lock_label(lock)} (thread mismatch; fence #{cur_fence or 0})"
	if sid and lock.get("session_id") and str(sid) != str(lock["session_id"]):
		return f"{lock_label(lock)} (session_id mismatch; fence #{cur_fence or 0})"
	if lock["pid"] != me:
		return lock_label(lock)
	return None


def session_owner_name(me):
	"""Session name for a claude PID from the master lock (master or one of its `previous`), else 'session-pid-N'."""
	lock = read_lock() or {}
	if lock.get("pid") == me and lock.get("name"):
		return lock["name"]
	for p in lock.get("previous", []) + lock.get("dead", []):
		if p.get("pid") == me and p.get("name"):
			return p["name"]
	return f"session-pid-{me}"

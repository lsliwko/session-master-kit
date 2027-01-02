"""Coordination of the master sessions of ALL projects on one machine (session-master kit submodule, lazy-loaded by master.py).

Shared files in <state root>/machine (providers.state_root), the same for every project and provider:
  projects.json  Project and state folders by stable project ID, retained between master sessions.
  masters.json  {"masters": [entry]}: one entry per project, written by `claim`. An entry counts while its process lives and the lock of
                its state folder still names that process.
  heavy.json    {"slots": [slot], "queue": [ticket]}: the heavy runs that run now and those that wait, first come first served.
Every change is one locked, atomic state_files.update_json; a damaged file is copied aside and starts empty.

Commands:
  master.py heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS | --no-wait] -- COMMAND...
  master.py heavy start --what TEXT [--minutes N] [--quiet] [--wait SECONDS], heavy end [ID], heavy list [--json]
  master.py machine [--json]

A `run` slot belongs to the runner and its command and is free when both processes are gone. A `start` slot belongs to the session that
made it; it is stale, and may be taken, when that process is gone or when it lasts longer than twice its announced time. A quiet run
(benchmark) starts only alone, and nothing starts beside it: no heavy run, and no agent by the task loops of other projects.

Each time a run starts to wait, starts or ends, every other live master gets one inbox post.

Config (project config file):
  "machine": {"max_heavy_runs": 1, "max_agents": 0, "heavy_commands": []}
  heavy_commands = regular expressions; the command hook blocks a matching command outside `heavy run` while another project holds a slot.

A session whose state folder is set by the environment is isolated: it takes part only when SESSION_MASTER_STATE_ROOT is set too.
"""
import json
import os
import re
import subprocess
import sys
import time
from smk.base import reuse
from smk.base import timefmt
from smk.project import agent_env
from smk.session import observations
from smk.base.errors import KitError

M = globals().get("M")	# supplied by master._submod

MASTERS, HEAVY = "masters.json", "heavy.json"
RUN_ENV = "SESSION_MASTER_HEAVY_RUN"	# id of the slot a command runs under: a heavy run inside it takes no second slot
EXIT_BUSY = 75	# the slot was not free (--no-wait, --wait over, heavy start)
START_MINUTES = 60.0	# announced time of `heavy start` without --minutes
_POLL = 0.5	# seconds between two looks of a waiting run
_DEEP = 10.0	# seconds between two looks that also compare the start times of running processes
USAGE = ("usage: master.py heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS | --no-wait] -- COMMAND...\n"
         "       master.py heavy start --what TEXT [--minutes N] [--quiet] [--wait SECONDS]\n"
         "       master.py heavy end [ID] | heavy list [--json]\n"
         "       master.py machine [--json]\n")


# ---- settings and files ----

def settings():
	"""Return the "machine" settings of the project config; a missing or invalid value is replaced by its default."""
	raw = M.CONFIG.get("machine")
	raw = raw if isinstance(raw, dict) else {}

	def whole(key, default):
		"""Return the whole number under KEY when it is at least DEFAULT, else DEFAULT."""
		value = raw.get(key)
		return value if type(value) is int and value >= default else default

	commands = raw.get("heavy_commands")
	return {"max_heavy_runs": whole("max_heavy_runs", 1), "max_agents": whole("max_agents", 0),
	        "heavy_commands": [c for c in commands if isinstance(c, str) and c] if isinstance(commands, list) else []}


def folder():
	"""Return the shared folder, or None for a session that is isolated by the environment."""
	if M.P.env_state_dir() and not os.environ.get("SESSION_MASTER_STATE_ROOT"):
		return None
	return os.path.join(M.P.state_root(), M.P.MACHINE_FOLDER)


def _read(name):
	"""Return the content of the shared file NAME ({} when it is missing or damaged)."""
	root = folder()
	return M.PC.state_files().read_json(os.path.join(root, name), {}, dict) if root else {}


def _update(name, fn, **kw):
	"""Change the shared file NAME under its lock with FN(state)."""
	return M.PC.state_files().update_json(os.path.join(folder(), name), fn, **kw)


def _rows(state, key):
	"""Return the well-formed entries of the list KEY in STATE."""
	rows = state.get(key)
	return [r for r in rows if isinstance(r, dict) and type(r.get("pid")) is int and isinstance(r.get("project"), str)
	        and isinstance(r.get("state"), str)] if isinstance(rows, list) else []


def _is_own(entry):
	"""Return True when ENTRY (master, slot or ticket) belongs to this project."""
	return M.PC.path_key(os.path.realpath(entry["state"])) == M.PC.path_key(os.path.realpath(M.STATE))


def _gone(pid, start, deep=True):
	"""Return True when the process PID with the start time START is proven gone. Without DEEP the start time of a running process is not
	compared, which costs no process-table read."""
	running = M.PC.pid_running(pid)
	if running and not deep:
		return False
	if M.owner_state({"pid": pid, "lstart": start}) != "dead":
		return False
	return not running or M.proc_row(pid) is not None	# a process missing only in a cached process table is not gone


def _name(entry):
	"""Return the folder name of the project of ENTRY."""
	return os.path.basename(M.PC.strip_trailing_sep(entry["project"])) or entry["project"]


def register_project(project, state):
	"""Publish an owned installation after a successful install or claim. Registration is independent of process lifetime."""
	if not folder() or not state:
		return
	project, state = os.path.realpath(project), os.path.realpath(state)
	if M.P.state_owner(state) != project:
		return
	key = M.P.project_id(project)
	try:
		_update("projects.json", lambda rows: {**rows, key: {"project": project, "state": state}}, wait=5)
	except OSError as ex:
		print("WARNING: dashboard project registration failed (%s). Retry with claim." % ex, file=sys.stderr)


def projects():
	"""Yield valid installations, including live masters that predate persistent registration."""
	rows = _read("projects.json")
	legacy = {e["project_id"]: e for e in _rows(_read(MASTERS), "masters")
	          if isinstance(e.get("project_id"), str) and e["pid"] > 0}
	for key, row in {**legacy, **rows}.items():
		if not isinstance(row, dict):
			continue
		project, state = row.get("project"), row.get("state")
		if not all(isinstance(p, str) and "\0" not in p and os.path.isabs(p) for p in (project, state)):
			continue
		if (M.P.project_id(project) == key and M.P.state_owner(state) == project
		        and os.path.isfile(os.path.join(project, M.KIT_FOLDER, "master.py"))
		        and (key in rows or _master_live(row))):
			yield key, project, state


# ---- masters ----

def _master_live(entry):
	"""Return True while the master in ENTRY runs and still holds the lock of its state folder."""
	status, lock, _ = M.PC.state_files().load_json(os.path.join(entry["state"], "master.json"), dict)
	if status == "missing" or (status == "ok" and lock.get("pid") != entry["pid"]):
		return False
	return not _gone(entry["pid"], entry.get("lstart"))


def register(name, pid, start, provider):
	"""Enter the master session NAME (process PID, start time START) of this project; entries of masters that are gone are dropped. Never raises."""
	try:
		if folder():
			register_project(M.REPO, M.STATE)
			entry = {"project": os.path.realpath(M.REPO), "project_id": M.P.project_id(M.REPO), "state": os.path.realpath(M.STATE), "name": name,
			         "pid": pid, "lstart": start, "provider": provider, "kit": M.kit_version(), "since": timefmt.format_local()}
			_update(MASTERS, lambda state: {"masters": [e for e in _rows(state, "masters") if not _is_own(e) and _master_live(e)] + [entry]}, wait=5)
	except Exception:
		pass


def masters():
	"""Return the entries of the live masters of all projects."""
	return [e for e in _rows(_read(MASTERS), "masters") if _master_live(e)]


def others():
	"""Return the entries of the live masters of the other projects."""
	return [e for e in masters() if not _is_own(e)]


def _agent_rows(raw):
	"""The rows of agents that may run in the bytes RAW of a process registry; content of another type as it is."""
	rows = json.loads(raw.decode("utf-8"))
	return [r for r in rows if isinstance(r, dict) and r.get("kind") == "agent" and not (r.get("archived") or r.get("ended"))] if isinstance(rows, list) else rows


_AGENT_ROWS = {}	# process registry too large for `reuse.kept` -> (its stamp, its agent rows): the queue looks often, the file changes less


def agents(entry):
	"""Return the names of the running agents of the master in ENTRY, from the process registry of its state folder."""
	found, path = [], os.path.join(entry["state"], "procs.json")

	def decode(raw):
		"""The rows of the file, parsed once for the same bytes; a large file is not kept here."""
		return _agent_rows(raw) if len(raw) > 4194304 else reuse.kept(("machine-agents", path), raw, lambda: _agent_rows(raw))
	stamp = reuse.stamp(path)	# before the read: a file replaced meanwhile is read again
	seen, rows = _AGENT_ROWS.get(path, (None, None))
	if stamp != seen:
		status, rows, _ = M.PC.state_files().load_json(path, list, decode)
		if status == "ok" and stamp[0] and stamp[0][1] > 4194304:	# a smaller one is read and compared at every look
			_AGENT_ROWS[path] = stamp, rows
	for row in rows or ():
		try:
			status = row.get("status")	# relative to the project of the agent, not to this one
			if M.agent_state(dict(row, status=os.path.join(entry["project"], status) if status else None)) in ("RUNNING", "WAITING", "FINISHING"):
				found.append(str(row.get("agent") or row.get("agent_id") or row["pid"]))
		except (AttributeError, KeyError, TypeError, ValueError):
			continue
	return found


def other_masters_line():
	"""Return the line of `claim` and `status` about live masters of other projects, or None. Never raises."""
	try:
		rows = others()
	except Exception:
		return None
	if not rows:
		return None
	return "OTHER MASTER on this machine: %s -> `master.py machine`; start long tests and benchmarks with `master.py heavy run -- COMMAND`" % (
		", ".join("%s (%s, pid %d%s)" % (_name(e), e.get("name"), e["pid"], ", " + str(e["provider"]) if e.get("provider") else "") for e in rows))


def _tell(text):
	"""Post TEXT into the inbox of every live master of another project (best effort)."""
	try:
		rows = others()
	except Exception:
		return
	entry = {"ts": timefmt.format_local(offset=True), "from": "heavy-run " + os.path.basename(M.REPO), "pid": os.getpid(), "text": text,
	         "project_id": M.PROJECTS.current() if M.PROJECTS else "home"}
	for e in rows:
		try:
			with open(os.path.join(e["state"], "master.json.flock"), "a+") as guard:	# the lock that `post` of that project uses
				if M.PC.lock_ex(guard, 5):
					M.PC.state_files().append_inbox(os.path.join(e["state"], "master-inbox.jsonl"), entry)
		except KitError as ex:
			print(f"Heavy run notice not posted: {ex}", file=sys.stderr)
		except OSError:
			continue


# ---- slots and queue ----

def _stale(slot, deep=True):
	"""Return why SLOT no longer counts ("owner gone", "over twice its announced time"), or None while it is held."""
	if _gone(slot["pid"], slot.get("lstart"), deep) and (
			type(slot.get("cmd_pid")) is not int or _gone(slot["cmd_pid"], slot.get("cmd_lstart"), deep)):
		return "owner gone"
	minutes, since = slot.get("minutes"), slot.get("ts")
	if slot.get("kind") == "start" and isinstance(minutes, (int, float)) and isinstance(since, (int, float)) and time.time() - since > 120 * minutes:
		return "over twice its announced time"
	return None


def slots():
	"""Return the heavy runs that hold a slot now."""
	return [s for s in _rows(_read(HEAVY), "slots") if not _stale(s)]


def _look(state, ticket, limit, deep):
	"""Return (held slots, live tickets before TICKET, True when TICKET may take a slot) for the content STATE of heavy.json."""
	held, ahead = [s for s in _rows(state, "slots") if not _stale(s, deep)], []
	for t in _rows(state, "queue"):
		if t.get("id") == ticket["id"]:
			break
		if not _gone(t["pid"], t.get("lstart"), deep):
			ahead.append(t)
	if ticket["quiet"]:
		return held, ahead, not held and not ahead
	return held, ahead, len(held) + len(ahead) < limit and not any(e.get("quiet") for e in held + ahead)


def _text(entry):
	"""Return one line about the slot or ticket ENTRY: what it runs, project and times."""
	parts = [_name(entry)] + (["quiet"] if entry.get("quiet") else []) + ["since " + str(entry.get("since"))]
	if entry.get("minutes"):
		parts.append("announced %g min" % entry["minutes"])
	return "%s (%s)" % (entry.get("what"), ", ".join(parts))


def _say(text):
	"""Print TEXT on stderr: stdout belongs to the command."""
	print("heavy run: " + text, file=sys.stderr)
	sys.stderr.flush()


def _ticket(kind, opt, what):
	"""Return the queue ticket of this process for a run of KIND with the options OPT."""
	pid = os.getpid()
	return {"id": os.urandom(4).hex(), "kind": kind, "quiet": opt["quiet"], "project": os.path.realpath(M.REPO), "state": os.path.realpath(M.STATE),
	        "what": " ".join(what.split())[:100], "minutes": opt["minutes"], "since": timefmt.format_local(), "ts": time.time(),
	        "pid": pid, "lstart": M.proc_start_time(pid)}


def _acquire(ticket, wait, owner=None):
	"""Take a slot for TICKET, waiting in the queue for at most WAIT seconds (None = without a limit, 0 = not at all). OWNER = fields that
	replace those of the ticket in the slot. Return True (taken) or False (not free). Raises OSError when the shared file cannot be used."""
	from smk.base import suspension
	if suspension.active():
		raise KitError(suspension.ERROR)
	limit = settings()["max_heavy_runs"]
	end = None if wait is None else time.monotonic() + wait
	result = {}

	def change(state):
		"""Turn the ticket into a slot when it is its turn, else put it into the queue once."""
		held, ahead, free = _look(state, ticket, limit, True)
		queue = _rows(state, "queue")
		ids = [t.get("id") for t in queue]
		behind = queue[ids.index(ticket["id"]) + 1:] if ticket["id"] in ids else []
		result.update(held=held, ahead=ahead, free=free)
		if free:
			now = {"since": timefmt.format_local(), "ts": time.time()}
			return {"slots": held + [dict(ticket, **dict(now, **(owner or {})))], "queue": ahead + behind}
		if wait == 0 or ticket["id"] in ids:
			return None
		return {"slots": _rows(state, "slots"), "queue": ahead + [ticket]}

	_update(HEAVY, change)
	taken = result["free"]	# only now: the slot counts once it is saved
	if not taken and wait != 0:
		_tell("heavy run waits: %s; before it: %s" % (_text(ticket), "; ".join(map(_text, result["held"] + result["ahead"]))))
	shown, checked = None, time.monotonic()
	while not taken:
		before = result["held"] + result["ahead"]
		if [e.get("id") for e in before] != shown:
			shown = [e.get("id") for e in before]
			_say("%s for %s" % ("not free, waiting" if wait != 0 else "not free", "; ".join(map(_text, before))))
		left = None if end is None else end - time.monotonic()
		if left is not None and left <= 0:
			return False
		with observations.waiting("load:heavy slot", retry=_POLL):
			time.sleep(min(1, _POLL if left is None else min(_POLL, left)))
		if suspension.active():
			raise KitError(suspension.ERROR)
		deep = time.monotonic() - checked >= _DEEP
		if deep:
			checked = time.monotonic()
		state = _read(HEAVY)
		held, ahead, free = _look(state, ticket, limit, deep)
		result.update(held=held, ahead=ahead)
		if free or not any(t.get("id") == ticket["id"] for t in _rows(state, "queue")):	# not in the queue: the file was damaged and replaced
			try:
				_update(HEAVY, change)
				taken = result["free"]
			except OSError:	# busy or not writable for a moment: the ticket keeps its place
				pass
	return True


def _change_slot(ident, fields=None):
	"""Update the slot with the id IDENT by FIELDS, or remove it and its ticket without FIELDS. Return the slot as it was, or None."""
	found = []

	def change(state):
		"""Apply the change; None when there is neither a slot nor a ticket with the id."""
		rows, queue = _rows(state, "slots"), _rows(state, "queue")
		found.extend(s for s in rows if s.get("id") == ident)
		if not found and not any(t.get("id") == ident for t in queue):
			return None
		return {"slots": [dict(s, **fields) if fields and s.get("id") == ident else s for s in rows if fields or s.get("id") != ident],
		        "queue": queue if fields else [t for t in queue if t.get("id") != ident]}

	_update(HEAVY, change)
	return found[0] if found else None


# ---- commands ----

def _execute(command, ident=None):
	"""Run COMMAND (a list), record its process in the slot IDENT and return its exit code. When this process is interrupted, the command
	is stopped too and the exception goes on."""
	from smk.base import suspension
	suspension.require_start()
	projects = M.PROJECTS
	env = agent_env.clean(os.environ, agent_env.allowed(M.CONFIG, projects, projects.current() if projects else None))[0]
	env.update({RUN_ENV: ident} if ident else {})
	try:
		proc = subprocess.Popen(env=env, **M.PC.command_args(command))
	except OSError as ex:
		_say("cannot start %s: %s" % (command[0], ex))
		return 127
	try:
		if ident:
			try:
				_change_slot(ident, {"cmd_pid": proc.pid, "cmd_lstart": M.proc_start_time(proc.pid)})
			except OSError:
				pass
		while proc.poll() is None:
			suspension.require_start()
			time.sleep(0.5)
		return M.PC.exit_code(proc.wait())
	except BaseException as ex:
		_stop_command(proc, 10 if isinstance(ex, KeyboardInterrupt) else 0)	# Ctrl-C reaches the command as well: it may end by itself
		raise


def _stop_command(proc, grace):
	"""Wait GRACE seconds for the end of PROC, then stop it and everything it started; after 5 more seconds it is killed."""
	for seconds, action in ((grace, None), (5, False), (5, True)):
		try:
			if action is not None:
				M.PC.stop_tree(proc.pid, force=action)
			proc.wait(seconds)
			return
		except subprocess.TimeoutExpired:
			continue


def _stopped(number, _frame):
	"""Signal handler: leave through the clean-up code with the exit code of the signal NUMBER."""
	raise KitError(code=128 + number)


def _run(opt, command):
	"""`heavy run`: take a slot, run COMMAND, free the slot and return the exit code of the command."""
	if not command:
		sys.stderr.write(USAGE + "  missing: -- COMMAND\n")
		return 2
	if not folder():
		_say("not coordinated: the state folder is set by the environment and SESSION_MASTER_STATE_ROOT is not set")
		return _execute(command)
	inside = os.environ.get(RUN_ENV)
	if inside and any(s.get("id") == inside for s in slots()):	# part of a heavy run: a second slot would wait for itself
		return _execute(command)
	M.PC.on_stop_signals(_stopped)
	ticket, taken, code, t0 = _ticket("run", opt, opt["what"] or " ".join(command)), None, 1, time.time()
	try:
		try:
			taken = _acquire(ticket, opt["wait"])
		except OSError as ex:
			_say("WARNING: not coordinated with other projects (%s)" % ex)
			code = _execute(command)
			return code
		if not taken:
			return EXIT_BUSY
		t0 = time.time()
		_tell("heavy run started: " + _text(dict(ticket, since=time.strftime("%H:%M:%S"))) + (": start no new agents until it ends" if opt["quiet"] else ""))
		code = _execute(command, ticket["id"])
		return code
	except KeyboardInterrupt:
		code = 130
		return code
	except (KitError, SystemExit) as ex:
		code = ex.code
		raise
	finally:
		try:
			_change_slot(ticket["id"])
		except OSError:	# the slot is free anyway when this process is gone
			pass
		if taken:
			_tell("heavy run ended: %s (%s, %.1f min, exit code %s)" % (ticket["what"], os.path.basename(M.REPO), (time.time() - t0) / 60, code))


def _start(opt):
	"""`heavy start`: take a slot for this session until `heavy end`. Return the exit code."""
	if not opt["what"]:
		sys.stderr.write(USAGE + "  missing: --what TEXT\n")
		return 2
	if not folder():
		print("not coordinated: the state folder is set by the environment and SESSION_MASTER_STATE_ROOT is not set")
		return 0
	me = M.session_pid()
	if not me or me == os.getpid():
		print("cannot find the process of this session: use `master.py heavy run -- COMMAND`")
		return 1
	ticket = _ticket("start", dict(opt, minutes=opt["minutes"] or START_MINUTES), opt["what"])
	M.PC.on_stop_signals(_stopped)
	taken = False
	try:
		taken = _acquire(ticket, opt["wait"] or 0, {"pid": me, "lstart": M.proc_start_time(me)})
	except OSError as ex:
		print("no heavy slot: %s" % ex)
		return 1
	finally:
		if not taken:
			try:
				_change_slot(ticket["id"])
			except OSError:
				pass
	if not taken:
		return EXIT_BUSY
	_tell("heavy run started: " + _text(ticket) + (": start no new agents until it ends" if opt["quiet"] else ""))
	print("heavy slot %s taken (%g min announced); free it with `master.py heavy end`" % (ticket["id"], ticket["minutes"]))
	return 0


def _end(args):
	"""`heavy end [ID]`: free the slot that this session took with `heavy start` (with ID: such a slot of this project). Return the exit code."""
	me = M.session_pid()
	found = [s for s in _rows(_read(HEAVY), "slots") if s.get("kind") == "start" and _is_own(s) and (s.get("id") == args[0] if args else s["pid"] == me)]
	if len(found) != 1:
		print("several heavy slots: name one of %s" % ", ".join(str(s.get("id")) for s in found) if found else "no heavy slot of `heavy start` to end")
		return 2 if found else 1
	slot = _change_slot(found[0]["id"])
	if slot:
		_tell("heavy run ended: %s (%s, %.1f min)" % (slot.get("what"), os.path.basename(M.REPO), (time.time() - float(slot.get("ts") or time.time())) / 60))
	print("heavy slot %s is free" % found[0]["id"])
	return 0


def heavy_view():
	"""Return {"slots", "queue"} as `heavy list --json` prints them; `stale` names why a slot no longer counts."""
	state = _read(HEAVY)
	return {"slots": [dict(s, stale=_stale(s), own=_is_own(s)) for s in _rows(state, "slots")],
	        "queue": [dict(t, own=_is_own(t)) for t in _rows(state, "queue") if not _gone(t["pid"], t.get("lstart"))]}


def _installed_version(entry):
	"""Read this project's installed version, falling back to the version recorded at claim time."""
	path = os.path.join(entry["project"], M.KIT_FOLDER, "VERSION")
	try:
		if os.path.isfile(path):
			with open(path, encoding="utf-8") as stream:
				version = stream.read(128).strip()
			if version and version.isprintable():
				return version
	except (OSError, UnicodeError):
		pass
	return entry.get("kit")


def machine_view():
	"""Return {"masters", "heavy"} as `machine --json` prints them."""
	rows = masters()
	return {"masters": [dict(e, kit=_installed_version(e), own=_is_own(e), agents=agents(e)) for e in rows], "heavy": heavy_view()}


def _heavy_lines(view):
	"""Return the text lines of the heavy runs in VIEW (heavy_view)."""
	lines = ["heavy %s: %s, pid %d%s" % (s.get("id"), _text(s), s["pid"], " STALE (%s): may be taken" % s["stale"] if s["stale"] else "")
	         for s in view["slots"]]
	lines += ["waits %d: %s, pid %d" % (n, _text(t), t["pid"]) for n, t in enumerate(view["queue"], 1)]
	return lines or ["no heavy run"]


def _options(args):
	"""Return the options in ARGS as a dict, or None after an error message on stderr."""
	opt, rest = {"what": None, "minutes": None, "wait": None, "quiet": False}, list(args)
	while rest:
		name = rest.pop(0)
		if name == "--quiet":
			opt["quiet"] = True
		elif name == "--no-wait":
			opt["wait"] = 0
		elif name == "--what" and rest:
			opt["what"] = rest.pop(0)
		elif name in ("--minutes", "--wait") and rest and re.match(r"\d+(\.\d+)?$", rest[0]) and (name == "--wait" or float(rest[0]) > 0):
			opt[name[2:]] = float(rest.pop(0))
		else:
			sys.stderr.write(USAGE + "  unknown option or missing value: %s\n" % name)
			return None
	return opt


def cli(cmd, args):
	"""`master.py heavy ...` and `master.py machine [--json]`; return the exit code."""
	sub, rest = (args[0], args[1:]) if cmd == "heavy" and args else ("list" if cmd == "heavy" else "machine", args)
	if sub in ("list", "machine") and rest in ([], ["--json"]):
		view = heavy_view() if sub == "list" else machine_view()
		if rest:
			print(json.dumps(view, ensure_ascii=False, indent=1))
			return 0
		if not folder():
			print("not coordinated: the state folder is set by the environment and SESSION_MASTER_STATE_ROOT is not set")
		for e in view.get("masters", ()):
			print("master: %s%s: %s pid %d, %s, kit %s, since %s; %d agents running%s" % (
				_name(e), " (this project)" if e["own"] else "", e.get("name"), e["pid"], e.get("provider") or "unknown provider", e.get("kit"),
				e.get("since"), len(e["agents"]), ": " + ", ".join(e["agents"]) if e["agents"] else ""))
			print("  %s, state %s" % (e["project"], e["state"]))
		if view.get("masters") == []:
			print("no live master")
		print("\n".join(_heavy_lines(view.get("heavy", view))))
		return 0
	if sub in ("run", "start"):
		cut = rest.index("--") if "--" in rest else len(rest)
		opt = _options(rest[:cut])
		if opt is None:
			return 2
		return _run(opt, rest[cut + 1:]) if sub == "run" else _start(opt)
	if sub == "end" and len(rest) <= 1:
		return _end(rest)
	sys.stderr.write(USAGE)
	return 2


# ---- hook and task loop ----

def hook_reason(command):
	"""Return why the shell command COMMAND must wait, or None: it matches "heavy_commands", does not go through `heavy run`, a master of
	another project is live and another project holds a slot while this one holds none."""
	if re.search(r"master\.py[\"']?\s+heavy\s+run\b", command) or not any(_matches(p, command) for p in settings()["heavy_commands"]):
		return None
	held = slots()
	foreign = [s for s in held if not _is_own(s)]
	if not foreign or len(foreign) < len(held) or not others():
		return None
	return ("BLOCKED (heavy run of another project): %s. Start it as `python3 -I %s/master.py heavy run -- %s`: it waits for its turn. "
	        "Or do other work first." % ("; ".join(map(_text, foreign)), M.KIT_REL, M.PC.quote_arg(command)))


def _matches(pattern, command):
	"""Return True when the regular expression PATTERN is found in COMMAND (False for an invalid pattern)."""
	try:
		return re.search(pattern, command) is not None
	except re.error:
		return False


def agent_slots(max_parallel):
	"""Return the project cap and its reason. Zero with no reason means unlimited, zero with a reason means no starts."""
	quiet = next((s for s in slots() if s.get("quiet") and not _is_own(s)), None)
	if quiet:
		return 0, "quiet heavy run: %s" % _text(quiet)
	cap = settings()["max_agents"]
	if not cap:
		return max_parallel, ""
	with M.proc_table_snapshot():
		used = sum(len(agents(e)) for e in others())
	limit = max(0, cap - used)
	if max_parallel and max_parallel <= limit:
		return max_parallel, ""
	return limit, "machine.max_agents %d (%d agents of other projects)" % (cap, used)

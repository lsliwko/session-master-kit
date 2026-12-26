"""Agent jobs and reminders in the queue: the hand-in and the release by the master, the look of the service, the wrapper that runs in
the place of the job (`queue run-agent N`), what became of a started agent, and the posts to the master.

The rules when a row may start are in starts.py. A row is started once: the wrapper writes `begun` under the queue lock before it turns
into the launcher, and a row with `begun` never goes back into the queue by itself."""
import hashlib
import os
import re
import subprocess
import sys
import time

from smk.agents import registry
from smk.agents import workdirs
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.jobqueue import starts
from smk.jobqueue import store
from smk.session import agent_asks
from smk.session import agent_commands
from smk.session import batching
from smk.session import detach
from smk.session import home
from smk.session import identity
from smk.session import inbox
from smk.session import processes

NOT_NOW = 75	# exit code of the wrapper: nothing has begun, the row waits again
GRACE = 60	# seconds between "end" and "kill": a killed launcher leaves its agent running
USAGE = """usage: master.py queue agent JOB BRIEF --task N [--kind K] [--provider P,..] [--model M] [--model-reason T] [--context-limit N] [--effort E]
                             [--limit MIN] [--follow-up] [--priority N] [--when LIST] [--base DIR] [--expect PATH,..] [--project KEY]
       master.py queue next "TEXT" --when LIST [--task N]
       LIST, all of them: T5, Q8, Q8=a, agent JOB, job N, date ISO, version X.Y.Z, file PATH, patch FILE in DIR
"""
_LAUNCHER = ("kind", "model", "model-reason", "context-limit", "effort", "limit")	# passed on as they are
_VALUES = _LAUNCHER + ("task", "provider", "priority", "when", "base", "expect", "project")


# ---- hand-in and release: the master ----

def _master():
	"""The lock of the live master session behind this process; ValueError for everybody else."""
	lock = starts.live_lock()
	if not lock or os.environ.get("SMK_QUEUE_RUN") or agent_commands.started_agent() or lock["pid"] != processes.session_pid():
		raise ValueError("only the live master session hands in, or releases, agent jobs and reminders")
	return lock


def _options(args, values, flags=()):
	words, opt, rest = [], {}, list(args)
	while rest:
		word = rest.pop(0)
		if not word.startswith("--"):
			words.append(word)
		elif word[2:] in flags:
			opt[word[2:]] = True
		elif word[2:] in values and rest:
			opt[word[2:]] = rest.pop(0)
		else:
			raise ValueError("unknown option or missing value: %s\n%s" % (word, USAGE))
	return words, opt


def _ready():
	cfg = store.agent_settings()
	if not cfg["enabled"]:
		raise ValueError('agent jobs in the queue are switched off: "machine": {"agents": {"enabled": true}} in the project config')
	if store.service_alive() and store.read("service.json").get("project") != home.PROJECT:
		raise ValueError("the queue service of another project runs here: it would not start this project's agents")
	old = store.old_service()
	if old:
		raise ValueError(old)
	return cfg


def _row(kind, title, task, start, priority=0, project=None):
	now = time.time()
	return {"title": " ".join(title.split())[:120], "task": task, "agent": start.get("job"), "kind": kind, "needs": [], "only": [starts.PLACE], "not": [],
	        "cpus": 1, "mem_gb": 0, "minutes": float("inf"), "priority": priority, "after": [], "tree": None, "cwd": home.PROJECT, "outs": [],
	        "out_to": home.PROJECT, "retries": 0, "argv": [], "project": project or os.path.basename(home.PROJECT), "state_dir": home.STATE,
	        "state": "waiting", "machine": None, "run": None, "attempt": 1, "tries": 0, "lost": 0, "exit_code": None, "why": None, "added_ts": now,
	        "waiting_since": now, "started_ts": None, "ended_ts": None, "cancel": False, "offset": 0, "waiter": None, "marks": {},
	        "start": dict({"job": None, "brief": None, "sha": None, "providers": [], "options": {}, "follow_up": False, "fence": None, "base": None,
	                       "base_id": None, "expect": [], "when": [], "passed": {}, "held": None, "begun": None, "told": [], "later": None, "run_seen": None,
	                       "root": home.PROJECT}, **start)}


def _hand_in(row, base=None):
	"""Put ROW into the queue; return its number."""
	facts = starts.Facts(store.load())
	for ref in row["start"]["when"]:
		verdict, text = starts.condition(ref, dict(row, id=facts.state["next"]), facts)
		if verdict == "never":
			raise ValueError("this condition can never hold: " + text)
	newest = batching.newest()

	def change(state):
		job = row["start"]["job"]
		same = [j for j in state["jobs"] if "start" in j and j["kind"] == "agent" and j["state"] not in store.FINAL]
		if job and not row["start"]["follow_up"] and any(j["start"]["job"] == job for j in same):
			raise ValueError("agent %s is in the queue already" % job)
		if not same:	# a stop order counts from the first approval of the rows that wait now
			state["agents_since"] = newest
		row["id"] = state["next"]
		if base:
			store.write(os.path.join("logs", "%d.base" % row["id"]), base)
		state["next"] += 1
		state["jobs"].append(row)
		return row["id"]
	return store.update(change)


def _note_service():
	if not store.service_alive():
		print("NOTE: the queue service does not run; `master.py queue start` starts it", file=sys.stderr)


def hand_in(args):
	"""`queue agent JOB BRIEF ...`: an agent job that starts when its conditions hold and there is room."""
	lock = _master()
	cfg = _ready()
	words, opt = _options(args, _VALUES, ("follow-up",))
	if len(words) != 2 or "task" not in opt:
		raise ValueError("JOB, BRIEF and --task N are needed\n" + USAGE)
	job, brief = words[0], os.path.abspath(os.path.expanduser(words[1]))
	workdirs.check_job_name(job)
	follow, entry = "follow-up" in opt, next((e for e in agent_asks.rows() if e.get("agent") == job), None)
	if follow and any(k in opt for k in ("kind", "model", "effort")):
		raise ValueError("--follow-up uses the kind, model and effort of the earlier run")
	tasks = submod("ledger").parse_tasks(opt["task"])
	project = registry.project_for_tasks(tasks)
	if opt.get("project") not in (None, project):
		raise ValueError("task %s belongs to %s, not to %s" % (opt["task"], project, opt["project"]))
	root = str(home.PROJECTS.folder(project)) if home.PROJECTS else home.PROJECT
	providers = [_provider(n) for n in opt.get("provider", "").split(",") if n.strip()]
	if not providers:
		ran = ((entry or {}).get("agent_run") or {}).get("provider") if follow else None
		providers = [ran or next(p.NAME for p in home.P.iter_providers() if p.AGENT_DEFAULT)]
	if len(providers) > 1 and ("model" in opt or "effort" in opt):
		raise ValueError("--model and --effort need one provider")
	start = {"job": job, "brief": brief, "sha": starts.sha_of(brief), "providers": list(dict.fromkeys(providers)), "follow_up": follow,
	         "options": {k: opt[k] for k in _LAUNCHER if k in opt}, "fence": lock["fence_token"], "root": root,
	         "expect": [os.path.abspath(os.path.expanduser(p)) for p in opt.get("expect", "").split(",") if p.strip()],
	         "when": starts.parse_when(opt["when"]) if "when" in opt else [], "run_seen": (entry or {}).get("run_id")}
	if start["sha"] is None:
		raise ValueError("the brief cannot be read: " + brief)
	missing = [p for p in starts.missing_files(start) if p not in start["expect"]]
	if missing:
		raise ValueError("the brief names files that are not there (--expect PATH,.. when they come later): " + ", ".join(missing))
	files = None
	if "base" in opt:
		start["base"] = os.path.abspath(os.path.expanduser(opt["base"]))
		if not os.path.isdir(start["base"]):
			raise ValueError("no such folder: " + start["base"])
		files = starts.tree_files(start["base"])
		start["base_id"] = _base_id(files)
	row = _row("agent", job + (" (follow-up)" if follow else ""), tasks[0], start, int(opt.get("priority", 0)), project if home.PROJECTS else None)
	start = row["start"]
	first_waits = follow and any("start" in j and j["kind"] == "agent" and j["start"]["job"] == job and j["state"] not in store.FINAL for j in store.load()["jobs"])
	for name in [] if first_waits else start["providers"]:	# before the first run nobody can check its follow-up
		code, text = _checked(row, name, cfg)
		if code not in (0, 4):	# 4: no quota now
			raise ValueError("%s: the launcher refuses the start: %s" % (name, text))
	number = _hand_in(row, files)
	print("queue job %d added: agent %s%s" % (number, job, "" if start["base"] else "; base not pinned"))
	for path in starts.missing_files(start):
		print("  expected later: " + path)
	_note_service()
	return 0


def _provider(name):
	provider = home.P.get_provider(home.P.canonical_provider(name.strip()))
	if not provider:
		raise ValueError("unknown provider: " + name)
	return provider.NAME


def _base_id(files):
	return submod("copies")._base_id({k: [v] for k, v in files.items()})


def remind(args):
	"""`queue next TEXT --when LIST`: wake the master once with TEXT when the conditions hold."""
	_master()
	_ready()
	words, opt = _options(args, ("when", "task"))
	if len(words) != 1 or not words[0].strip() or "when" not in opt:
		raise ValueError('"TEXT" and --when LIST are needed\n' + USAGE)
	task = submod("ledger").parse_tasks(opt["task"])[0] if "task" in opt else None
	number = _hand_in(_row("next", words[0], task, {"when": starts.parse_when(opt["when"]), "text": words[0]}))
	print("queue job %d added: a reminder" % number)
	_note_service()
	return 0


def release(what):
	"""`queue release ID|all`: the master approves the present brief, base and answers of one row, or all rows without a hold of their own."""
	lock = _master()
	newest = batching.newest()
	if what == "all":
		def change(state):
			rows = [j for j in state["jobs"] if j["state"] == "waiting" and "start" in j]
			for j in rows:
				if j["kind"] == "agent":
					j["start"]["fence"] = lock["fence_token"]
			state["agents_since"] = newest
			return len(rows), [j["id"] for j in rows if j["start"]["held"]]
		count, own = store.update(change)
		starts.release_all()	# after the save: a crash in between leaves them held
		return "%d released%s" % (count - len(own), "; still held on their own: %s (`queue release ID`)" % ", ".join(map(str, own)) if own else "")
	number, seen = int(what), store.load()
	row = store.job(seen, number)
	if not row or row["state"] != "waiting" or "start" not in row:
		raise ValueError("job %d is no waiting agent job or reminder" % number)
	start, facts, files = row["start"], starts.Facts(seen), None
	new = {"fence": lock["fence_token"], "held": None, "told": [], "later": None}
	if row["kind"] == "agent":
		new.update(sha=starts.sha_of(start["brief"]), run_seen=starts.newest_run(start["job"]))
		if new["sha"] is None:
			raise ValueError("the brief cannot be read: " + start["brief"])
		if start["base"]:
			files = starts.tree_files(start["base"])
			new["base_id"] = _base_id(files)
	new["passed"] = dict(start["passed"], **{ref: starts.answer_now(ref, facts) for ref in start["when"]
	                                         if starts.condition(ref, row, facts)[0] == "ask"})

	def change_one(state):
		j = store.job(state, number)
		if not j or j["state"] != "waiting":
			raise ValueError("job %d does not wait any more" % number)
		j["start"].update(new)
		if files is not None:
			store.write(os.path.join("logs", "%d.base" % number), files)
	store.update(change_one)
	return "job %d released%s" % (number, "; all agent jobs are held (`queue release all`)" if starts.held_all() and row["kind"] == "agent" else "")


# ---- the launcher ----

def _command(row, provider, cfg, check=False):
	"""The launcher of the settings for PROVIDER, else the kit's own, with the options of ROW."""
	start, own = row["start"], cfg["launchers"].get(provider)
	run = (start["begun"] or {}).get("run_id")
	argv = [os.path.join(home.PROJECT, own[0]) if "/" in own[0] else own[0]] + own[1:] if own else \
		[sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "agent-run", "--provider", provider]
	argv += ["--check"] * check + ["--follow-up"] * start["follow_up"]
	for key, value in start["options"].items():
		argv += ["--" + key, value]
	if run and not own and not check:
		argv += ["--run-id", run]
	return argv + [start["job"], start["brief"]]


def _environment(row, lock=None):
	"""The variables of the launcher. LOCK: it starts now, as a detached run of that master."""
	env = {k: v for k, v in os.environ.items() if k not in agent_commands.MARKS + (
		"SMK_QUEUE_RUN", "SMK_QUEUE_NAME", "SESSION_MASTER_FENCE_TOKEN", "SESSION_MASTER_SESSION_ID", detach.ENV, detach.NOTE_ENV)}
	env["TASK"] = str(row["task"])
	if lock:
		job = row["start"]["job"]
		env.update({"SESSION_MASTER_PID": str(lock["pid"]), detach.ENV: job, detach.NOTE_ENV: "%s.%s.late" % (detach._log_path(job), os.urandom(4).hex())})
		os.makedirs(os.path.dirname(env[detach.NOTE_ENV]), exist_ok=True)
	return env


def _checked(row, provider, cfg):
	"""(exit code, last output line) of the launcher's own checks."""
	try:
		done = subprocess.run(_command(row, provider, cfg, check=True), env=_environment(row), cwd=home.PROJECT, stdin=subprocess.DEVNULL,
		                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=300)
	except (OSError, subprocess.SubprocessError) as ex:
		return 2, str(ex)
	lines = [line for line in done.stdout.split("\n") if line.strip()]
	return done.returncode, lines[-1].strip()[:400] if lines else "exit code %d" % done.returncode


def _approved_copy(number, start):
	"""A read-only copy of the approved brief of job NUMBER, with its file name: later edits do not reach the run. None when the brief
	is not the approved one."""
	try:
		with open(start["brief"], "rb") as f:
			data = f.read()
	except OSError:
		return None
	if hashlib.sha256(data).hexdigest() != start["sha"]:
		return None
	path = store.brief_copy(number, os.path.basename(start["brief"]))
	os.makedirs(os.path.dirname(path), exist_ok=True)
	part = "%s.%d" % (path, os.getpid())
	with open(part, "wb") as f:
		f.write(data)
	os.chmod(part, 0o400)
	PC.replace_atomic(part, path)
	return path


def run_agent(number):
	"""`queue run-agent N`, in the place of the job: check everything again, note the start, become the launcher."""
	run = os.environ.get("SMK_QUEUE_RUN")

	def mine(state):
		row = store.job(state, number)
		if row and run and "start" in row and row["kind"] == "agent" and row["run"] == run and row["state"] in store.ACTIVE and not row["cancel"] and not row["start"]["begun"]:
			return row
		return None

	state, cfg = store.load(), store.agent_settings()

	def not_now(why):
		print("not started: " + why, flush=True)

		def later(state):	# not again at the very next look, so that others get their turn
			if mine(state):
				mine(state)["start"]["later"] = {"until": time.time() + cfg["gap_seconds"], "why": why}
		store.update(later)
		return NOT_NOW

	row = mine(state)
	if not row:
		return not_now("this start is not wanted (any more)")
	if not cfg["enabled"]:
		return not_now(starts.SWITCHED_OFF)
	facts = starts.Facts(state)
	look = starts.look_now(state, cfg, facts, row)
	found = starts.blocked(row, facts, cfg, look)
	if found:
		return not_now(found[1])
	brief = _approved_copy(number, row["start"])
	if not brief:
		return not_now("the brief %s changed" % row["start"]["brief"])
	copied = dict(row, start=dict(row["start"], brief=brief))	# what the launcher gets
	provider, whys = None, []
	for name in row["start"]["providers"]:
		why = look["provider"](name, row["start"]["options"].get("kind"))
		if not why:
			code, why = _checked(copied, name, cfg)
			if code == 0:
				provider = name
				break
			if code != 4:
				why = "the launcher of %s refuses the start: %s" % (name, why)

				def hold(state):
					if mine(state):
						mine(state)["start"]["held"] = {"by": "check", "why": why}
						_tell_row(state, mine(state), "held: " + why)
				store.update(hold)
				return not_now(why)
		whys.append(why)
	if not provider:
		return not_now("; ".join(whys))
	env, run_id = _environment(row, look["lock"]), None if cfg["launchers"].get(provider) else os.urandom(12).hex()
	argv = _command(dict(copied, start=dict(copied["start"], begun={"run_id": run_id})), provider, cfg)

	def begin(state):
		row = mine(state)
		why = starts.stopped(row, state, starts.live_lock()) if row else "this start is not wanted any more"
		if why:
			return why
		row["start"]["begun"] = {"run": run, "at": time.time(), "pid": os.getpid(), "start": PC.lock_process_start(os.getpid()), "provider": provider,
		                         "run_id": run_id}
	why = store.update(begin)
	if why:
		return not_now(why)
	sys.stdout.flush()
	os.execvpe(argv[0], argv, env)


# ---- what became of a start ----

def _outcome(row, code):
	"""(state, why) of a ROW with `begun` whose supervisor has ended: "running" while its agent lives, else "done" or "failed"."""
	begun, facts = row["start"]["begun"], starts.Facts({"jobs": []})
	entry = facts.entry(row["start"]["job"])
	if not (entry and (entry.get("launcher_pid") or entry.get("worker_pid")) and starts.owns(row, entry)):
		if begun["start"] and PC.pid_alive(begun["pid"]) and PC.lock_process_start(begun["pid"]) == begun["start"]:
			return "running", None
		return "failed", "start not confirmed: the launcher ended%s before the agent was registered" % ("" if code is None else " with exit code %d" % code)
	if starts.running(entry):
		if row["cancel"]:	# nobody else can end it any more
			for name in ("launcher", "worker"):
				pid = entry.get(name + "_pid")
				if identity.identity_state(pid, entry.get(name + "_lstart")) == "alive":
					PC.terminate(pid)
					break
		return "running", None
	well, line = starts.verdict_of(entry, facts)
	return ("done", None) if well else ("failed", line)


def settle(number, run, gone, code, offset, cfg):
	"""The supervisor of the agent row NUMBER has ended (GONE: without a result). True when its run can be removed."""
	row = store.job(store.load(), number)
	if not row or row["run"] != run or row["state"] not in store.ACTIVE:
		return True
	begun = row["start"]["begun"]
	what, why = _outcome(row, code) if begun else ("again", None)
	listens = starts.listens(starts.live_lock())

	def change(state):
		j = store.job(state, number)
		if not j or j["run"] != run or j["state"] not in store.ACTIVE:
			return
		j.update(offset=offset, unsure=False)
		if what == "running":
			j["state"] = "running"
		elif j["cancel"]:
			store.finish(j, "cancelled", code)
		elif what == "again":
			if code != NOT_NOW:
				j["lost"] += 1
			if j["lost"] > cfg["lost_max"]:
				store.finish(j, "failed", code, "the start failed %d times, %s" % (j["lost"], "exit code %s" % code if not gone else "without a result"))
				tell(state, "queue job %d (agent %s) failed: %s. Log: master.py queue log %d" % (number, j["agent"], j["why"], number))
			else:
				store.requeue(j, None)
				j["attempt"] -= 1
		else:
			store.finish(j, what, code, why)
			if what == "failed" and (not listens or why.startswith("start not confirmed")):	# else the listener reports it
				tell(state, "queue job %d (agent %s) failed: %s. `queue retry %d` starts it again. Log: master.py queue log %d" % (
					number, j["agent"], why, number, number))
	store.update(change)
	return what != "running"


# ---- posts to the master: saved with the change they report, delivered once by their key ----

def tell(state, text):
	state.setdefault("outbox", []).append({"key": "queue-" + os.urandom(8).hex(), "text": text})


def _tell_row(state, row, why):
	"""Wake the master once for this reason of ROW."""
	if why not in row["start"]["told"]:
		row["start"]["told"].append(why)
		tell(state, "queue job %d (%s) does not start: %s. After a look: `queue release %d` or `queue cancel %d`" % (
			row["id"], "agent " + row["agent"] if row["agent"] else "reminder", why, row["id"], row["id"]))


def deliver():
	"""Post what waits in the outbox while a master lives. The key keeps a post that was made before a crash from being made again."""
	box = store.load().get("outbox")
	lock = starts.live_lock() if box else None
	for post in box if lock else ():
		inbox.post("queue", post["text"], quiet=True, owner=lock, answer_id=post["key"])

		def sent(state):
			state["outbox"] = [p for p in state["outbox"] if p["key"] != post["key"]]
		store.update(sent)


# ---- the look of the service ----

class Starter:
	"""The service's part for agent rows: the look, outside the queue lock, and its result, inside."""

	def __init__(self):
		self.blind, self.told = None, False

	def look(self, enabled):
		"""The decision for the waiting rows (see starts.decide), or None when there is none."""
		state = store.load()
		rows = [j for j in state["jobs"] if j["state"] == "waiting" and "start" in j]
		if not rows:
			return None
		cfg, facts = store.agent_settings(), starts.Facts(state)
		if not enabled:
			store.write("agents.json", {"at": facts.now, "why": {j["id"]: starts.SWITCHED_OFF for j in rows}})
			return None
		if cfg["hold_on_stop"] and not starts.held_all():
			post = starts.stop_post(state, facts)
			if post:
				starts.hold_all("the word stop in post %d of %s" % (post["inbox_id"], post.get("from")))
		look = starts.look_now(state, cfg, facts)
		out = starts.decide(state, facts, cfg, look)
		self.blind = self.blind or facts.now if look["blind"] else None
		self.told = self.told and self.blind is not None
		if self.blind is not None and not self.told and facts.now - self.blind >= starts.BLIND_SECONDS:
			self.told = True
			out["blind"] = "queue: no agent job starts: %s for 10 minutes" % look["room"]
		store.write("agents.json", {"at": facts.now, "why": out["why"]})
		return out

	@staticmethod
	def apply(state, out):
		"""Write the decision OUT into STATE; return the row that starts now, for the worker of the place, or None."""
		def waiting(number):
			row = store.job(state, number)
			return row if row and row["state"] == "waiting" else None

		for number, passed in out["passed"].items():
			if waiting(number):
				waiting(number)["start"]["passed"].update(passed)
		for number, why in out["drop"].items():
			if waiting(number):
				store.finish(waiting(number), "cancelled", why=why)
		for number, why in out["tell"].items():
			if waiting(number):
				_tell_row(state, waiting(number), why)
		for number in out["remind"]:
			row = waiting(number)
			if row and not row["start"]["held"]:
				store.finish(row, "done", 0)
				tell(state, "REMINDER of queue job %d%s: %s" % (number, " (T%s)" % row["task"] if row["task"] else "", row["start"]["text"]))
		if out.get("blind"):
			tell(state, out["blind"])
		row = waiting(out["start"]) if out["start"] else None
		if not row or starts.stopped(row, state, starts.live_lock()):
			return None
		row.update(state="copying", machine=starts.PLACE, run="smk-q-%s-%d-%s" % (state["id"], row["id"], os.urandom(3).hex()), offset=0, why=None,
		           started_ts=time.time(), argv=[sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "queue", "run-agent", str(row["id"])])
		return row

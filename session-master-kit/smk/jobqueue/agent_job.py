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

from smk.base.binding import for_master
from smk.ledger import access
from smk.agents import registry
from smk.agents import reviewers
from smk.agents import workdirs
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.jobqueue import starts
from smk.jobqueue import store
from smk.session import agent_asks
from smk.session import agent_commands
from smk.session import detach
from smk.session import home
from smk.session import identity
from smk.session import inbox
from smk.session import processes

RUN_ENV = "SMK_QUEUE_RUN_ID"	# the run id handed to a launcher of the settings; a registration that takes it over can be ended by a cancel
NOT_NOW = 75	# exit code of the wrapper: nothing has begun, the row waits again
GRACE = 60	# seconds between "end" and "kill": a killed launcher leaves its agent running
SPARED = "cancel: nothing was ended, because the queue cannot be certain that any process of agent %s is this job's; if one still runs, end it by hand"
ENDED = "cancel: the launcher of agent %s, which the queue started itself, was ended; if a process of the agent still runs, end it by hand"
USAGE = """usage: master.py queue agent JOB BRIEF --task N [--kind K] [--length short|long] [--provider P,..] [--model M] [--model-reason T] [--context-limit N|max-window] [--context-reason T] [--effort E]
                             [--limit MIN] [--follow-up] [--priority N] [--when LIST] [--base DIR] [--expect PATH,..] [--project KEY]
       master.py queue next "TEXT" --when LIST [--task N]
       LIST, all of them: T5, Q8, Q8=a, agent JOB, job N, date ISO, version X.Y.Z, file PATH, patch FILE in DIR
"""
_LAUNCHER = ("kind", "length", "model", "model-reason", "context-limit", "context-reason", "effort", "limit")	# passed on as they are
_OLD_REASON = "named when the job was queued, before a reason was asked for"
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
	        "out_to": home.PROJECT, "retries": 0, "argv": [], "project": project or (home.PROJECTS.current() if home.PROJECTS else "home"), "origin_v": 1, "origin_home": os.path.realpath(home.KIT_DIR + "/.."), "state_dir": home.STATE,
	        "state": "waiting", "machine": None, "run": None, "attempt": 1, "tries": 0, "lost": 0, "exit_code": None, "why": None, "added_ts": now,
	        "waiting_since": now, "started_ts": None, "ended_ts": None, "cancel": False, "offset": 0, "waiter": None, "marks": {},
	        "start": dict({"job": None, "brief": None, "sha": None, "providers": [], "options": {}, "follow_up": False, "fence": None, "base": None,
	                       "base_id": None, "expect": [], "when": [], "passed": {}, "held": None, "begun": None, "told": [], "later": None, "run_seen": None,
	                       "root": home.PROJECT}, **start)}


def _hand_in(row, base=None):
	"""Put ROW into the queue; return its number."""
	facts = starts.Facts(store.load())
	row["start"]["_pins"] = {ref: starts.pin(ref, facts) for ref in row["start"]["when"] if ref.startswith("Q") and "=" in ref}
	for ref in row["start"]["when"]:
		verdict, text = starts.condition(ref, dict(row, id=facts.state["next"]), facts)
		if verdict == "never":
			raise ValueError("this condition can never hold: " + text)

	def change(state):
		job = row["start"]["job"]
		same = [j for j in state["jobs"] if "start" in j and j["kind"] == "agent" and j["state"] not in store.FINAL]
		if job and not row["start"]["follow_up"] and any(j["start"]["job"] == job for j in same):
			raise ValueError("agent %s is in the queue already" % job)
		row["id"] = state["next"]
		if base:
			store.write(os.path.join("logs", "%d.base" % row["id"]), base)
		state["next"] += 1
		if store.blocked(row):
			raise ValueError("noservices marker exists or queue origin unknown")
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
	if follow and any(k in opt for k in ("kind", "length", "model", "effort")):
		raise ValueError("--follow-up uses the kind, length, model and effort of the earlier run")
	tasks = access.current(submod).parse_tasks(opt["task"])
	if not tasks:
		raise ValueError("--task needs a task number")
	project = registry.project_for_tasks(tasks)
	if opt.get("project") not in (None, project):
		raise ValueError("task %s belongs to %s, not to %s" % (opt["task"], project, opt["project"]))
	root = str(home.PROJECTS.folder(project)) if home.PROJECTS else home.PROJECT
	providers = [_provider(n) for n in opt.get("provider", "").split(",") if n.strip()]
	kind = _job_kind(opt, brief, entry, follow)
	from smk.agents import agent_context
	review = for_master(agent_context, submod).is_review(kind)
	reviewers.name_warning(job, kind)
	allowed = reviewers.reviewers() if review else None
	ran = ((entry or {}).get("agent_run") or {}).get("provider") if follow else None
	if ran and not providers:	# a saved session goes on where it is
		providers = [ran]
	if allowed is not None:
		providers = _review_providers(providers, allowed, opt)
	elif not providers:
		providers = [next(p.NAME for p in home.P.iter_providers() if p.AGENT_DEFAULT)]
	if len(providers) > 1 and ("model" in opt or "effort" in opt):
		raise ValueError("--model and --effort need one provider")
	start = {"job": job, "brief": brief, "sha": starts.sha_of(brief), "providers": list(dict.fromkeys(providers)), "follow_up": follow,
	         "options": {k: opt[k] for k in _LAUNCHER if k in opt}, "fence": lock["fence_token"], "root": root,
	         "expect": [os.path.abspath(os.path.expanduser(p)) for p in opt.get("expect", "").split(",") if p.strip()],
	         "when": starts.parse_when(opt["when"]) if "when" in opt else [], "run_seen": starts.newest_run(job),
	         "reason_asked": True}	# a row without it is of a kit which asked for no --context-reason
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
	if len(tasks) > 1:
		start["tasks"] = tasks
	row = _row("agent", job + (" (follow-up)" if follow else ""), tasks[0], start, int(opt.get("priority", 0)), project if home.PROJECTS else None)
	start = row["start"]
	if review:
		start["review"] = True
	first_waits = follow and any("start" in j and j["kind"] == "agent" and j["start"]["job"] == job and j["state"] not in store.FINAL for j in store.load()["jobs"])
	for name in [] if first_waits else start["providers"]:	# before the first run nobody can check its follow-up
		if starts.review_block(start, name):
			continue	# the row waits with that reason
		code, text = _checked(row, name, cfg)
		if code not in (0, 4):	# 4: no quota now
			raise ValueError("%s: the launcher refuses the start: %s" % (name, text))
	number = _hand_in(row, files)
	print("queue job %d added: agent %s%s" % (number, job, "" if start["base"] else "; base not pinned"))
	for path in starts.missing_files(start):
		print("  expected later: " + path)
	_note_service()
	return 0


def _job_kind(opt, brief, entry, follow):
	"""The kinds of the job: --kind, else those of the brief or the record; a follow-up keeps the earlier run's."""
	recorded = (entry or {}).get("job_kind")
	if opt.get("kind") or follow:
		return opt.get("kind") or recorded
	from smk.agents import briefs
	try:
		with open(brief, encoding="utf-8-sig", errors="replace") as handle:
			named = briefs._launch_kinds(handle.read())
	except OSError:
		named = None
	return ",".join(k for k in (named, recorded) if k)


def _review_providers(given, allowed, opt):
	"""The providers of a review row while only ALLOWED may review: the named ones, each checked, else the reviewers installed here."""
	model = opt.get("model")
	try:
		if given:
			for name in given:
				reviewers.check("review", name, model)
			return given
		target = home.P.infer_provider_from_model(model or "")
		if target:
			reviewers.check("review", target, model)
			return [target]
	except ValueError as ex:
		raise ValueError(str(ex))
	found = [n for n in allowed if home.P.get_provider(n).agent_executable(home.P.get_provider(n).BINS[0])]
	names = found or allowed or reviewers.ticked_providers()
	if len(names) > 1 and (model or "effort" in opt):
		names = [reviewers.pick(strict=False)]
	return names


def queue_repeat(job, brief, tasks, provider, model, project, root):
	"""Queue the part JOB of a review that overran, for the launcher of that review; return "" or why it was not queued."""
	try:
		lock = starts.live_lock()
		if not lock:
			raise ValueError("no live master session")
		cfg = _ready()
		if not tasks:
			raise ValueError("the review has no task")
		start = {"job": job, "brief": os.path.abspath(brief), "sha": starts.sha_of(brief), "providers": [provider], "follow_up": False,
		         "options": dict({"kind": "review"}, **({"model": model} if model else {})), "fence": lock["fence_token"], "root": root,
		         "expect": [], "when": [], "run_seen": None}
		start["review"] = True
		if len(tasks) > 1:
			start["tasks"] = list(tasks)
		allowed = reviewers.reviewers(explicit=True)
		if allowed is not None and provider not in allowed:	# unticked since the first start
			start["providers"] = reviewers.reviewers() or [provider]
			start["options"] = {"kind": "review"}
		row = _row("agent", job, tasks[0], start, 0, project if home.PROJECTS else None)
		name = start["providers"][0]
		code, text = (0, "") if starts.review_block(start, name) else _checked(row, name, cfg)
		if code not in (0, 4):
			raise ValueError("the launcher refuses the start: %s" % text)
		_hand_in(row, None)
	except (ValueError, KitError, OSError) as ex:
		return str(ex).splitlines()[0]
	return ""


def _provider(name):
	provider = home.P.get_provider(home.P.canonical_provider(name.strip()))
	if not provider:
		raise ValueError("unknown provider: " + name)
	return provider.NAME


def _base_id(files):
	from smk.copies import copies
	return for_master(copies, submod)._base_id({k: [v] for k, v in files.items()})


def remind(args):
	"""`queue next TEXT --when LIST`: wake the master once with TEXT when the conditions hold."""
	_master()
	_ready()
	words, opt = _options(args, ("when", "task"))
	if len(words) != 1 or not words[0].strip() or "when" not in opt:
		raise ValueError('"TEXT" and --when LIST are needed\n' + USAGE)
	tasks = access.current(submod).parse_tasks(opt["task"]) if "task" in opt else [None]
	if not tasks:
		raise ValueError("--task needs a task number")
	task = tasks[0]
	number = _hand_in(_row("next", words[0], task, {"when": starts.parse_when(opt["when"]), "text": words[0]}))
	print("queue job %d added: a reminder" % number)
	_note_service()
	return 0


def release(*numbers):
	"""`queue release ID...`: release() of each row; the first which cannot be released is told, the others are released all the same."""
	done, failed = [], []
	for number in numbers:
		try:
			done.append(_release(number))
		except ValueError as ex:
			failed.append(str(ex))
	if failed:
		raise ValueError("; ".join(failed + done))
	return "\n".join(done)


def _release(what):
	"""`queue release ID|all`: the master approves the present brief, base and answers of one row, or all rows without a hold of their own."""
	if what != "all":
		row = store.job(store.load(), int(what))
		if row and "start" not in row:	# a command job, held by anyone and released by anyone
			return store.action("release", int(what))
	lock = _master()
	if what == "all":
		seen = starts.holds_seen()	# before the rows: a hold which arrives during the release stays
		def change(state):
			rows = [j for j in state["jobs"] if j["state"] == "waiting" and "start" in j and j["state_dir"] == home.STATE]
			for j in rows:
				if j["kind"] == "agent":
					j["start"]["fence"] = lock["fence_token"]
			return len(rows), [j["id"] for j in rows if j["start"]["held"]]
		count, own = store.update(change)
		lifted = bool(starts.held_all())
		starts.release_all(seen)	# after the save: a crash in between leaves them held
		return "%d released%s%s" % (count - len(own), "; the hold of all agent jobs is lifted" if lifted and not starts.held_all() else "",
		                           "; still held on their own: %s (`queue release ID`)" % ", ".join(map(str, own)) if own else "")
	number, seen = int(what), store.load()
	row = store.job(seen, number)
	if not row or row["state"] != "waiting" or "start" not in row:
		raise ValueError("job %d is no waiting agent job or reminder" % number)
	if row["state_dir"] != home.STATE:
		raise ValueError("job %d belongs to another installation; release it there" % number)
	start, facts, files = row["start"], starts.Facts(seen), None
	new = {"fence": lock["fence_token"], "held": None, "told": [], "later": None}
	if row["kind"] == "agent":
		new.update(sha=starts.sha_of(start["brief"]), run_seen=starts.newest_run(start["job"]))
		if new["sha"] is None:
			raise ValueError("the brief cannot be read: " + start["brief"])
		if start["base"]:
			files = starts.tree_files(start["base"])
			new["base_id"] = _base_id(files)
	accepted = {ref: starts.accepts(ref, row, facts) for ref in start["when"]}
	new["passed"] = dict(start["passed"], **{ref: value for ref, value in accepted.items() if value is not None})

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
		"SMK_QUEUE_RUN", "SMK_QUEUE_NAME", RUN_ENV, "SESSION_MASTER_FENCE_TOKEN", "SESSION_MASTER_SESSION_ID", detach.ENV, detach.NOTE_ENV)}
	env["TASK"] = ",".join(map(str, row["start"].get("tasks") or [row["task"]]))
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


def mine_after_start(number, run):
	"""The last check before replacing this process with the launcher."""
	row = store.job(store.load(), number)
	return bool(row and row.get("run") == run and not row["cancel"] and not store.blocked(row))


def run_agent(number):
	"""`queue run-agent N`, in the place of the job: check everything again, note the start, become the launcher."""
	run = os.environ.get("SMK_QUEUE_RUN")

	def mine(state):
		row = store.job(state, number)
		if row and run and not store.blocked(row) and "start" in row and row["kind"] == "agent" and row["run"] == run and row["state"] in store.ACTIVE and not row["cancel"] and not row["start"]["begun"]:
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
	options = dict(row["start"]["options"])
	full = options.get("context-limit", "").strip().lower() in ("max", "max-window")	# no smaller window is asked for: no reason goes with it
	if full:	# a project's own launcher need not know the option
		options.pop("context-reason", None)
	elif "review" in options.get("kind", "").split(",") and "context-limit" in options:	# queued by a kit which asked for no reason
		options.setdefault("context-reason", _OLD_REASON)
	copied = dict(row, start=dict(row["start"], brief=brief, options=options))	# what the launcher gets
	provider, whys, names = None, [], row["start"]["providers"]
	if row["start"]["follow_up"]:	# handed in before the first run: that run decided
		names = [n for n in names if n == ((facts.entry(row["start"]["job"]) or {}).get("agent_run") or {}).get("provider")] or names
	for name in names:
		why = starts.review_block(row["start"], name) or look["provider"](name, row["start"]["options"].get("kind"))
		if not why:
			code, why = _checked(copied, name, cfg)
			if code not in (0, 4) and "--context-reason" in why and not (full or row["start"].get("reason_asked") or "context-reason" in options):
				options["context-reason"] = _OLD_REASON	# only the launcher knows a review named by the brief, the record or the earlier run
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
	env, offer = _environment(row, look["lock"]), None
	run_id = registry.unstarted_run(facts.entry(row["start"]["job"])) or os.urandom(12).hex()
	if cfg["launchers"].get(provider):
		run_id, offer = None, run_id
		env[RUN_ENV] = offer
	argv = _command(dict(copied, start=dict(copied["start"], begun={"run_id": run_id})), provider, cfg)

	def begin(state):
		row = mine(state)
		why = starts.stopped(row, state, starts.live_lock()) if row else "this start is not wanted any more"
		if why:
			return why
		row["start"]["begun"] = {"run": run, "at": time.time(), "pid": os.getpid(), "start": PC.lock_process_start(os.getpid()), "provider": provider,
		                         "run_id": run_id, "offer": offer}
	why = store.update(begin)
	if why:
		return not_now(why)
	sys.stdout.flush()
	if not mine_after_start(number, run):
		return NOT_NOW
	os.execvpe(argv[0], argv, env)


# ---- what became of a start ----

def _see(begun, entry):
	"""Note what the queue saw of its run: at first sight the run id and the processes, later a new process of the same run id."""
	pairs = [[entry[name + "_pid"], entry.get(name + "_lstart")] for name in ("launcher", "worker") if entry.get(name + "_pid")]
	if not (begun.get("seen") or "procs" in begun):
		begun.update(seen=entry.get("run_id"), seen_start=entry.get("launcher_lstart"), procs=pairs)
	elif begun.get("seen") and entry.get("run_id") == begun["seen"]:
		begun.setdefault("procs", []).extend(pair for pair in pairs if pair not in begun["procs"])


def _killable(begun, entry):
	"""THE check before a process of an agent is ended: the start named or offered a run id, the run that was seen and the run of the
	record both have it, and the process id and start time are ones the queue saw of it. A process id alone proves nothing: a later
	process can get the same one. None: end none."""
	named = begun.get("run_id") or begun.get("offer")
	if not named or begun.get("seen") != named or entry.get("run_id") != named:
		return None
	for name in ("launcher", "worker"):
		pid, start = entry.get(name + "_pid"), entry.get(name + "_lstart")
		if [pid, start] in begun.get("procs", ()) and identity.identity_state(pid, start) == "alive":
			return pid
	return None


def _outcome(row, code, finished=None):
	"""(state, why) of a ROW with `begun` whose supervisor has ended (at FINISHED): "running" while its agent lives, else "done", "reported" or "failed"."""
	begun, facts = row["start"]["begun"], starts.Facts({"jobs": []})
	entry = facts.entry(row["start"]["job"])
	# a launcher that detaches returns 0 once its copy has registered the run, under the process of that copy
	# only for a launcher of the settings, which takes no run id, and only until its run has been seen once
	# such a copy has registered before the launcher ended: a later run is somebody else's
	new = (code == 0 and entry and not (begun.get("run_id") or begun.get("seen")) and entry.get("run_id") != row["start"].get("run_seen")
	       and begun["at"] - 2 <= starts.listening.added(entry) <= (finished or time.time()))
	# the run seen before, or a later one of the same launcher process
	same = entry and begun.get("seen") and (entry.get("run_id") == begun["seen"] or
	                                        begun.get("seen_start") and entry.get("launcher_lstart") == begun["seen_start"])
	mine = entry and (entry.get("launcher_pid") or entry.get("worker_pid")) and (new or same or starts.owns(row, entry))
	if not mine:
		if not begun.get("seen") and begun["start"] and PC.pid_alive(begun["pid"]) and PC.lock_process_start(begun["pid"]) == begun["start"]:
			return "running", None
		if row["cancel"]:
			begun["spared"] = SPARED % row["start"]["job"]
			return "failed", begun["spared"]
		if begun.get("seen"):
			return "failed", "a later run of the name took the record of this one: read its status file"
		return "failed", "start not confirmed: the launcher ended%s before the agent was registered" % ("" if code is None else " with exit code %d" % code)
	if not (row["cancel"] and "procs" in begun):	# after a cancel only what was seen before it counts
		_see(begun, entry)	# saved by settle
	if starts.running(entry):
		if row["cancel"]:	# nobody else can end it any more
			pid = _killable(begun, entry)
			if not pid:
				begun["spared"] = SPARED % row["start"]["job"]	# kept: the row says it also after the agent has ended
				return "running", begun["spared"]
			begun.pop("spared", None)
			PC.terminate(pid)
		return "running", None
	state, line = starts.result_of(entry, facts)
	if state == "reported" and code:
		return "failed", "exit code %s" % code
	return state, None if state == "done" else line


def settle(number, run, gone, code, offset, cfg, finished=None, cancelled=False, advance=None):
	"""The supervisor of the agent row NUMBER has ended (GONE: without a result; CANCELLED: it ended the launcher for a cancel). True when its run
	can be removed."""
	row = store.job(store.load(), number)
	if not row or row["run"] != run or row["state"] not in store.ACTIVE:
		return True
	if store.stop_requested(row):
		return False
	begun = row["start"]["begun"]
	what, why = _outcome(row, code, finished) if begun else ("again", None)
	ended = ENDED % row["start"]["job"] if cancelled else None
	entry, lost = None, False
	if begun and what == "failed" and not row["cancel"]:
		entry = starts.Facts({"jobs": []}).entry(row["start"]["job"])
		if entry and not (starts.owns(row, entry) or begun.get("seen") and entry.get("run_id") == begun["seen"]):
			entry = None	# the record of another run tells nothing about this one
		lost = starts.lost_to_signal(row, code, why, gone, entry)
	listens = starts.listens(starts.live_lock())

	def change(state):
		j = store.job(state, number)
		if not j or j["run"] != run or j["state"] not in store.ACTIVE:
			return
		if store.stop_requested(j) or store.needs_exit(j) != store.needs_exit(row):
			return False
		if advance:
			advance(j)
		else:
			j["offset"] = offset
		j["unsure"] = False
		if begun:
			j["start"]["begun"].pop("spared", None)
			j["start"]["begun"].update({k: begun[k] for k in ("spared",) if k in begun})
		if begun and "seen" in begun:
			j["start"]["begun"].update(seen=begun["seen"], seen_start=begun.get("seen_start"), procs=begun.get("procs", []))
		if what == "running":
			j.update(state="running", why=why and ended or why or j["why"])
		elif j["cancel"] or j.get("why") == store.STOPPED and (what == "again" or lost):
			store.finish(j, "cancelled", code, ended or (begun or {}).get("spared"))
		elif what == "again":
			if code != NOT_NOW:
				j["lost"] += 1
			if j["lost"] > cfg["lost_max"]:
				store.finish(j, "failed", code, "the start failed %d times, %s" % (j["lost"], "exit code %s" % code if not gone else "without a result"))
				tell(state, "queue job %d (agent %s) failed: %s. Log: master.py queue log %d" % (number, j["agent"], j["why"], number), j)
			else:
				store.requeue(j, None)
				j["attempt"] -= 1
		elif lost:
			note = "its run was ended from outside (%s), put back once" % ("no result" if code is None else "exit %s" % code)
			store.requeue(j, note)
			j["start"].update(begun=None, again=True, run_seen=(entry or {}).get("run_id") or j["start"].get("run_seen"),
			                  later={"until": time.time() + store.agent_settings()["gap_seconds"], "why": note})
			tell(state, "queue job %d (agent %s): %s. It starts again by the usual rules; `queue cancel %d` ends it." % (number, j["agent"], note, number), j)
		else:
			store.finish(j, what, code, why)
			if what == "reported" and not listens:
				tell(state, "queue job %d finished with a note: %s" % (number, why), j)
			if what == "failed" and (not listens or why.startswith("start not confirmed")):	# else the listener reports it
				tell(state, "queue job %d (agent %s) failed: %s. `queue retry %d` starts it again. Log: master.py queue log %d" % (
					number, j["agent"], why, number, number), j)
	return store.update(change) is not False and what != "running"


# ---- posts to the master: saved with the change they report, delivered once by their key ----

def tell(state, text, row=None):
	state.setdefault("outbox", []).append({"key": "queue-" + os.urandom(8).hex(), "text": text, "state_dir": row["state_dir"] if row else home.STATE})


def _tell_row(state, row, why):
	"""Wake the master once for this reason of ROW."""
	start = row["start"]
	if why in start["told"]:
		return
	start["told"].append(why)
	if start.get("_pins") and any(expected in why for expected in start["_pins"].values()) and "wait again" in why.lower():
		start.update(held={"by": "check", "why": why}, passed={})
		tell(state, "queue job %d held. %s" % (row["id"], why), row)
	else:
		tell(state, "queue job %d (%s) does not start: %s. After a look: `queue release %d` or `queue cancel %d`" % (
			row["id"], "agent " + row["agent"] if row["agent"] else "reminder", why, row["id"], row["id"]), row)


def deliver():
	"""Post what waits in the outbox while a master lives. The key keeps a post that was made before a crash from being made again."""
	box = store.load().get("outbox")
	lock = starts.live_lock() if box else None
	def owner_of(post):
		"""The installation a waiting post belongs to; a row of an earlier kit names it only through its job."""
		number = re.match(r"(?:REMINDER of )?queue job (\d+)\b", post.get("text") or "")
		if post.get("state_dir") or not number:
			return post.get("state_dir") or home.STATE
		return (store.job(store.load(), int(number.group(1))) or {}).get("state_dir")	# None: the job is gone, nobody knows

	for post in [p for p in box if owner_of(p) is None and not p.get("reported")] if lock else ():
		inbox.post("queue", "Kept, its installation is unknown (the job is gone): " + post["text"], quiet=True, owner=lock, answer_id=post["key"])

		def reported(state):
			for p in state["outbox"]:
				if p["key"] == post["key"]:
					p["reported"] = True
		store.update(reported)

	for post in [p for p in box if owner_of(p) == home.STATE] if lock else ():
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
		cfg, facts = store.agent_settings(), starts.Facts(state)
		read = starts.read_by_now(state, facts)
		if not rows:
			return {"start": None, "remind": [], "drop": {}, "tell": {}, "why": {}, "passed": {}, "read": read} if read else None
		if not enabled:
			store.write("agents.json", {"at": facts.now, "why": {j["id"]: starts.SWITCHED_OFF for j in rows}})
			return None
		look = starts.look_now(state, cfg, facts)
		out = dict(starts.decide(state, facts, cfg, look), read=read)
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
			return row if row and row["state"] == "waiting" and not store.blocked(row) else None

		for number in out.get("read", ()):
			row = store.job(state, number)
			if row and row["state"] in ("failed", "reported"):
				row.update(state="done", why=None)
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
				if why := starts.recheck(row, state):
					_tell_row(state, row, why)
					continue
				store.finish(row, "done", 0)
				tell(state, "REMINDER of queue job %d%s: %s" % (number, " (T%s)" % row["task"] if row["task"] else "", row["start"]["text"]), row)
		if out.get("blind"):
			tell(state, out["blind"])
		row = waiting(out["start"]) if out["start"] else None
		if not row or starts.stopped(row, state, starts.live_lock()):
			return None
		row.update(state="copying", machine=starts.PLACE, run="smk-q-%s-%d-%s" % (state["id"], row["id"], os.urandom(3).hex()), offset=0, why=None,
		           started_ts=time.time(), argv=[sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "queue", "run-agent", str(row["id"])])
		return row

"""`master.py queue ...`."""
import json
import math
import os
import sys
import time

from smk.base import platform_compat as PC
from smk.jobqueue import agent_job
from smk.jobqueue import plan
from smk.jobqueue import service
from smk.jobqueue import starts
from smk.jobqueue import store
from smk.jobqueue import waiters
from smk.session import agent_commands
from smk.session import home

USAGE = """usage: master.py queue add [--title T] [--task N] [--agent JOB] [--kind K] [--needs TAG,..] [--prefer M,..] [--only M,.. --why-only TEXT] [--not M,..] [--cpus N|--alone] [--mem GB]
                             [--minutes N] [--priority N] [--after ID,..] [--tree DIR] [--out PATH,..] [--retries N] [--wait]
                             [--background | --why-main TEXT] [--disk light|heavy] [--repeatable] [--key NAME] -- COMMAND...
       master.py queue status [--json] | show ID | log ID | wait ID | cancel ID [--give-up] | finish ID CODE | retry ID | first ID
       master.py queue pause [MACHINE] | resume [MACHINE] | machines | test MACHINE | start | stop
       master.py queue move ID up|down|top | move ID before OTHER | hold ID|agents | release ID...|all | status --agents
       master.py queue works ID CONTAINER|pgid:N
""" + agent_job.USAGE.replace("usage:", "      ")
_TEXT = ("title", "agent", "kind", "tree", "key", "disk", "why-only", "why-main")
_FLAGS = ("wait", "background", "repeatable", "alone")
_LIST = ("needs", "only", "prefer", "not", "after", "out")
_WHOLE = ("task", "cpus", "priority", "retries")
_REAL = ("mem", "minutes")
NOTE_CHECK = 600	# seconds between two looks of a waiter for a job that ended without a note
WHY_LETTERS = 15


def add(args):
	cut = args.index("--") if "--" in args else len(args)
	argv, rest, opt, flags = args[cut + 1:], list(args[:cut]), {}, set()
	while rest:
		name = rest.pop(0)
		key = name[2:]
		if name.startswith("--") and key in _FLAGS:
			flags.add(key)
			continue
		if not name.startswith("--") or key not in _TEXT + _LIST + _WHOLE + _REAL or not rest:
			raise ValueError("unknown option or missing value: " + name)
		value = rest.pop(0)
		if key in _LIST:
			opt[key] = opt.get(key, []) + [v for v in value.split(",") if v]
		elif key == "cpus" and value == "all":
			flags.add("alone")
		elif key in _WHOLE:
			opt[key] = int(value)
		elif key in _REAL:
			opt[key] = float(value)
		else:
			opt[key] = value
	wait = "wait" in flags
	if not argv:
		raise ValueError("missing: -- COMMAND")
	runners, cfg = store.settings()
	if not runners:
		raise ValueError('no machine is set up: list them under "machine": {"runners": [...]} in the project config')
	tree = os.path.abspath(opt["tree"]) if "tree" in opt else None
	if tree and not os.path.isdir(tree):
		raise ValueError("no such folder: " + tree)
	for rel in opt.get("out", []):
		if os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/"):
			raise ValueError("--out takes paths inside the job's folder: " + rel)
	unknown = sorted(set(opt.get("only", []) + opt.get("prefer", []) + opt.get("not", [])) - {r["name"] for r in runners})
	if unknown:
		raise ValueError("unknown machine: " + ", ".join(unknown))
	minutes = opt.get("minutes", cfg["minutes"])
	if not (opt.get("cpus", 1) >= 1 and minutes > 0 and opt.get("mem", 0) >= 0 and opt.get("retries", 0) >= 0):
		raise ValueError("--cpus and --minutes are above 0, --mem and --retries not below 0")
	if not (math.isfinite(minutes * 60) and math.isfinite(opt.get("mem", 0))):
		raise ValueError("--minutes or --mem is too large")
	# nobody names a last-resort machine as a mere wish: without a reason --only would be moved away from it
	if opt.get("only") and not opt.get("why-only") and all(r.get("last_resort") for r in runners if r["name"] in opt["only"]):
		opt["why-only"] = "only a last-resort machine was named"
	now = time.time()
	entry = {"title": " ".join((opt.get("title") or " ".join(argv)).split())[:120], "task": opt.get("task"), "agent": opt.get("agent"),
	         "kind": opt.get("kind"), "needs": opt.get("needs", []), "only": opt.get("only", []), "not": opt.get("not", []),
	         "cpus": opt.get("cpus", 1), "mem_gb": opt.get("mem", 0), "minutes": minutes, "priority": opt.get("priority", 0),
	         "after": [int(n) for n in opt.get("after", [])], "tree": tree, "cwd": os.getcwd(), "outs": opt.get("out", []),
	         "out_to": tree or os.getcwd(), "retries": opt.get("retries", 0), "argv": argv, "project": home.PROJECTS.current() if home.PROJECTS else "home",
	         "state_dir": home.STATE, "state": "waiting", "machine": None, "run": None, "attempt": 1, "tries": 0, "lost": 0,
	         "exit_code": None, "why": None, "added_ts": now, "waiting_since": now, "started_ts": None, "ended_ts": None, "cancel": False,
	         "offset": 0, "waiter": waiters.me() if wait else None,
	         "marks": agent_commands.marks() if agent_commands.started_agent() else {}}
	if "background" in flags and "alone" in flags:
		raise ValueError("a background job shares its machine: --background or --alone, not both")
	if "background" in flags:
		entry["class"] = "background"
	_why_main(entry, opt.get("why-main"), cfg["require_why_main"])
	if "repeatable" in flags:
		entry["repeatable"] = True
	if opt.get("disk", "light") not in ("light", "heavy"):
		raise ValueError("--disk takes light or heavy")
	entry.update({name: opt[name] for name in ("key", "disk", "prefer") if name in opt})
	if opt.get("why-only"):
		entry["only_why"] = " ".join(opt["why-only"].split())[:80]
	if "alone" in flags:	# any machine: all the processors of the one it gets, and no background job there
		entry["alone"] = True
	store.shrink(entry)
	digest = _tree_digest(tree) if "repeatable" in flags and tree and not entry["outs"] else None
	seen = store.read("machines.json").get("machines") or {}

	def change(state):
		missing = [n for n in entry["after"] if not store.job(state, n)]
		if missing:
			raise ValueError("--after: no such job: %d" % missing[0])
		rows = plan.machines(runners, state, seen, cfg)
		why = plan.refused(entry, rows)
		if len(why) == len(rows):
			raise ValueError("no machine may ever run this job: " + "; ".join("%s: %s" % kv for kv in why.items()))
		own = not store.reservation(entry)	# every reservation holds room of its own
		green = own and digest and next((j for j in state["jobs"] if j["state"] == "done" and j.get("repeatable") and j.get("tree_digest") == digest
		                         and _same(j, entry) and _stands(j, entry, rows, state)), None)
		if green:
			return green["id"], "reused: the same command passed on the same files"
		old = next((j for j in state["jobs"] if own and j["state"] == "waiting" and entry["agent"] and j.get("agent") == entry["agent"]
		            and j.get("tree") == entry["tree"] and _same(j, entry)
		            and _place(j) == _place(entry)), None)
		if old and all(old.get(k) == entry.get(k) for k in _OPTIONS):	# the tree is copied at the start: one run serves both
			old["merged"] = old.get("merged", 0) + 1
			old["waiter"] = entry["waiter"] or old["waiter"]
			return old["id"], "merged: the same job waits already"
		entry["id"] = state["next"]
		state["next"] += 1
		state["jobs"].append(entry)
		if old and not old.get("merged") and old["id"] not in store.needed(state):	# the newer one takes its place
			entry.update(rank=old.get("rank", old["id"]), waiting_since=old["waiting_since"])
			store.finish(old, "cancelled", why="superseded by job %d" % entry["id"])
		return entry["id"], None

	number, note = store.update(change)
	print("queue job %d added" % number, flush=True)
	if note:
		print("queue job %d %s" % (number, note), file=sys.stderr)
	if not store.service_alive():
		print("NOTE: the queue service does not run; `master.py queue start` starts it", file=sys.stderr)
	return follow(number) if wait else 0


def _why_main(entry, why, kinds):
	"""Keep in ENTRY why it is a main job; ValueError when a job of one of KINDS says too little."""
	why = " ".join((why or "").split())[:200]
	if "class" in entry:	# a background job is not a main job
		return
	if entry["kind"] in kinds and sum(c.isalpha() for c in why) < WHY_LETTERS:
		raise ValueError('a main job of kind %s needs a reason (setting "queue": "require_why_main"): add --why-main "why it cannot run in the '
		                 'background" (%d letters or more), or --background' % (entry["kind"], WHY_LETTERS))
	if why:
		entry["why_main"] = why


_OPTIONS = ("title", "task", "kind", "needs", "only", "not", "cpus", "mem_gb", "minutes", "priority", "after", "outs", "retries",
            "class", "disk", "repeatable", "key", "prefer", "only_why", "alone", "why_main")


def _same(a, b):
	"""The same command of the same project and owning installation."""
	return (a.get("state_dir") == b.get("state_dir") and a.get("project") == b["project"]
	        and a["argv"] == b["argv"] and a.get("blobs") == b.get("blobs"))


def _place(job):
	"""Where JOB may run and, without a tree, the folder it runs in: jobs that differ here do not replace each other."""
	return (sorted(job["only"]), job.get("only_why"), sorted(job.get("prefer") or ()), sorted(job["not"]), sorted(job["needs"]),
	        None if job.get("tree") else job.get("cwd"))


def _stands(green, entry, rows, state):
	"""True when the pass of GREEN answers ENTRY: ENTRY may run on its machine, and what ENTRY follows had succeeded before it started."""
	if (entry["only"] and green["machine"] not in entry["only"]
	    or not any(m["name"] == green["machine"] and not plan.why_never(entry, m) for m in rows)):
		return False
	for number in entry["after"]:
		other = store.job(state, number)
		if other["state"] != "done" or (other.get("ended_ts") or 0) > (green.get("started_ts") or 0):
			return False
	return True


def _tree_digest(tree):
	"""The checksum the service records when it sends TREE."""
	files, links = [], []
	root = os.path.realpath(tree)
	for folder, dirs, names in os.walk(root):
		for name in [d for d in dirs if d in service.SKIP or os.path.islink(os.path.join(folder, d))]:
			dirs.remove(name)
			if name not in service.SKIP:
				names.append(name)
		for name in names:
			full = os.path.join(folder, name)
			rel = os.path.relpath(full, root).replace(os.sep, "/")
			if os.path.islink(full):
				target = os.readlink(full)
				if not os.path.isabs(target) and (os.path.realpath(full) + os.sep).startswith(root + os.sep):
					links.append([rel, target])
			elif os.path.isfile(full):
				files.append([rel, service._sha(full), os.stat(full).st_mode & 0o777])
	return service.digest(files, links)


def follow(number):
	"""Pass on the log of job NUMBER until it ends; return its exit code. This process becomes the small waiter where the system can
	replace a process: same number, same start time."""
	if not PC.is_windows():
		store.end_note(number)
		sys.stdout.flush()
		sys.stderr.flush()
		command = [sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "queue", "note", str(number)]
		PC.exec_replace([sys.executable, "-I", "-S", os.path.join(home.KIT_DIR, "smk", "cli", "queue_waiter.py"),
		                 store.log_file(number), store.note_file(number), waiters.beat_file(store.log_file(number), waiters.me()), str(NOTE_CHECK), *command])
	return _follow_here(number)


def _touch(path):
	"""The sign of life of a waiter (waiters.py)."""
	try:
		with open(path, "a"):
			os.utime(path)
	except OSError:
		pass


def _follow_here(number):
	"""follow() in this process, for a system that cannot replace it."""
	offset, seen, beat = 0, None, waiters.beat_file(store.log_file(number), waiters.me())
	while True:
		_touch(beat)
		seen = store.unfinished(number, seen)	# the whole queue is read only when this cannot tell
		if not seen:
			before = store.mark()
			entry = store.job(store.load(), number)
		try:
			with open(store.log_file(number), "rb") as f:
				f.seek(offset)
				data = f.read()
			offset += len(data)
			sys.stdout.write(data.decode("utf-8", "replace"))
			sys.stdout.flush()
		except OSError:
			pass
		if not seen and (entry is None or entry["state"] in store.FINAL):
			code, text = store.end_text(number, entry)
			print(text, file=sys.stderr)
			return code
		seen = seen or before
		time.sleep(1)


def status_lines(view):
	counts = view["counts"]
	lines = ["queue%s%s: %d waiting, %d running; 24 h: %d done, %d failed, %d reported without STATUS: DONE" % (
		" PAUSED" if view["paused"] else "", "" if view["service"] else " (SERVICE NOT RUNNING)", counts["waiting"], counts["running"],
		counts["done_24h"], counts["failed_24h"], counts.get("reported_24h", 0))]
	lines += main_lines(view)
	lines += [store.elsewhere_line(row) for row in view.get("other_queues", ())]
	lines += machine_lines(view)
	blind = [m["name"] for m in view["machines"] if "macos" in m["tags"]]
	if blind:
		lines.append("  hanging jobs are not watched on %s: macOS gives no counters per job" % ", ".join(blind))
	lines += agent_lines(view)
	for j in view["jobs"]:
		extra = j["waiting_for"] or ""
		if j["state"] in store.FINAL and j["exit_code"] is not None and not extra.startswith("exit code"):
			extra = "exit code %d %s" % (j["exit_code"], extra)
		if j["state"] == "waiting" and j.get("waits"):
			extra += " (so far: %s)" % j["waits"]
		lines.append("%4d %-9s %-10s %s%s" % (j["id"], j["state"], j["machine"] or "-", j["title"][:60],
		                                      "  [%s]" % extra.strip() if extra else ""))
		if j.get("why_main") and j["state"] not in store.FINAL:
			lines.append("       main: %s" % j["why_main"])
	return lines


def main_lines(view):
	count = view["counts"].get("main_24h")
	if not count:
		return []
	said = ", ".join("%s (%d)" % tuple(row) for row in view["main_reasons"])
	return ["  main jobs in 24 h: %d%s" % (count, "; reasons: " + said if said else "")]


def agent_lines(view):
	part = view["agents"]
	if not part["rows"] and not part["hold"]:
		return []
	return ["agents, in this order%s:" % (" (HELD: %s)" % part["hold"] if part["hold"] else "")] + [
		"%4d %-9s %-10s %s%s  [%s]" % (r["id"], "reminder" if r["kind"] == "next" else "agent", ",".join(r["providers"]) or "-", r["title"][:60],
		                               " T%s" % r["task"] if r["task"] else "", r["why"]) for r in part["rows"]]


def claim_line(held=()):
	"""What a new master must know of the waiting agent rows, or None. HELD: the rows which starts.resume() left held for it."""
	rows, lock = [j for j in store.load()["jobs"] if j["state"] == "waiting" and "start" in j and j["state_dir"] == home.STATE], starts.live_lock()
	agents = [j for j in rows if j["kind"] == "agent"]
	if not rows:
		return None
	need = sum(bool(starts.held_all() or j["start"]["held"] or not lock or lock["fence_token"] != j["start"]["fence"]) for j in agents)
	line = "queue: %d agents and %d reminders wait%s (`queue status --agents`)" % (
		len(agents), len(rows) - len(agents), ", %d need your release" % need if need else "")
	if held:
		line += "\nheld for the new master; release them: master.py queue release %s" % " ".join(map(str, held))
	return line


def machine_lines(view):
	return ["  %-10s %-10s load %s/%g, %d/%d places, %s GB memory, %s GB disk: %s" % (
		m["name"], m["state"], "?" if m["load1"] is None else "%.1f" % m["load1"], m["max_load"], m["slots_used"], m["slots"],
		"?" if m["mem_free_gb"] is None else "%.1f" % m["mem_free_gb"], "?" if m["disk_free_gb"] is None else "%.0f" % m["disk_free_gb"],
		m["reason"]) for m in view["machines"]]


def test(name):
	"""Connect to one machine and look at it."""
	runners, cfg = store.settings()
	runner = next((r for r in runners if r["name"] == name), None)
	if not runner:
		raise ValueError("unknown machine: " + name)
	link, t0 = service.Link(runner, cfg), time.time()
	try:
		link.open()
		look = link.call("probe")
	except OSError as ex:
		print("%s: %s: %s" % (name, "REFUSED" if isinstance(ex, service.Refused) else "NOT REACHABLE", ex))
		return 1
	finally:
		link.close()
	print("%s: ok in %.1f s: %s" % (name, time.time() - t0, json.dumps(look)))
	return 0


def cli(args):
	sub, rest = (args[0], args[1:]) if args else ("status", [])
	try:
		if sub == "add":
			return add(rest)
		if sub == "agent":
			return agent_job.hand_in(rest)
		if sub == "next":
			return agent_job.remind(rest)
		if sub == "run-agent" and len(rest) == 1:
			return agent_job.run_agent(int(rest[0]))
		if sub == "release" and rest and ("all" not in rest or len(rest) == 1):
			print(agent_job.release(*rest))
			return 0
		if sub == "hold" and rest == ["agents"]:
			starts.hold_all("by hand")
			print("all agent jobs are held (`queue release all`)")
			return 0
		if sub == "move" and (len(rest) == 2 or len(rest) == 3 and rest[1] == "before"):
			print(store.action("move", int(rest[0]), where=rest[1], other=int(rest[2]) if len(rest) == 3 else None))
			return 0
		if sub == "status" and rest == ["--agents"]:
			print("\n".join(agent_lines(store.view()) or ["no agent job or reminder waits"]))
			return 0
		if sub == "finish" and len(rest) == 2:
			print(store.action("finish", int(rest[0]), code=int(rest[1])))
			return 0
		if sub == "works" and len(rest) == 2:
			print(store.action("works", int(rest[0]), where=rest[1]))
			return 0
		if sub == "cancel" and len(rest) == 2 and rest[1] == "--give-up":
			print(store.action("give_up", int(rest[0])))
			return 0
		if sub in ("status", "machines") and rest in ([], ["--json"]):
			view = store.view()
			if rest:
				print(json.dumps(view if sub == "status" else view["machines"], ensure_ascii=False, indent=1))
			else:
				print("\n".join(status_lines(view) if sub == "status" else machine_lines(view)))
			return 0
		if sub == "note" and len(rest) == 1:	# asked by queue_waiter.py
			store.end_note(int(rest[0]))
			return 0
		if sub in ("show", "log", "wait", "cancel", "retry", "first", "hold") and len(rest) == 1:
			number = int(rest[0])
			if sub in ("cancel", "retry") and agent_commands.started_agent() and "start" in (store.job(store.load(), number) or ()):
				raise ValueError("only the master cancels or retries an agent job")
			if sub in ("cancel", "retry", "first", "hold"):
				print(store.action(sub, number))
				return 0
			entry = store.job(store.load(), number)
			if not entry:
				raise ValueError("no such job: %d" % number)
			if sub == "wait":
				store.update(lambda s: waiters.add(store.job(s, number), waiters.me(), store.log_file(number)))
				return follow(number)
			if sub == "log":
				sys.stdout.write(store.log_text(number))
			else:
				row = {k: v for k, v in entry.items() if k not in ("waiter", "others", "state_dir", "blocked")}
				waited = plan.waits_text(entry, time.time())
				if waited:
					row["waits"] = waited
				print(json.dumps(row, ensure_ascii=False, indent=1))
			return 0
		if sub in ("pause", "resume") and len(rest) <= 1:
			print(store.action(sub + "_machine" if rest else sub, machine=rest[0] if rest else None))
			return 0
		if sub == "test" and len(rest) == 1:
			return test(rest[0])
		if sub == "serve" and not rest:
			return service.serve()
		if sub == "start" and not rest:
			if not store.settings()[0] and not store.agent_settings()["enabled"]:
				raise ValueError("no machine is set up")
			service.start()
			print("queue service runs")
			return 0
		if sub == "stop" and not rest:
			service.stop(on_purpose=True)
			print("queue service stopped; running jobs go on and are found again at the next start")
			return 0
	except (ValueError, OSError) as ex:
		print("queue: %s" % ex, file=sys.stderr)
		return 2
	sys.stderr.write(USAGE)
	return 2

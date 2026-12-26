#!/usr/bin/env python3
"""The job queue's records and decisions: wait reasons, processor pressure, run times, the choice of machine, the order, background
jobs, merged and reused jobs. Fixed clock, no machines.
Usage: python3 -I tests/default/test-kit-queue-plan.py [KIT_ROOT]"""
import json
import os
import sys
import time
import types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

if os.name == "nt":
	print("SKIP the job queue tests need POSIX")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
Q = fx.load(ROOT)
store, plan, service = Q.store, Q.plan, Q.service
NOW = 1000000.0
CFG = dict(store.DEFAULTS)


def job(number, **more):
	base = {"id": number, "state": "waiting", "machine": None, "priority": 0, "after": [], "only": [], "not": [], "needs": [], "kind": None,
	        "cpus": 1, "mem_gb": 0, "waiting_since": NOW, "started_ts": None, "minutes": 30, "project": "p", "argv": ["t%d" % number],
	        "title": "t%d" % number, "agent": None}
	return dict(base, **more)


def runner(name, **more):
	return dict({"name": name, "local": True, "cpus": 4, "slots": 2, "min_mem_gb": 1}, **more)


def look(**more):
	return dict({"ok": True, "os": "linux", "load1": 0.0, "mem_total_gb": 16.0, "mem_free_gb": 8.0, "disk_free_gb": 50.0, "power": True}, **more)


def planned(jobs, runners, looks=None, history=None, now=NOW, **state):
	state = dict({"jobs": jobs, "paused": False, "paused_machines": []}, **state)
	rows = plan.machines(runners, state, looks or {r["name"]: look() for r in runners}, CFG, now)
	return rows, plan.plan(state, rows, CFG, now, **({"history": history} if history is not None else {}))


def check(name, test):
	try:
		ok(test(), name)
	except Exception as ex:	# a kit without the feature: red, not a stop
		ok(False, "%s (%s: %s)" % (name, type(ex).__name__, ex))


def runs(seconds, *pairs):
	"""A history: {(job number, machine): seconds}."""
	if not estimate:
		return {}
	return {"p|%s|%s" % (estimate.signature(job(number)), machine): [[s, 0, 0]] for (number, machine), s in pairs}


try:
	from smk.jobqueue import estimate
except ImportError:
	estimate = None

ONE = [runner("a", slots=1)]
TWO = [runner("a", slots=1), runner("b", slots=1)]
BUSY = job(9, state="running", machine="a", started_ts=NOW - 100)

# ---- 1. why a job waits, and for how long ----
check("wait kinds: place", lambda: planned([BUSY, job(1)], ONE)[1]["kind"][1] == "place")
check("wait kinds: memory", lambda: planned([job(1, mem_gb=9)], ONE)[1]["kind"][1] == "memory")
check("wait kinds: pinned when --only keeps it from a free machine", lambda: planned([BUSY, job(1, only=["a"])], TWO)[1]["kind"][1] == "pinned")


def summed():
	row = job(1)
	plan.note_wait(row, "place", NOW)
	plan.note_wait(row, "place", NOW + 30)
	plan.note_wait(row, "memory", NOW + 60)
	plan.note_wait(row, None, NOW + 160)
	return plan.waits(row, NOW + 999) == {"place": 60, "memory": 100} and plan.waits_text(row, NOW + 999) == "2 min not enough memory, 60 s no free place"


check("waits are summed per reason and told in plain words", summed)

# ---- 2. processor pressure instead of the load average ----
WAITING = look(load1=20.0, psi_cpu=3.0)
check("programs that wait for a disk (high load, low pressure) do not close a machine",
      lambda: planned([job(1)], ONE, {"a": WAITING})[1]["start"] == [(1, "a")])
check("high processor pressure closes it", lambda: planned([job(1)], ONE, {"a": look(psi_cpu=80.0)})[1]["start"] == [])
check("no pressure told (macOS): the load average stays", lambda: planned([job(1)], ONE, {"a": look(load1=20.0)})[1]["start"] == [])
check("a disk job waits under disk pressure", lambda: planned([job(1, disk="heavy")], ONE, {"a": look(psi_io=70.0)})[1]["kind"][1] == "disk")
check("another job does not", lambda: planned([job(1)], ONE, {"a": look(psi_io=70.0)})[1]["start"] == [(1, "a")])

# ---- 4. either machine, the earliest end ----
check("the faster machine is taken when the times are known",
      lambda: planned([job(1)], TWO, history=runs(0, ((1, "a"), 600), ((1, "b"), 100)))[1]["start"] == [(1, "b")])
check("without runs the machine list's order stays", lambda: planned([job(1)], TWO)[1]["start"] == [(1, "a")])
# job 9 on "a" ends in 60 s; job 1 takes 100 s there and 1000 s on b
SOON = [job(9, state="running", machine="a", started_ts=NOW - 540), job(1)]
KNOWN = runs(0, ((9, "a"), 600), ((1, "a"), 100), ((1, "b"), 1000))
check("waits for the busy machine where it ends much sooner", lambda: (lambda o: o["start"] == [] and o["kind"][1] == "faster")(planned(SOON, TWO, history=KNOWN)[1]))
check("not for ever: after the starve time it takes what is free",
      lambda: planned([SOON[0], job(1, waiting_since=NOW - 3600)], TWO, history=KNOWN)[1]["start"] == [(1, "b")])
check("the speed factor comes from commands run on both", lambda: estimate.estimate(
	runs(0, ((2, "a"), 100), ((2, "b"), 200), ((1, "a"), 50)), job(1), "b", {"a": 1, "b": 1}) == (100, True))

# ---- 7. the order ----
# one place: the short job first costs less than the long one first
check("the short job goes first when both times are known",
      lambda: planned([job(1), job(2)], ONE, history=runs(0, ((1, "a"), 3000), ((2, "a"), 60)))[1]["start"] == [(2, "a")])
check("priority stays hard", lambda: planned([job(1, priority=1), job(2)], ONE,
                                             history=runs(0, ((1, "a"), 3000), ((2, "a"), 60)))[1]["start"] == [(1, "a")])
check("a job past the wait bound goes before a short one", lambda: planned(
	[job(1, waiting_since=NOW - 3590), job(2)], ONE, history=runs(0, ((1, "a"), 3000), ((2, "a"), 60)))[1]["start"] == [(1, "a")])


def many():
	jobs = [job(n) for n in range(1, 26)]
	history = runs(0, *[((n, "a"), 60 + 97 * n % 900) for n in range(1, 26)])
	out = planned(jobs, ONE, history=history)[1]
	return len(out["start"]) == 1 and len(out["why"]) == 24


check("of 25 waiting jobs one starts on the one place and each other has a reason", many)


def kept():
	jobs = [job(1, agent="other", minutes=30)]
	state = {"kept": {"a": {"agent": "me", "until": NOW + 120, "cpus": 1, "since": NOW, "used": 0}}}
	return planned(jobs, ONE, **state)[1]["kind"][1] == "held" and planned([job(2, agent="me")], ONE, **state)[1]["start"] == [(2, "a")]


check("a kept place waits for its agent's next test", kept)

# ---- 5. background jobs ----
CG = {"a": look(cgroup2=True)}
FULL = [job(9, state="running", machine="a", cpus=4, started_ts=NOW - 500)]
check("a background job starts beside a full machine", lambda: planned(FULL + [job(1, **{"class": "background"})], ONE, CG)[1]["start"] == [(1, "a")])
check("without cgroup v2 it is a main job", lambda: planned(FULL + [job(1, **{"class": "background"})], ONE)[1]["start"] == [])
BG = [job(9, state="running", machine="a", run="r9", cpus=4, mem_gb=6, started_ts=NOW - 500, **{"class": "background"})]
check("a main job starts as if no background job were there",
      lambda: planned(BG + [job(1, cpus=4, mem_gb=6)], ONE, {"a": look(cgroup2=True, mem_free_gb=2.0, psi_cpu=90.0, run_mem_gb={"r9": 6.0})})[1]["start"] == [(1, "a")])
check("a main job reclaims only what a background job really holds", lambda: planned(BG + [job(1, cpus=4, mem_gb=6)], ONE,
      {"a": look(cgroup2=True, mem_free_gb=2.0, run_mem_gb={"r9": 0.1})})[1]["start"] == [])
check("background goes after main", lambda: planned([job(1, **{"class": "background"}), job(2)], ONE, CG)[1]["start"][0] == (2, "a"))
check("ended three times: only beside nothing", lambda: planned(FULL + [job(1, quiet_only=True, evictions=3, **{"class": "background"})],
                                                              ONE, CG)[1]["start"] == [])

# ---- 6. merged, superseded, reused; records ----
if estimate:
	with fx.Env(Q) as env:
		env.machines([env.local("a")])
		tree = env.folder("tree")
		with open(os.path.join(tree, "f"), "w") as f:
			f.write("x")
		add = ["add", "--agent", "j", "--tree", tree, "--", "true"]
		env.cli(*add)
		code, text = env.cli(*add)
		ok("merged" in text and len(store.load()["jobs"]) == 1, "the same job of the same sender is merged")
		env.cli("cancel", "1")
		ok(store.load()["jobs"][0]["state"] == "waiting", "one cancel of a merged job leaves it for the other caller")
		env.cli(*add)
		env.cli("add", "--agent", "j", "--tree", tree, "--priority", "2", "--", "true")
		rows = store.load()["jobs"]
		ok([r["state"] for r in rows] == ["waiting", "waiting"], "a merged job is not superseded: %s" % [r["state"] for r in rows])
		env.cli("add", "--agent", "k", "--tree", tree, "--", "true")
		env.cli("add", "--agent", "k", "--tree", tree, "--minutes", "5", "--", "true")
		rows = store.load()["jobs"]
		ok(rows[2]["state"] == "cancelled" and "superseded by job 4" in rows[2]["why"] and rows[3]["rank"] == 3, "a newer one supersedes it")
		env.cli("add", "--tree", tree, "--repeatable", "--", "echo")
		store.update(lambda s: s["jobs"][-1].update(state="done", machine="a", tree_digest=Q.cli._tree_digest(tree)))
		code, text = env.cli("add", "--tree", tree, "--repeatable", "--", "echo")
		ok("reused" in text and len(store.load()["jobs"]) == 5, "a green repeatable job is not run again")
		with open(os.path.join(tree, "f"), "w") as f:
			f.write("y")
		env.cli("add", "--tree", tree, "--repeatable", "--", "echo")
		ok(len(store.load()["jobs"]) == 6, "a changed tree runs again")

	with fx.Env(Q) as env:
		env.machines([env.local("a")])
		entry = {"project": "p", "argv": ["x"], "started_ts": time.time() - 50, "copy_s": 2.0, "kind": "kit"}
		store.remember_run(entry, "a")
		ok(45 < estimate.estimate(store.history(), entry, "a", {"a": 1})[0] < 60, "a successful run is remembered")
		env.cli("add", "--background", "--", "true")
		store.update(lambda s: s["jobs"][0].update(state="running", machine="a", offset=0))
		for _ in range(2):
			store.update(lambda s: service._evicted(s["jobs"][0], "evicted: short of memory"))
		ok(not store.load()["jobs"][0]["quiet_only"], "ended twice: it may still share a machine")
		store.update(lambda s: service._evicted(s["jobs"][0], "evicted: short of memory"))
		row = store.load()["jobs"][0]
		ok(row["state"] == "waiting" and row["quiet_only"] and row["why"].startswith("evicted") and row["lost"] == 0,
		   "an ended background job waits again with the reason; after three times for a quiet machine")
else:
	ok(False, "no run history, merging or eviction in this kit")

# ---- weights and best fit ----
USED = {"p|%s|a" % estimate.signature(job(1)): [[100, 0, 1, 350, 5.0, 0, 900]]} if estimate else {}
check("measured weights replace the declared ones", lambda: (lambda w: (w["cpus"], w["mem_gb"]))(plan.weighted(job(1), USED)) == (4, 5.5))
check("a job that writes much counts as a disk job", lambda: estimate.heavy(USED, job(1)) and not estimate.heavy(USED, job(2)))
check("a disk job is predicted slower on a slow disk", lambda: estimate.estimate(USED, job(1), "b", {}, {"a": 1.0, "b": 10.0})[0] > 500)
# both end about as soon: a memory job goes where memory is free
ROOM = {"a": look(mem_free_gb=6.0), "b": look(mem_free_gb=15.0)}
CFG["best_fit"] = 1.0
check("best fit among machines that end about as soon", lambda: planned([job(1, mem_gb=4)], TWO, ROOM,
      history=runs(0, ((1, "a"), 100), ((1, "b"), 105)))[1]["start"] == [(1, "b")])
CFG["best_fit"] = 0.0
LAP = TWO[:1] + [runner("lap", slots=1, last_resort=True)]
check("a last-resort machine takes a short job when it is clearly the best", lambda: planned(
	[job(1)], LAP, history=runs(0, ((1, "a"), 200), ((1, "lap"), 40)))[1]["start"] == [(1, "lap")])
check("not while it is busy with other programs", lambda: planned(
	[job(1)], LAP, {"a": look(), "lap": look(load1=3.0)}, history=runs(0, ((1, "a"), 200), ((1, "lap"), 40)))[1]["start"] == [(1, "a")])

# ---- reuse and supersede: only what is the same job ----
if estimate:
	def states():
		return [r["state"] for r in store.load()["jobs"]]

	with fx.Env(Q) as env:
		env.machines([env.local("a"), env.local("b")])
		tree = env.folder("tree")
		with open(os.path.join(tree, "f"), "w") as f:
			f.write("x")

		def passed(**more):
			store.update(lambda s: s["jobs"][-1].update(dict({"state": "done", "machine": "a", "started_ts": time.time(), "ended_ts": time.time(),
			                                                   "tree_digest": Q.cli._tree_digest(tree)}, **more)))

		def add(*more):
			return env.cli("add", "--tree", tree, "--repeatable", *more, "--", "echo")[1]

		env.cli("add", "--tree", tree, "--", "echo")
		passed()
		ok("reused" not in add(), "a result of a job that was not repeatable is not reused")
		passed()
		ok("reused" not in add("--only", "b"), "a result of a machine that --only leaves out is not reused")
		env.cli("cancel", str(len(states())))
		env.cli("add", "--", "sleep")
		ok("reused" not in add("--after", str(len(states()))), "a job that follows an unfinished job is not answered from before")
		env.cli("cancel", str(len(states())))
		ok("reused" in add("--only", "a"), "the machine that --only names: reused")

	with fx.Env(Q) as env:
		env.machines([env.local("a"), env.local("b")])
		tree = env.folder("tree")
		env.cli("add", "--agent", "j", "--tree", tree, "--only", "a", "--", "true")
		env.cli("add", "--agent", "j", "--tree", tree, "--only", "b", "--", "true")
		ok(states() == ["waiting", "waiting"], "a job for another machine does not replace one: %s" % states())
		old = os.getcwd()
		try:
			for name in ("one", "two"):
				os.chdir(env.folder(name))
				env.cli("add", "--agent", "k", "--", "true")
		finally:
			os.chdir(old)
		ok(states() == ["waiting"] * 4, "without a tree the folder is part of the job: %s" % states())

# ---- the planner: what may wait, and what may not wait for ever ----
BIG = {"p|%s|a" % estimate.signature(job(1)): [[100, 0, 1, 100, 5.0, 0, 0]]} if estimate else {}
SMALL = {"a": look(mem_total_gb=4.0, mem_free_gb=3.5)}
check("a measured peak above the machine does not stop a job from running alone", lambda: planned(
	[job(1, mem_gb=1)], ONE, SMALL, history=BIG)[1]["start"] == [(1, "a")])
check("beside another job the measured peak counts", lambda: (lambda o: (o["start"], o["kind"][1]))(planned(
	[job(9, state="running", machine="a", started_ts=NOW - 500), job(1, mem_gb=1)], [runner("a")], SMALL, history=BIG)[1]) == ([], "memory"))
LONG = NOW - 7200
check("no machine is kept for a job that no running job stands before", lambda: planned(
	[job(1, disk="heavy", waiting_since=LONG), job(2)], ONE, {"a": look(psi_io=80.0)})[1]["start"] == [(2, "a")])
check("a machine drains while a running job stands before it", lambda: planned(
	[job(9, state="running", machine="a", started_ts=NOW - 500), job(1, cpus=4, waiting_since=LONG), job(2)], [runner("a")])[1]["start"] == [])


check("a job that the disk refuses keeps no machine for itself", lambda: planned(
	[job(9, state="running", machine="a", started_ts=NOW - 500), job(1, disk="heavy", waiting_since=LONG), job(2)], [runner("a")],
	{"a": look(psi_io=80.0)})[1]["start"] == [(2, "a")])


def requeued():
	with fx.Env(Q) as env:
		env.machines([env.local("here", cpus=4)])
		env.cli("add", "--mem", "1", "--", "true")
		cfg = store.settings()[1]
		worker = service.Worker(store.settings()[0][0], cfg)
		worker.look = look()
		real = plan.weighted
		plan.weighted = lambda j, history: dict(j, mem_gb=5.5, cpus=3, asked_mem_gb=j["mem_gb"])	# its last runs used more
		try:
			service.dispatch({"here": worker}, cfg)
		finally:
			plan.weighted = real
		held = store.job(store.load(), 1)
		store.update(lambda s: store.requeue(store.job(s, 1), "again"))
		now = store.job(store.load(), 1)
		return (held["mem_gb"], now["mem_gb"], now["cpus"]) == (5.5, 1, 1)


check("a job that waits again asks for what it declared, not for what was measured", requeued)


def expired():
	calls, clock, timer = [], [0.0], plan.time

	def tick():
		calls.append(1)
		return clock[0]

	real = plan._cost

	def price(sequence, *args):
		if price.count > 1:	# the two first prices are in time, the first move is not
			clock[0] = 9.0
		price.count += 1
		return real(sequence, *args)

	price.count = 0
	plan._cost, plan.time = price, types.SimpleNamespace(perf_counter=tick, time=time.time)
	try:
		jobs = [job(n) for n in range(1, 41)]
		plan.search(jobs, {j["id"]: [] for j in jobs}, {}, NOW, CFG, 1.0)
	finally:
		plan._cost, plan.time = real, timer
	return len(calls) < 20


check("a passed deadline ends both loops of the search", expired)


def one_deadline():
	history = runs(0, *[((n, "a"), 100) for n in (1, 2, 3, 4)])
	calls, real, clock, timer = [], plan._cost, [0.0], plan.time

	def slow(*args):	# a price that takes longer than the whole search may, on a clock of the test
		calls.append(1)
		clock[0] += 0.15
		return real(*args)

	plan._cost, plan.time = slow, types.SimpleNamespace(perf_counter=lambda: clock[0], time=time.time)
	try:
		planned([job(1, priority=1), job(2, priority=1), job(3), job(4)], ONE, history=history)
	finally:
		plan._cost, plan.time = real, timer
	return len(calls) == 1


check("one look has one search deadline, also for the first price", one_deadline)
ok(store.DEFAULTS["best_fit"] == 0, "best fit is off by default")


def unpinned_first():
	history = runs(0, ((1, "a"), 100), ((1, "b"), 109))
	rows = [runner("a", slots=1, cpus=8), runner("b", slots=1, cpus=2)]
	return planned([job(1, priority=1), job(2, only=["b"])], rows, history=history)[1]["start"] == [(1, "a"), (2, "b")]


check("by default a job does not take the place of a pinned one", unpinned_first)


# ---- a job ended for memory, with --out files ----
def evicted_with_outs():
	with fx.Env(Q) as env:
		env.machines([env.local("a")])
		env.cli("add", "--background", "--out", "dir/file", "--", "true")
		back = env.folder("back")
		with open(os.path.join(back, "dir"), "w") as f:
			f.write("a file where the folder should be")
		store.update(lambda s: s["jobs"][0].update(state="running", machine="a", run="r", offset=0, out_to=back))
		worker = service.Worker(env.local("a"), store.settings()[1])

		def call(op, seconds=None, **fields):
			row = {"state": "done", "result": {"code": 143, "reason": "evicted: short of memory"}, "data": "", "offset": 0}
			return {"runs": {"r": row}} if op == "poll" else {}

		worker.link = types.SimpleNamespace(call=call, proc=types.SimpleNamespace(poll=lambda: None),
		                                    download=lambda *a: os.makedirs(os.path.join(back, "dir")))
		worker.follow(store.load()["jobs"][0])
		now = store.load()["jobs"][0]
		return now["state"] == "waiting" and now.get("evictions") == 1


check("a job ended for memory waits again, also when its --out files cannot come back", evicted_with_outs)

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

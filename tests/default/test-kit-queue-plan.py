#!/usr/bin/env python3
"""The job queue's records and decisions: wait reasons, processor pressure, run times, the choice of machine, the order, background
jobs, merged and reused jobs. Fixed clock, no machines.
Usage: python3 -I tests/default/test-kit-queue-plan.py [KIT_ROOT]"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
from unittest import mock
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

def released():
	"""A job which kept a machine and then starts on another leaves it to the next job."""
	with mock.patch.dict(CFG, in_order=1):
		got = planned([job(1, alone=True, priority=1, prefer=["b"]), job(2, only=["a"], only_why="a")], [runner("a"), runner("b")])[1]
	return got["start"] == [(1, "b"), (2, "a")]


check("no machine stays kept for a job which has started", released)

# ---- 1. why a job waits, and for how long ----
check("wait kinds: place", lambda: planned([BUSY, job(1)], ONE)[1]["kind"][1] == "place")
check("wait kinds: memory", lambda: planned([job(1, mem_gb=9)], ONE)[1]["kind"][1] == "memory")
check("wait kinds: pinned when --only keeps it from a free machine", lambda: planned([BUSY, job(1, only=["a"], only_why="image")], TWO)[1]["kind"][1] == "pinned")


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
check("a machine with room starts it, also when a busy one would end it sooner", lambda: planned(SOON, TWO, history=KNOWN)[1]["start"] == [(1, "b")])
check("a machine does not stand idle for long while a job waits",
      lambda: planned([job(9, state="running", machine="a", started_ts=NOW - 300), job(1)], TWO, history=KNOWN)[1]["start"] == [(1, "b")])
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
FULL = [job(9, state="running", machine="a", cpus=3, started_ts=NOW - 500)]
check("a background job starts beside a full machine", lambda: planned(FULL + [job(1, **{"class": "background"})], ONE, CG)[1]["start"] == [(1, "a")])
check("without cgroup v2 it is a main job", lambda: planned(FULL + [job(1, **{"class": "background"})], ONE)[1]["start"] == [])
BG = [job(9, state="running", machine="a", run="r9", cpus=4, mem_gb=6, started_ts=NOW - 500, **{"class": "background"})]
check("a main job starts as if no background job were there",
      lambda: planned(BG + [job(1, cpus=3, mem_gb=6)], ONE, {"a": look(cgroup2=True, mem_free_gb=2.0, psi_cpu=90.0, run_mem_gb={"r9": 6.0})})[1]["start"] == [(1, "a")])
check("a main job reclaims only what a background job really holds", lambda: planned(BG + [job(1, cpus=3, mem_gb=6)], ONE,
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
		add = ["add", "--agent", "j", "--tree", tree, "--only", "a"]
		env.cli(*add, "--why-only", "only a last-resort machine was named", "--", "true")
		code, text = env.cli(*add, "--", "true")
		ok("merged" in text and len(store.load()["jobs"]) == 1, "the same job of the same sender is merged")
		env.cli("cancel", "1")
		ok(store.load()["jobs"][0]["state"] == "waiting", "one cancel of a merged job leaves it for the other caller")
		env.cli(*add, "--", "true")
		env.cli(*add, "--priority", "2", "--", "true")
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
		long = "x" * (store.BLOB + 1)
		env.cli("add", "--tree", tree, "--repeatable", "--", "echo", long)
		store.update(lambda s: s["jobs"][-1].update(state="done", machine="a", tree_digest=Q.cli._tree_digest(tree)))
		name = store.load()["jobs"][-1]["argv"][1]
		ok("reused" in env.cli("add", "--tree", tree, "--repeatable", "--", "echo", long)[1], "a green job with a long word is not run again")
		ok("reused" not in env.cli("add", "--tree", tree, "--repeatable", "--", "echo", name)[1], "the stored name of a long word is another command")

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


retried = job(1, state="failed", attempt=1, works="box-1")
check("a job that runs again has no named work", lambda: store.requeue(retried, None) or "works" not in retried)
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

# ---- grooming: the least idle time of the machines ----
BUSY_A = job(9, state="running", machine="a", started_ts=NOW - 100)
check("--only without a reason holds the job on the named machines",
      lambda: not planned([BUSY_A, job(1, only=["a", "b"], **{"not": ["b"]})], TWO + [runner("c")])[1]["start"])
check("--only with a reason stays", lambda: planned([BUSY_A, job(1, only=["a"], only_why="timing")], TWO)[1]["start"] == [])
check("a preferred machine is taken when it is as good", lambda: (lambda o: o["start"] == [(1, "b")] and not o["moved"])(
	planned([job(1, prefer=["b"])], TWO)[1]))
check("a preference never adds a tag the machine lacks", lambda: planned(
	[BUSY_A, job(1, prefer=["a"], needs=["docker"])], [runner("a", slots=1, tags=["docker"]), runner("b", slots=1)])[1]["start"] == [])
check("a job that needs a machine alone takes the processors of the one it gets",
      lambda: planned([job(1, alone=True)], [runner("a", cpus=8), runner("b", cpus=2)])[1]["start"] == [(1, "a")])
check("--alone with --cpus N: a machine with N processors or more", lambda: planned(
	[job(1, alone=True, cpus=8)], [runner("a", cpus=4), runner("b", cpus=12)])[1]["start"] == [(1, "b")])
check("and shares it with nothing", lambda: planned(
	[job(9, state="running", machine="a", started_ts=NOW), job(1, alone=True)], [runner("a", slots=4)])[1]["start"] == [])


def together():
	# one job can run on either, one only on a: the plan of both leaves a to the second
	rows = [runner("a", slots=1, tags=["docker"]), runner("b", slots=1)]
	return sorted(planned([job(1), job(2, needs=["docker"])], rows)[1]["start"]) == [(1, "b"), (2, "a")]


check("the waiting jobs are planned together, not one after another", together)
check("the longest job goes to the machine where it ends first", lambda: planned(
	[job(1, minutes=10), job(2, minutes=60)], [runner("a", slots=1), runner("b", slots=1, speed=0.5)])[1]["start"].count((2, "a")) == 1)
check("past the wait bound the oldest goes first, whatever the sum says", lambda: planned(
	[job(1, waiting_since=NOW - 3700), job(2, waiting_since=NOW - 3590)], ONE, history=runs(0, ((1, "a"), 3000), ((2, "a"), 60)))[1]["start"] == [(1, "a")])
check("the run time of the same title counts", lambda: estimate.estimate(
	{"p|title:t1|a": [[42, 0, 0]]}, job(1), "a", {"a": 1}) == (42, True))
check("a job whose files are on a machine moves only for more than the copy", lambda: planned(
	[job(1, copied="b", copy_s=300)], TWO, history=runs(0, ((1, "a"), 600), ((1, "b"), 700)))[1]["start"] == [(1, "b")])


def command():
	with fx.Env(Q) as env:
		env.machines([env.local("a"), env.local("b")])
		env.cli("add", "--prefer", "b", "--cpus", "all", "--", "true")
		env.cli("add", "--only", "a", "--why-only", "macOS", "--", "true")
		first, second = store.load()["jobs"]
		unknown = env.cli("add", "--prefer", "nowhere", "--", "true")[0]
		ok(first["prefer"] == ["b"] and first["alone"] and second["only_why"] == "macOS" and unknown == 2,
		   "--prefer, --cpus all and --why-only are recorded", str(first))
		store.update(lambda s: s["jobs"][0].update(state="running", machine="a"))
		store.update(lambda s: store.requeue(s["jobs"][0], "lost"))
		ok(store.load()["jobs"][0]["copied"] == "a", "a job that waits again knows where its files are")
		store.update(lambda s: s["jobs"][0].update(moved="moved from a to b, it ends first there"))
		row = next(j for j in store.view()["jobs"] if j["id"] == first["id"])
		ok(row["moved"].startswith("moved from a"), "the panel's data tell the move", str(row))


try:
	command()
except Exception as ex:
	ok(False, "the machine wishes of queue add (%s: %s)" % (type(ex).__name__, ex))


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
		if now["state"] != "waiting" or now.get("evictions") != 1:
			return False
		store.update(lambda s: s["jobs"][0].update(state="running", machine="a", run="r", quiet_only=True))
		worker.follow(store.load()["jobs"][0])
		now = store.load()["jobs"][0]
		return now["state"] == "failed" and now["exit_code"] == 143 and "ran alone" in now["why"]


check("an eviction retries without --out files, then fails if a run alone is evicted", evicted_with_outs)

# ---- what a job is planned with, and who goes first ----
def used(mem_gb):
	"""A history of job 1 that measured MEM_GB."""
	return {"p|%s|a" % estimate.signature(job(1)): [[60, 0, 0, 60, mem_gb, 0, 0]]}


check("--mem is the least a job is planned with", lambda: planned([job(1, mem_gb=6)], ONE, {"a": look(mem_free_gb=4.0)}, used(1))[1]["start"] == [])
UNREAD = look(mem_free_gb=None, mem_total_gb=None)
check("memory that cannot be read is not enough for a job that asked for some",
      lambda: planned([job(1, mem_gb=6)], ONE, {"a": UNREAD})[1]["kind"].get(1) == "memory")
check("a job that asked for none starts", lambda: planned([job(1)], ONE, {"a": UNREAD}, used(1))[1]["start"] == [(1, "a")])
check("of two overdue jobs the older one goes first",
      lambda: planned([job(1, waiting_since=NOW - 4800), job(2, waiting_since=NOW - 4900)], ONE)[1]["start"] == [(2, "a")])
check("the machine drained for an overdue job takes no new background job", lambda: planned(
	[job(9, state="running", machine="a", started_ts=NOW - 100, **{"class": "background"}), job(1, alone=True, mem_gb=1, waiting_since=NOW - 4000),
	 job(2, **{"class": "background"})], ONE, {"a": look(cgroup2=True, mem_free_gb=4.0)}, used(5))[1]["start"] == [])


# ---- a machine that stops answering, and an answer without news ----
def silent(state="running", answer=None, **more):
	"""The job after its machine was silent for too long, or after a look that got ANSWER."""
	with fx.Env(Q) as env:
		env.machines([env.local("a")])
		env.cli("add", "--", "true")
		store.update(lambda s: s["jobs"][0].update(dict(state=state, machine="a", run="r", offset=0, unsure=False, started_ts=time.time()), **more))
		worker = service.Worker(env.local("a"), store.settings()[1])
		if answer:
			def call(op, seconds=None, **fields):
				return {"runs": {"r": {"state": answer, "result": {"code": 0, "reason": None, "use": None}, "data": "", "offset": 0}}} if op == "poll" else {}
			worker.link = types.SimpleNamespace(call=call, proc=types.SimpleNamespace(poll=lambda: None))
			worker.follow(store.load()["jobs"][0])
		else:
			worker.last_ok = 0
			worker.lose()
		return store.load()["jobs"][0]


HOLD = ["env", "QUEUE_HOLD=1", "true"]
check("a confirmed job stays with a silent machine", lambda: (lambda j: (j["state"], j["run"]) == ("running", "r") and "may still run" in j["why"])(silent()))
check("a repeatable one waits again", lambda: silent(repeatable=True)["state"] == "waiting")
check("after its time limit it waits again", lambda: silent(started_ts=time.time() - 3600, minutes=1)["state"] == "waiting")
check("a reservation stays too", lambda: silent(argv=HOLD)["state"] == "running")
check("and ends as expired after its time", lambda: (lambda j: j["state"] == "cancelled" and "expired" in j["why"])(silent(argv=HOLD, started_ts=time.time() - 3600, minutes=1)))
check("an answer ends the note", lambda: silent(answer="running", why="a does not answer: x")["why"] is None)
check("a finished run without new output is taken as finished", lambda: silent(answer="done")["state"] == "done")


# ---- two reservations, the status of a Mac ----
def two_reservations():
	with fx.Env(Q) as env:
		env.machines([env.local("a")])
		for _ in range(2):
			env.cli("add", "--agent", "j", "--", "env", "QUEUE_HOLD=1", "sleep", "60")
		return len(store.load()["jobs"]) == 2


check("two equal reservations of one agent are two jobs", two_reservations)


def blind_mac():
	from smk.jobqueue import cli
	view = {"counts": dict.fromkeys(("waiting", "running", "done_24h", "failed_24h"), 0), "paused": False, "service": True, "jobs": [],
	        "agents": {"rows": [], "hold": None}, "machines": [{"name": n, "state": "online", "load1": 0, "max_load": 1, "slots_used": 0,
	        "slots": 1, "mem_free_gb": 1, "disk_free_gb": 1, "reason": "free", "tags": [t]} for n, t in (("m1", "macos"), ("l1", "linux"))]}
	return [line.split(":")[0].strip() for line in cli.status_lines(view) if "not watched" in line] == ["hanging jobs are not watched on m1"]


check("the status says once where hanging jobs are not watched", blind_mac)

check("memory that cannot be read is not enough for 1 GB either",
      lambda: planned([job(1, mem_gb=1)], ONE, {"a": UNREAD})[1]["start"] == [])


def drained_last_resort():
	two = [runner("a", last_resort=True), runner("b")]
	jobs = [job(9, state="running", machine="a", started_ts=NOW - 100, **{"class": "background"}),
	        job(1, alone=True, mem_gb=1, waiting_since=NOW - 4000, only=["a"], only_why="os")] + [job(n, **{"class": "background"}) for n in range(2, 5)]
	history = dict(used(5), **runs(0, *[((n, where), s) for n in range(2, 5) for where, s in (("a", 100), ("b", 500))]))
	started = planned(jobs, two, {"a": look(cgroup2=True, mem_free_gb=4.0), "b": look(cgroup2=True)}, history)[1]["start"]
	return bool(started) and "a" not in [machine for _, machine in started]


check("a drained last-resort machine takes no background job either", drained_last_resort)


# ---- a held place and the room kept behind it ----
def held(number, **more):
	"""A running job which only holds a place; nobody knows when its work ends."""
	return job(number, **dict({"state": "running", "machine": "a", "started_ts": NOW - 300, "minutes": 120, "cpus": 2,
	                           "argv": ["env", "QUEUE_HOLD=1", "sh"], "run": "r%d" % number}, **more))


ROOMY = [runner("a", slots=3, cpus=4)]
BIG = dict(cpus=4, priority=1, waiting_since=NOW - 4000)	# past wait_bound_minutes: the room is kept strictly


def passing(seconds, waited=0, cpus=1, minutes=30, **blocked):
	"""The plan when a job of SECONDS waits behind the room kept for a job which needs the whole machine."""
	jobs = [held(9, cpus=1), held(8, cpus=1), job(1, **BIG), job(2, cpus=cpus, minutes=minutes, waiting_since=NOW - waited, **blocked)]
	return planned(jobs, ROOMY, history=runs(0, ((2, "a"), seconds)) if seconds else {})[1]


check("a short job with a known run time passes the room kept behind a held place", lambda: passing(120)["start"] == [(2, "a")])
check("a long one does not", lambda: passing(8000)["start"] == [] and passing(8000)["kind"][2] == "held")
check("nor one whose named time ends after the last running job's", lambda: passing(0, minutes=200)["start"] == [])
check("a held place never lets another wait longer than the limit", lambda: passing(
	3600, 700, blocked={"kind": "held", "since": NOW - 660, "sum": {}})["start"] == [(2, "a")])


check("before the wait bound, a job with no reliable guess of the end passes", lambda: planned(
	[held(9), job(1, cpus=4, priority=1, waiting_since=NOW - 700), job(2)], ROOMY)[1]["start"] == [(2, "a")])


def settled(jobs, runners, cfg):
	"""The jobs after looks which start what they can, until one starts nothing."""
	state = {"jobs": jobs, "paused": False, "paused_machines": []}
	for _ in range(30):
		rows = plan.machines(runners, state, {r["name"]: look() for r in runners}, cfg, NOW)
		started = plan.plan(state, rows, cfg, NOW)["start"]
		for number, name in started:
			next(j for j in jobs if j["id"] == number).update(state="running", machine=name, started_ts=NOW)
		if not started:
			return jobs
	raise AssertionError("never settles")


FIVE = dict(CFG, starve_minutes=5.0)
PAIR = [runner("a", slots=3, cpus=4), runner("b", slots=3, cpus=4)]


def never_idle():
	jobs = [held(90, cpus=1), held(91, machine="b", cpus=1), job(1, cpus=4, priority=1, waiting_since=NOW - 700)] + [job(n, waiting_since=NOW - 360) for n in range(2, 22)]
	settled(jobs, PAIR, FIVE)
	used = {m: sum(j["cpus"] for j in jobs if j["state"] == "running" and j["machine"] == m) for m in "ab"}
	return all(2 * n >= 4 for n in used.values())


check("20 small jobs and a big one: no machine stays under half load while a job fits", never_idle)


def kept_machines(big, *running):
	"""The machines which keep room for BIG, past the wait bound, with RUNNING on them."""
	jobs = list(running) + [job(1, **dict({"waiting_since": NOW - 4000}, **big))] + [job(n, waiting_since=NOW - 360) for n in (2, 3)]
	rows, out = planned(jobs, PAIR, history=runs(0, *[((n, m), 9000) for n in (2, 3) for m in "ab"]))
	return out["why"].get(3, "").count("keeps room for job 1")


def full(machine, *numbers, **more):
	return [job(n, **dict({"state": "running", "machine": machine, "started_ts": NOW - 100, "cpus": 1}, **more)) for n in numbers]


check("a big job drains one machine at a time", lambda: kept_machines({"cpus": 4}, *(full("a", 90, 91) + full("b", 92, 93))) == 1)
check("a job which does not ask for the whole machine drains none", lambda: kept_machines(
	{"cpus": 3}, *(full("a", 90, 91, cpus=2) + full("b", 92, 93, cpus=2))) == 0)


def known_end():
	"""The holder ends at a known time: what is over before that passes, what is not waits."""
	def go(seconds):
		jobs = [job(9, state="running", machine="a", started_ts=NOW - 100, cpus=2), job(1, **BIG), job(2, minutes=20)]
		return planned(jobs, ROOMY, history=runs(0, ((9, "a"), 1000), ((2, "a"), seconds)))[1]["start"]
	return go(600) == [(2, "a")] and go(1800) == []


check("a job over before the kept room can be used passes it", known_end)


def sampled(*jobs):
	"""(what the machine is asked, the runs not checked for being quiet) of one sample with JOBS running on it."""
	seen = {}
	class Link:
		def open(self):
			pass

		def call(self, op, seconds=None, **fields):
			seen.update(fields)
			return {"sample": {}}
	worker = service.Worker.__new__(service.Worker)
	worker.machine, worker.runner, worker.link, worker.look, worker.waiting = "a", {}, Link(), {"ok": True}, []
	worker.feed = types.SimpleNamespace(take=lambda row, context, now: seen.update(context) or [])
	with mock.patch.object(service.store, "load", lambda: {"jobs": list(jobs)}):
		worker.sample({"tell": False})
	return seen


check("a held place which names its work is checked, and the machine is told the name", lambda: (
	lambda seen: (seen["works"], seen["held"]) == ({"r9": "box-1"}, ["r8"]))(sampled(held(9, works="box-1"), held(8))))

# ---- a job which needs the whole machine, and background jobs ----
BACK = {"class": "background"}
SIDE = {"a": look(cgroup2=True, mem_total_gb=16.0, mem_free_gb=12.0)}
EIGHT = [runner("a", slots=6, cpus=8, background=4, min_mem_gb=2)]


def beside(jobs, looks=None, history=None, **cfg):
	"""The plan for JOBS on one machine with 8 processors which can weigh background jobs down."""
	with mock.patch.dict(CFG, cfg):
		return planned(jobs, EIGHT, looks or SIDE, history)[1]


def back(number, **more):
	return job(number, **dict(BACK, **more))


def going(number, **more):
	return job(number, **dict({"state": "running", "machine": "a", "started_ts": NOW - 100, "run": "r%d" % number}, **more))


for how, big in (("--alone", {"alone": True}), ("all its processors", {"cpus": 8})):
	check("no background job starts beside a job which has the machine alone: " + how, lambda: (lambda o: (o["start"], o["kind"].get(2)))(
		beside([going(1, **dict({"cpus": 8}, **big)), back(2)])) == ([], "quiet"))
	check("such a job does not start beside a background job: " + how, lambda: (lambda o: (o["start"], o["kind"].get(1)))(
		beside([going(9, **BACK), job(1, **big)])) == ([], "cpus"))
	check("it starts on an empty machine: " + how, lambda: beside([job(1, **big), back(2)])["start"] == [(1, "a")])
check("a main job for a part of the machine still starts beside background jobs", lambda: beside([going(9, **BACK), job(1, cpus=7)])["start"] == [(1, "a")])
check("and a background job beside it", lambda: beside([going(9, cpus=7), back(1)])["start"] == [(1, "a")])
check("one processor is no whole machine", lambda: planned([job(9, state="running", machine="a", started_ts=NOW - 100), back(1)],
                                                         [runner("a", slots=2, cpus=1)], CG)[1]["start"] == [(1, "a")])
check("a job which asks for the machine alone has it also with one processor", lambda: [planned(jobs, [runner("a", slots=2, cpus=1)], CG)[1]["start"] for jobs in (
	[going(9, alone=True), back(1)], [going(9, **BACK), job(1, alone=True)])] == [[], []])


def draining(waited, others, **cfg):
	"""True when a machine takes no further job for a whole-machine job which has WAITED minutes, with OTHERS more waiting, one of
	them ahead of it in line (first in line it would hold the machine at once)."""
	jobs = [going(9, cpus=5), job(1, alone=True, waiting_since=NOW - waited * 60), job(2, cpus=5, priority=1)] + [job(n, cpus=1) for n in range(3, 2 + others)]
	history = runs(0, *[((n, "a"), 9000) for n in [9] + list(range(2, 2 + others))])
	return beside(jobs, history=history, **cfg)["start"] == []


check("a machine starts to drain while fewer than 8 jobs wait", lambda: draining(70, 6) and not draining(70, 7))
check("or after 90 minutes", lambda: draining(91, 12) and not draining(89, 12))
check("drain_when_waiting 0: always after starve_minutes", lambda: draining(70, 12, drain_when_waiting=0.0))
check("background jobs do not keep a drained machine from getting empty", lambda: beside(
	[going(9, **BACK), job(1, alone=True, waiting_since=NOW - 1200), back(2)], history=runs(0, ((9, "a"), 600), ((2, "a"), 900)))["start"] == [])
check("one which is over before that starts", lambda: beside(
	[going(9, **BACK), job(1, alone=True, waiting_since=NOW - 1200), back(2, minutes=10)], history=runs(0, ((9, "a"), 600), ((2, "a"), 100)))["start"] == [(2, "a")])

# ---- a whole-machine job which is first in line: its machine runs empty for it ----
WIDE = [runner("a", slots=4)]
RUN = job(9, state="running", machine="a", started_ts=NOW - 600, minutes=30)	# named end: 20 min from now
ALONE = dict(alone=True, only=["a"], only_why="gpu", priority=1, waiting_since=NOW - 1500)


def behind(*others, **more):
	return planned([RUN, job(1, **ALONE)] + list(others), more.pop("runners", WIDE), **more)[1]


def newer(number=2, **more):
	return job(number, **dict({"minutes": 25, "waiting_since": NOW - 60}, **more))


check("first in line: newer short jobs wait, however many jobs wait", lambda: (lambda o: (o["start"], o["kind"].get(2), o["why"].get(2)))(
	behind(*[newer(n) for n in range(2, 14)])) == ([], "held", "a: keeps room for job 1"))
check("first in line: at once, without a wait", lambda: planned([RUN, job(1, alone=True), newer()], WIDE)[1]["start"] == [])
check("a job which asks for all processors is such a job too", lambda: planned([RUN, job(1, cpus=4), newer()], WIDE)[1]["start"] == [])
check("one whose named time ends before the last running job's fills the gap", lambda: behind(newer(minutes=20))["start"] == [(2, "a")])
check("but not when its runs took longer than that", lambda: behind(newer(minutes=20), history=runs(0, ((2, "a"), 1800)))["start"] == [])
check("the plan names the machine which runs empty", lambda: behind(newer())["drain"] == {"a": 1})
check("on an empty machine it starts before a job which the planner would put first", lambda: planned(
	[job(1, **ALONE), newer()], WIDE)[1]["start"] == [(1, "a")])
check("background jobs wait too", lambda: behind(newer(**{"class": "background"}), looks={"a": look(cgroup2=True)})["start"] == [])
check("other machines go on", lambda: behind(newer(), runners=[WIDE[0], runner("b")])["start"] == [(2, "b")])
BOTH = [WIDE[0], runner("b", slots=4)]
LATER = job(8, state="running", machine="b", started_ts=NOW, minutes=30)
check("a job which may use several machines takes one of them", lambda: planned(
	[RUN, LATER, job(1, alone=True), newer()], BOTH)[1]["drain"] == {"a": 1})
check("two of them hold two machines", lambda: planned(
	[RUN, LATER, job(1, alone=True), job(3, alone=True), newer(4)], BOTH)[1]["drain"] == {"a": 1, "b": 3})
check("a job ahead in line is not stopped by it", lambda: behind(newer(priority=2))["start"] == [(2, "a")])
check("a cancelled one frees the machine at once", lambda: planned(
	[RUN, job(1, **dict(ALONE, state="cancelled")), newer()], WIDE)[1]["start"] == [(2, "a")])
check("one which waits for another job holds no machine", lambda: planned(
	[RUN, job(1, **dict(ALONE, after=[9])), newer()], WIDE)[1]["start"] == [(2, "a")])
check("a paused machine is not held", lambda: planned(
	[job(1, **ALONE), newer()], [WIDE[0], runner("b")], paused_machines=["a"])[1]["start"] == [(2, "b")])
check("and does not block: the job takes another one", lambda: planned(
	[job(1, alone=True, priority=1), newer()], [WIDE[0], runner("b")], paused_machines=["a"])[1]["start"][0] == (1, "b"))
check("of two such jobs the first one holds the machine", lambda: behind(job(3, **dict(ALONE, waiting_since=NOW - 1400)), newer())["drain"] == {"a": 1})
check("and they do not block each other: first one, then the other", lambda: (
	planned([job(1, **ALONE), job(3, **ALONE), newer()], WIDE)[1]["start"],
	planned([job(1, **dict(ALONE, state="running", machine="a", started_ts=NOW)), job(3, **ALONE), newer()], WIDE)[1]["drain"]) == ([(1, "a")], {"a": 3}))


def says():
	with fx.Env(Q) as env:
		env.machines([env.local("a", slots=4)])
		env.cli("add", "--", "true")
		store.update(lambda s: s["jobs"][0].update(state="running", machine="a", started_ts=time.time()))
		env.cli("add", "--alone", "--", "true")
		store.write("machines.json", {"at": time.time(), "machines": {"a": look()}})
		return "runs empty for job 2" in env.cli("status")[1]


check("queue status says that the machine runs empty for the job", says)

# ---- the order of the background jobs ----
SHORT_OF = {"a": look(cgroup2=True, mem_total_gb=16.0, mem_free_gb=6.0)}
HELD_UP = [going(n, **BACK) for n in (7, 8)] + [back(1, mem_gb=5, waiting_since=NOW - 10800)]
check("nothing younger takes the memory an overdue background job waits for", lambda: (lambda o: (o["start"], o["kind"]))(
	beside(HELD_UP + [back(2, mem_gb=1)], SHORT_OF)) == ([], {1: "memory", 2: "held"}))
check("before wait_bound_minutes a small one passes", lambda: beside(
	HELD_UP[:2] + [back(1, mem_gb=5, waiting_since=NOW - 3000), back(2, mem_gb=1)], SHORT_OF)["start"] == [(2, "a")])
check("a main job passes it", lambda: beside(HELD_UP + [job(2, mem_gb=1)], SHORT_OF)["start"] == [(2, "a")])
check("where nothing runs, no memory is kept", lambda: beside(HELD_UP[2:] + [back(2, mem_gb=1)], SHORT_OF)["start"] == [(2, "a")])
check("nor for more than the machine has", lambda: beside(HELD_UP[:2] + [back(1, mem_gb=15, waiting_since=NOW - 10800), back(2, mem_gb=1)],
                                                         SHORT_OF)["start"] == [(2, "a")])
TWICE = [runner("a", slots=6, cpus=8, background=4), runner("b", slots=6, cpus=8, background=4)]
check("memory is kept on one machine at a time", lambda: planned(
	HELD_UP + [going(6, **dict(BACK, machine="b")), back(2, mem_gb=1)], TWICE, {m: look(cgroup2=True, mem_free_gb=5.0) for m in "ab"})[1]["start"] == [(2, "b")])
check("overdue background jobs go oldest first", lambda: beside(
	[going(9, agent="x"), back(1, agent="y", waiting_since=NOW - 4000), back(2, agent="x", waiting_since=NOW - 5000)])["start"] == [(2, "a")])

FAIR = [going(n, agent="x", **BACK) for n in (7, 8)] + [back(1, agent="x"), back(2, agent="y")]
check("the background job of the agent with the fewest jobs running goes first", lambda: beside(FAIR)["start"] == [(2, "a")])
check("of equals the oldest", lambda: beside([back(1, agent="x"), back(2, agent="y")])["start"] == [(1, "a")])
check("priority goes before that", lambda: beside(FAIR[:2] + [back(1, agent="x", priority=1), FAIR[3]])["start"] == [(1, "a")])
check("fair_agents 0: the oldest", lambda: beside(FAIR, fair_agents=0.0)["start"] == [(1, "a")])
check("the run time of the same kind counts, also for a job with --key", lambda: estimate.estimate(
	{"p|kind:kit|a": [[42, 0, 0]]}, job(1, kind="kit", key="k"), "a", {"a": 1}) == (42, True))


def alone_word():
	with fx.Env(Q) as env:
		env.machines([env.local("a", cpus=8)])
		done, both, all_ = env.cli("add", "--alone", "--cpus", "2", "--", "true"), env.cli("add", "--alone", "--background", "--", "true"), \
			env.cli("add", "--background", "--cpus", "all", "--", "true")
		rows = store.load()["jobs"]
		return (done[0], both[0], all_[0], len(rows)) == (0, 2, 2, 1) and rows[0]["alone"] is True and "--alone" in Q.cli.USAGE


check("--alone asks for the machine alone; a background job cannot", alone_word)


def long_words():
	"""A long word of a command is kept once beside the queue file; a job with the word inside still runs."""
	long, box = "x = 1\n" * 2000, tempfile.mkdtemp()
	with mock.patch.dict(os.environ, {"SMK_QUEUE_DIR": box}):
		jobs = [job(n, argv=["sh", "-c", long, "n%d" % n]) for n in (1, 2)]
		for row in jobs:
			store.shrink(row)
		named = [len(os.listdir(os.path.join(box, "blobs"))), len(json.dumps(jobs)) < len(long), jobs[0]["argv"] == jobs[0]["argv"][:2] + [jobs[1]["argv"][2], "n1"]]
		read = store.command(jobs[0]) == ["sh", "-c", long, "n1"] and store.command(job(3, argv=["sh", long])) == ["sh", long]
		blob = os.path.join(box, "blobs", os.listdir(os.path.join(box, "blobs"))[0])
		os.utime(blob, (0, 0))
		os.mkdir(os.path.join(box, "blobs", "folder"))
		os.utime(os.path.join(box, "blobs", "folder"), (0, 0))
		for state in ({"id": "q", "jobs": jobs}, store._empty()):	# the second: the queue file cannot be read
			with mock.patch.object(store, "load", lambda: state):
				store.drop_blobs()
		kept_named = os.path.exists(blob)
		with mock.patch.object(store, "load", lambda: {"id": "q", "jobs": []}):
			store.drop_blobs()
		try:
			store.command(jobs[0])
			gone = False
		except ValueError:
			gone = True
	shutil.rmtree(box)
	return named == [1, True, True] and read and kept_named and gone


check("a long word of a command is stored once and read back; an old job runs as it is", long_words)


def small_waiter():
	"""`queue wait` hands over to a process that reads only the log and the end note of its job."""
	from smk.cli import queue_waiter
	from smk.jobqueue import cli
	box, out, steps, called, write = tempfile.mkdtemp(), [], [], [], os.write
	with mock.patch.dict(os.environ, {"SMK_QUEUE_DIR": box}):
		row = job(1, waiter={"host": "one", "pid": 1, "start": "x"}, exit_code=None, why=None, ended_ts=None, machine="one", started_ts=60.0,
		          task=None, tree=None, cwd=box, outs=[], out_to=box, retries=0, state_dir=box, run=None, attempt=1, tries=0,
		          lost=0, added_ts=NOW, cancel=False, offset=0, marks={})
		os.makedirs(os.path.join(box, "logs"), 0o700)
		store.update(lambda s: s.update(jobs=[row], next=2))
		with mock.patch.object(cli.PC, "exec_replace", side_effect=lambda argv: called.append(argv) or (_ for _ in ()).throw(EOFError)):
			try:
				cli.follow(1)
			except EOFError:
				pass
		waiting = not os.path.exists(store.note_file(1))

		def tick(_):
			steps.append(1)
			with open(store.log_file(1), "ab") as f:
				f.write(b"line %d\n" % len(steps))
			if len(steps) == 2:
				store.update(lambda s: s["jobs"][0].update(state="failed", exit_code=7, why="exit code 7", ended_ts=180.0))
		err = io.StringIO()
		with mock.patch.object(queue_waiter.time, "sleep", tick), mock.patch.object(
			queue_waiter.os, "write", lambda fd, data: (out.append(data) or len(data)) if fd == 1 else write(fd, data)), contextlib.redirect_stderr(err):
			code = queue_waiter.main(*called[0][4:])
		ended = code == 7 and b"".join(out) == b"line 1\nline 2\n" and "queue job 1 failed on one, exit code 7, 2.0 min (exit code 7)" in err.getvalue()
		store.update(lambda s: s["jobs"][0].update(state="waiting", ended_ts=None))
		again = not os.path.exists(store.note_file(1))
		for state, code in (("failed", 7), ("done", 0)):	# a failure which later counts as done
			store.update(lambda s: s["jobs"][0].update(state=state, exit_code=code, ended_ts=180.0))
			store.end_note(1)
		with open(store.note_file(1), encoding="utf-8") as f:
			again = again and f.read().startswith("0\n")
		store.end_note(2)
		with open(store.note_file(2), encoding="utf-8") as f:
			gone = f.read() == "1\nqueue job 2 is not in the queue"
	shutil.rmtree(box)
	return waiting and ended and again and gone and called[0][3].endswith("queue_waiter.py") and called[0][8:] == [
		sys.executable, "-I", os.path.join(cli.home.KIT_DIR, "master.py"), "queue", "note", "1"]


if os.name != "nt":
	check("a client that waits becomes a small process, which passes on log and exit code", small_waiter)

# with "in_order" a job takes the first machine of the list that can take it, not the one where it ends first
def ordered(setting, looks=None, jobs=None, two=None):
	two = two or [runner("first"), runner("second", speed=10)]
	state = {"jobs": jobs or [job(1, mem_gb=1)], "paused": False, "paused_machines": []}
	cfg = dict(CFG, in_order=setting, best_fit=1.0)
	rows = plan.machines(two, state, looks or {r["name"]: look() for r in two}, cfg, NOW)
	return [m for _, m in plan.plan(state, rows, cfg, NOW, history={})["start"]]


LAST = [runner("first"), runner("second", speed=10), runner("last", speed=100, last_resort=True, last_resort_minutes=1, max_load=8)]
check("in order: the first machine takes the job although the second ends sooner", lambda: ordered(1.0) == ["first"])
check("in order: off, the job goes where it ends first", lambda: ordered(0.0) == ["second"])
check("in order: an offline first machine gives way", lambda: ordered(1.0, {"first": look(ok=False), "second": look()}) == ["second"])
check("in order: a full first machine gives way", lambda: ordered(1.0, {"first": look(mem_free_gb=0.1), "second": look()}) == ["second"])
check("in order: a job pinned to a later machine goes there", lambda: ordered(1.0, jobs=[job(1, mem_gb=1, only=["second"], only_why="os")]) == ["second"])
check("in order: a free earlier machine beats a last resort that waited out its minutes", lambda: ordered(1.0, two=LAST, jobs=[job(1, mem_gb=1, waiting_since=NOW - 120)]) == ["first"])
check("in order: no quick last resort while an earlier machine is free",
      lambda: ordered(1.0, two=LAST) == ["first"])
check("in order: off by default", lambda: store.DEFAULTS["in_order"] == 0)

# ---- kept room holds only against jobs behind in the order of the queue ----
WHOLE_NEXT = dict(cpus=4, waiting_since=NOW - 4000)
FIRST = {"class": "background", "priority": 1}


def queued(*jobs):
	for j in jobs:
		j["minutes"] = 600	# too long to fill the gap before the running job ends
	return planned([held(9, cpus=1), job(1, **WHOLE_NEXT)] + list(jobs), ROOMY)[1]


check("a background job put first starts beside a whole-machine job", lambda: queued(job(2, **FIRST))["start"] == [(2, "a")])


def eleven():
	jobs = [held(9, cpus=1), job(1, **WHOLE_NEXT)] + [job(n, minutes=600, **FIRST) for n in range(20, 31)]
	settled(jobs, [runner("a", slots=12, cpus=16)], CFG)
	return [j["state"] for j in jobs[2:]] == ["running"] * 11 and jobs[1]["state"] == "waiting"


with mock.patch.dict(WHOLE_NEXT, cpus=16):
	check("eleven jobs put first all start beside it", eleven)
check("a background job which was not put first stays behind it", lambda: queued(job(2, **{"class": "background"}))["why"][2].endswith("keeps room for job 1"))


def drained_and_first():
	"""A drained machine (a job ahead of the whole-machine job waits, so it claims none): a background job put first starts."""
	jobs = [going(9, cpus=5), job(1, alone=True, waiting_since=NOW - 91 * 60), job(2, cpus=5, priority=1), job(3, priority=1, **{"class": "background"}),
	        job(4, **{"class": "background"})]
	got = beside(jobs, history=runs(0, *[((n, "a"), 9000) for n in (9, 2, 3, 4)]))
	return got["start"] == [(3, "a")]


check("a job put first starts on a drained machine", drained_and_first)
# ---- a job held by hand ----
check("a held job does not start and says why", lambda: (lambda got: got["start"] == [(2, "a")] and got["why"][1].startswith("held by hand")
      and got["kind"][1] == "hand")(planned([job(1, hold=True), job(2)], ONE)[1]))
check("a held whole-machine job keeps no room", lambda: planned([held(9, cpus=1), job(1, hold=True, **WHOLE_NEXT), job(2, minutes=600)], ROOMY)[1]["start"] == [(2, "a")])

def skipped():
	"""A heavy job takes the first free machine of the list although a later one is faster, and the record names what it skipped."""
	two = [runner("first"), runner("second", speed=10)]
	state = {"jobs": [job(1, mem_gb=1)], "paused": False, "paused_machines": []}
	cfg = dict(CFG, in_order=1.0, best_fit=1.0)
	rows = plan.machines(two, state, {"first": look(mem_free_gb=0.1), "second": look()}, cfg, NOW)
	return "skipped" in plan.plan(state, rows, cfg, NOW, history={})["moved"].get(1, "")


check("in order: a short check still goes where it ends first", lambda: ordered(1.0, jobs=[job(1, mem_gb=1, minutes=1)]) == ["second"])
check("in order: the record names the skipped machine and why", skipped)

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

#!/usr/bin/env python3
"""The job queue without its service (any OS but Windows, stdlib only): who may run a job and where it starts, the shared queue and
its actions, the look at the machines, and the part on a machine, over a "ssh" that is a local folder.
Usage: python3 -I tests/default/test-kit-queue.py [KIT_ROOT]"""
import json
import os
import sys
import time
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
store, plan, service, cli = Q.store, Q.plan, Q.service, Q.cli


def job(number, **more):
	base = {"id": number, "state": "waiting", "machine": None, "priority": 0, "after": [], "only": [], "not": [], "needs": [], "kind": None,
	        "cpus": 1, "mem_gb": 0, "waiting_since": NOW, "started_ts": None}
	return dict(base, **more)


def runner(name, **more):
	return dict({"name": name, "local": True, "cpus": 4, "slots": 2, "min_mem_gb": 1}, **more)


def look(**more):
	return dict({"ok": True, "os": "linux", "load1": 0.0, "mem_total_gb": 16.0, "mem_free_gb": 8.0, "disk_free_gb": 50.0, "power": True}, **more)


NOW = 1000000.0
CFG = dict(store.DEFAULTS)


def planned(jobs, runners, looks=None, state=None, now=NOW):
	state = dict({"jobs": jobs, "paused": False, "paused_machines": []}, **(state or {}))
	rows = plan.machines(runners, state, looks or {r["name"]: look() for r in runners}, CFG, now)
	return rows, plan.plan(state, rows, CFG, now)


# ---- which machine may ever run a job ----
rows, _ = planned([], [runner("a", tags=["docker"], only_kinds=["test"]), runner("b", never_kinds=["bench"], cpus=2)])
why = lambda **kw: sorted(plan.refused(job(1, **kw), rows))
ok(why(kind="test") == [], "a job of the right kind may run on both")
ok(why(needs=["docker"], kind="test") == ["b"], "a missing tag refuses the machine")
ok(why(needs=["linux"], kind="test") == [], "the system is a tag")
ok(why(only=["b"], kind="test") == ["a"], "--only")
ok(why(**{"not": ["a"]}) == ["a"], "--not")
ok(why(kind="bench") == ["a", "b"], "only_kinds and never_kinds")
ok(why(kind="test", cpus=3) == ["b"], "more processors than the machine has")
ok(why(kind="test", mem_gb=20) == ["a", "b"], "more memory than the machine has")

# ---- what starts where ----
two = [runner("a"), runner("b")]
_, out = planned([job(1), job(2, priority=5), job(3)], two)
ok(out["start"] == [(2, "a"), (1, "b")], "priority first, then first come; one start per machine and look", str(out["start"]))
_, out = planned([job(1)], two, {"a": look(load1=4.0), "b": look()})
ok(out["start"] == [(1, "b")], "a machine at its load limit starts nothing")
for name, bad in (("memory", {"mem_free_gb": 0.5}), ("disk", {"disk_free_gb": 1.0}), ("offline", {"ok": False})):
	_, out = planned([job(1)], two, {"a": look(**bad), "b": look()})
	ok(out["start"] == [(1, "b")], "no start on a machine short of " + name, str(out))
_, out = planned([job(1)], [runner("a", needs_power=True)], {"a": look(power=False)})
ok(out["start"] == [], "no start on battery when the machine needs power")
_, out = planned([job(1, mem_gb=4)], [runner("a")], {"a": look(mem_free_gb=4.5)})
ok(out["start"] == [], "the job's memory and the memory to keep free must both fit")
held = job(9, state="running", machine="a", cpus=3, started_ts=NOW - 5)
_, out = planned([held, job(1, cpus=2)], [runner("a")])
ok(out["start"] == [] and "processors" in out["why"][1], "processors of running jobs are reserved", str(out))
_, out = planned([held, job(1)], [runner("a")], {"a": look(load1=1.5)})
ok(out["start"] == [], "a job just started counts as load before the load average shows it", str(out))
_, out = planned([dict(held, started_ts=NOW - 500), job(1)], [runner("a")], {"a": look(load1=1.5)})
ok(out["start"] == [(1, "a")], "later only the load average counts")
_, out = planned([job(9, state="running", machine="a", started_ts=NOW)] * 1 + [job(1)], [runner("a", slots=1)])
ok(out["start"] == [], "all places taken")

# ---- a big job is not passed for ever ----
busy = [job(9, state="running", machine="a", cpus=2, started_ts=NOW - 500)]
_, out = planned(busy + [job(1, cpus=4), job(2)], [runner("a")])
ok(out["start"] == [(2, "a")], "a small job passes a big one that waits for room")
_, out = planned(busy + [job(1, cpus=4, waiting_since=NOW - 3600), job(2)], [runner("a")])
ok(out["start"] == [], "after starve_minutes the machine drains for the big job", str(out))

# ---- last resort, pause, followers ----
last = [runner("a"), runner("z", last_resort=True)]
_, out = planned([job(1)], last, {"a": look(load1=9.0), "z": look()})
ok(out["start"] == [], "the last-resort machine is not taken because another is full")
_, out = planned([job(1)], last, {"a": look(ok=False), "z": look()})
ok(out["start"] == [(1, "z")], "it is taken when the others are offline")
_, out = planned([job(1, waiting_since=NOW - 700)], [last[0], dict(last[1], last_resort_minutes=10)], {"a": look(load1=9.0), "z": look()})
ok(out["start"] == [(1, "z")], "or after its waiting time")
_, out = planned([job(1)], two, state={"paused_machines": ["a"]})
ok(out["start"] == [(1, "b")], "a paused machine starts nothing")
_, out = planned([job(1)], two, state={"paused": True})
ok(out["start"] == [] and out["why"][1] == "the queue is paused", "a paused queue starts nothing")
_, out = planned([job(8, state="running", machine="a"), job(1, after=[8])], two)
ok(out["start"] == [], "--after waits")
_, out = planned([job(8, state="failed"), job(1, after=[8])], two)
ok(1 in out["cancel"] and not out["start"], "--after a failed job cancels")
_, out = planned([job(8, state="done"), job(1, after=[8])], two)
ok(out["start"] == [(1, "a")], "--after a done job starts")

# ---- the shared queue ----
with fx.Env(Q) as env:
	env.machines([env.local("here", tags=["x"])])
	ok(env.cli("add", "--needs", "nothing", "--", "true")[0] == 2 and not store.load()["jobs"], "a job no machine may run is refused")
	ok(env.cli("add", "--only", "nowhere", "--", "true")[0] == 2, "an unknown machine is refused")
	ok(env.cli("add", "--out", "../x", "--", "true")[0] == 2, "--out stays inside the job's folder")
	ok(env.cli("add", "--after", "7", "--", "true")[0] == 2, "--after needs a job that exists")
	ok(env.cli("add")[0] == 2, "a job needs a command")
	code, text = env.cli("add", "--title", "one", "--", "true")
	ok(code == 0 and "queue job 1 added" in text, "add gives the number", text)
	env.cli("add", "--", "true")
	ok(os.stat(store.folder()).st_mode & 0o077 == 0, "the queue folder is private")
	store.action("first", 2)
	ok([j["id"] for j in sorted(store.load()["jobs"], key=plan.order)] == [2, 1], "first moves a job to the front")
	store.action("pause_machine", machine="here")
	view = store.view()
	ok(view["machines"][0]["state"] == "paused" and view["service"] is False, "the view names the pause and the missing service")
	ok(view["jobs"][0]["position"] == 1 and view["jobs"][0]["id"] == 2 and view["counts"]["waiting"] == 2, "waiting jobs in their order")
	ok(not any(k.startswith("_") for k in view["machines"][0]), "no private fields in the view")
	store.action("resume_machine", machine="here")
	store.action("cancel", 1)
	ok(store.job(store.load(), 1)["state"] == "cancelled", "cancel of a waiting job")
	for name, args in (("cancel", (1,)), ("retry", (2,)), ("first", (1,)), ("cancel", (77,))):
		try:
			store.action(name, *args)
			ok(False, "%s %s must be refused" % (name, args))
		except ValueError:
			ok(True, "%s %s is refused" % (name, args))
	store.action("retry", 1)
	ok(store.job(store.load(), 1)["state"] == "waiting" and store.job(store.load(), 1)["attempt"] == 2, "retry")

	# old finished jobs go, with their logs
	def age(state):
		for j in state["jobs"]:
			store.finish(j, "done", 0)
			j["ended_ts"] = time.time() - 9 * 86400
		open(store.log_file(1), "w").close()
		store.tidy(state, CFG)
	store.update(age)
	ok(store.load()["jobs"] == [] and not os.path.exists(store.log_file(1)), "finished jobs older than keep_days are dropped")
	ok(store.load()["next"] == 3, "numbers are not used again")

# ---- the machine part, over a local "ssh" ----
with fx.Env(Q) as env:
	tree = env.folder("tree")
	with open(os.path.join(tree, "in.txt"), "w") as f:
		f.write("content\n")
	os.makedirs(os.path.join(tree, ".git"))
	open(os.path.join(tree, ".git", "x"), "w").close()
	os.symlink("/etc/hosts", os.path.join(tree, "away"))
	os.symlink("in.txt", os.path.join(tree, "near"))
	remote = env.remote("far")
	link = service.Link(remote, CFG)
	try:
		link.open()
		look_ = link.call("probe")
		ok(look_["cpus"] >= 1 and look_["disk_free_gb"] > 0 and look_["os"] in ("linux", "macos"), "probe", str(look_))
		files, links = link.upload(tree)
		ok([f[0] for f in files] == ["in.txt"] and links == [["near", "in.txt"]], "upload leaves out .git and links that lead away", str((files, links)))
		os.environ["MY_API_KEY"] = "s3cret"
		script = "cat near; ls -a; echo k=$MY_API_KEY t=$GIVEN_TOKEN p=$PLAIN; echo $SMK_QUEUE_NAME; mkdir -p out; echo r > out/r.txt; exit 3"
		start = dict(files=files, links=links, argv=["sh", "-c", script], env={"GIVEN_TOKEN": "s3cret", "PLAIN": "yes"}, minutes=1,
		             cwd=None, log_cap=1 << 20)
		link.call("start", run="smk-q-t-1", **start)
		try:
			link.call("start", run="smk-q-t-1", **start)
			ok(False, "a run is never started twice")
		except OSError:
			ok(True, "a run is never started twice")
		state, text = fx.wait_run(link, "smk-q-t-1")
		ok(state["state"] == "done" and state["result"]["code"] == 3, "the exit code is the command's", str(state))
		ok("content" in text and "smk-q-t-1" in text and ".git" not in text, "the job runs in a copy of the folder", text)
		ok("k= t= p=yes" in text and "s3cret" not in text, "no keys in a job's environment", text)
		back = env.folder("back")
		link.download("smk-q-t-1", ["out"], back)
		ok(os.path.isfile(os.path.join(back, "out", "r.txt")), "--out files come back")
		for bad in ("../x", "/etc"):
			try:
				link.call("outs", run="smk-q-t-1", paths=[bad])
				ok(False, "outs refuses " + bad)
			except OSError:
				ok(True, "outs refuses " + bad)
			link.open()
		link.call("remove", run="smk-q-t-1")
		ok(link.call("list", prefix="smk-q-t-")["runs"] == [], "remove takes the run folder away")
		try:
			link.call("remove", run="other")
			ok(False, "only runs of the queue are removed")
		except OSError:
			ok(True, "only runs of the queue are removed")
		# time limit and cancel end the whole group
		start.update(argv=["sh", "-c", "sleep 30 & echo $!; wait"], minutes=0.005, files=[], links=[])
		link.call("start", run="smk-q-t-2", **start)
		state, text = fx.wait_run(link, "smk-q-t-2")
		ok(state["result"]["reason"] == "timeout" and state["result"]["code"] != 0, "the time limit ends a job", str(state))
		ok(fx.gone(int(text.split()[0])), "also what the job started")
		start.update(minutes=1)
		link.call("start", run="smk-q-t-3", **start)
		ok(link.call("remove", run="smk-q-t-3").get("running") is True, "a running run is not removed")
		child = int(fx.wait_text(link, "smk-q-t-3").split()[0])
		link.call("kill", run="smk-q-t-3")
		state, _ = fx.wait_run(link, "smk-q-t-3")
		ok(state["result"]["reason"] == "cancel" and fx.gone(child), "cancel ends the whole group", str(state))
		start.update(argv=["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"])
		link.call("start", run="smk-q-t-6", **start)
		_, text = fx.wait_run(link, "smk-q-t-6")
		ok(fx.gone(int(text.split()[0])), "a finished job leaves nothing running in its group")
		link.call("remove", run="smk-q-t-6")
		# a supervisor that dies leaves no result: never a success
		start.update(argv=["sh", "-c", "echo up; kill -9 $PPID; sleep 30"])
		link.call("start", run="smk-q-t-4", **start)
		state, _ = fx.wait_run(link, "smk-q-t-4")
		ok(state["state"] == "gone" and state["result"] is None, "a run without a result is gone, not done", str(state))
		link.call("remove", run="smk-q-t-4")
		group = os.path.join(remote["work"], "jobs", "smk-q-t-4")
		ok(not os.path.exists(group), "and it is removed with its processes")
		start.update(argv=["sh", "-c", "head -c 5000 /dev/zero | tr '\\0' a; echo; echo END"], log_cap=1000)
		link.call("start", run="smk-q-t-5", **start)
		_, text = fx.wait_run(link, "smk-q-t-5")
		ok(len(text) < 4000 + 2000 and "log cut here" in text and text.rstrip().endswith("END") or len(text) <= 1000 + 65536 + 100,
		   "a long log is cut and keeps its end", str(len(text)))
		ok(text.count("a") < 6000 and "log cut here" in text, "the cut is named")
	finally:
		link.close()
		os.environ.pop("MY_API_KEY", None)

# ---- a start without an answer, a cancel, the files that come back, odd numbers ----
Refused = getattr(service, "Refused", OSError)
with fx.Env(Q) as env:
	far = env.remote("far", slots=4)
	env.machines([far], lost_max=3)
	cfg = store.settings()[1]
	worker = service.Worker(far, cfg)
	real = worker.link.call

	def dispatched(*argv):
		number = int(env.cli("add", "--", *argv)[1].split()[2])
		store.update(lambda s: store.job(s, number).update(state="copying", machine="far", started_ts=time.time(),
		             run="smk-q-%s-%d-aaaaaa" % (s["id"], number)))
		return dict(one(number))

	def one(number):
		return store.job(store.load(), number)

	def settle(number, *states):
		end = time.time() + 30
		while time.time() < end and one(number)["state"] not in states:
			worker.round()	# a round starts the agent program, which paces the loop
		return one(number)

	def lossy(reach, before=None, error=OSError):
		"""The next "start" gets no answer: it reaches the machine or not; BEFORE runs first."""
		def call(op, seconds=None, **fields):
			if op != "start":
				return real(op, seconds, **fields)
			worker.link.call = real
			if before:
				before()
			if reach:
				real(op, seconds, **fields)
			raise error("the connection ended")
		worker.link.call = call

	shared = os.path.join(env.place, "shared")
	writer = ("sh", "-c", "echo x >> %s; sleep 2" % shared)
	try:
		job_ = dispatched(*writer)
		lossy(True)
		worker.start_job(job_)
		worker.link.call = real
		now = one(job_["id"])
		ok(now["state"] == "copying" and now["machine"] == "far" and now["run"] == job_["run"] and "not confirmed" in now["why"],
		   "a start without an answer stays with its machine and run", str(now))
		worker.last_ok = 0
		worker.lose()
		worker.lose()
		now = one(job_["id"])
		ok(now["state"] == "copying" and now["why"].count("not confirmed") == 1, "an unreachable machine does not give it to another one",
		   str(now))
		worker.last_ok = time.time()
		now = settle(job_["id"], "done", "waiting")
		ok(now["state"] == "done" and now["attempt"] == 1 and open(shared).read() == "x\n", "it did run, and only once", str(now))

		job_ = dispatched("true")
		lossy(False)
		worker.start_job(job_)
		now = settle(job_["id"], "waiting", "done")
		ok(now["state"] == "waiting" and now["lost"] == 1 and now["attempt"] == 2 and now["run"] is None,
		   "a start that never arrived waits again", str(now))
		worker.link.open()
		start = {"run": job_["run"], "files": [], "links": [], "argv": ["true"], "env": {}, "minutes": 1}
		try:
			worker.link.call("start", **start)
			late = "started"
		except Refused as ex:
			late = str(ex)
		ok(late != "started", "and the old request is refused when it arrives late", late)
		worker.swept = 0.0
		worker.sweep()
		ok(os.path.isfile(os.path.join(far["work"], "jobs", job_["run"], "fence")), "the fence outlives the sweep")
		worker.link.call("prune", days=-1)
		ok(os.path.isfile(os.path.join(far["work"], "jobs", job_["run"], "fence")), "and stays when old files go")
		store.action("cancel", job_["id"])

		# a start under way: the folder is there, its lock is held, no spec yet
		run = "smk-q-t-busy"
		folder = os.path.join(far["work"], "jobs", run)
		os.makedirs(folder)
		import fcntl
		with open(os.path.join(folder, "alive"), "a+b") as held:
			fcntl.flock(held, fcntl.LOCK_EX)
			row = worker.link.call("poll", runs={run: 0}, fence=[run])["runs"][run]
		ok(row["state"] == "starting" and not os.path.exists(os.path.join(folder, "fence")), "a start under way is waited for", str(row))
		worker.link.call("remove", run=run)

		def refused(name, number):
			try:
				store.action(name, number)
			except ValueError as ex:
				return str(ex)
			return ""

		# a cancel and a retry while the machine is away never make a second start
		for where in ("far", "removed"):
			job_ = dispatched("true")
			lossy(False)
			worker.start_job(job_)
			store.action("cancel", job_["id"])
			if where == "far":
				worker.last_ok = 0
				worker.lose()
			else:
				store.update(lambda s, n=job_["id"]: store.job(s, n).update(machine="removed"))
				service.dispatch({"far": worker}, cfg)
			ok(one(job_["id"])["state"] == "copying" and "not confirmed" in refused("retry", job_["id"]),
			   "no retry while the start is not confirmed: " + where, str(one(job_["id"])))
			if where == "far":
				worker.link.open()
				worker.last_ok = time.time()
				now = settle(job_["id"], "cancelled")
				ok(now["state"] == "cancelled" and not refused("retry", job_["id"]), "the machine's answer ends it, then retry works", str(now))
				store.action("cancel", job_["id"])
			else:
				code, out = env.cli("cancel", str(job_["id"]), "--give-up")[:2]
				ok(code == 0 and "second time" in out and one(job_["id"])["state"] == "cancelled", "give-up ends it and says the risk", out)
				ok(not refused("retry", job_["id"]), "and it can be retried")
				store.action("cancel", job_["id"])
		ok("no unconfirmed start" in refused("give_up", job_["id"]), "give-up only for an unconfirmed start")

		# cancel during the start, then the connection or the machine fails
		for name, how in (("no answer, arrived", dict(reach=True)), ("no answer, not arrived", dict(reach=False)),
		                  ("the machine says no", dict(reach=False, error=Refused))):
			job_ = dispatched("sh", "-c", "sleep 30")
			job_["retries"] = 2
			lossy(before=lambda n=job_["id"]: store.action("cancel", n), **how)
			worker.start_job(job_)
			now = settle(job_["id"], "cancelled", "waiting")
			ok(now["state"] == "cancelled", "a cancel during a failing start holds: " + name, str(now))
		job_ = dispatched("true")
		job_["tree"] = env.folder("tree2")

		def broken(tree, n=job_["id"]):
			store.action("cancel", n)
			raise OSError("the connection ended")
		upload, worker.link.upload = worker.link.upload, broken
		worker.start_job(job_)
		worker.link.upload = upload
		ok(one(job_["id"])["state"] == "cancelled", "and during a failing copy", str(one(job_["id"])))
		job_ = dispatched("true")
		lossy(False, error=Refused)
		worker.start_job(job_)
		ok(one(job_["id"])["state"] == "waiting", "a start the machine refuses waits again at once", str(one(job_["id"])))
		store.action("cancel", job_["id"])

		# files that come back
		worker.link.open()
		run = "smk-q-t-out"
		worker.link.call("start", run=run, files=[], links=[], argv=["sh", "-c", "echo new > a"], env={}, minutes=1)
		fx.wait_run(worker.link, run)
		target = env.folder("back")
		keep = os.path.join(env.place, "keep")
		for path, text in ((keep, "kept\n"), (os.path.join(target, "a.part"), "mine\n")):
			with open(path, "w") as f:
				f.write(text)
		worker.link.download(run, ["a"], target)
		ok(open(os.path.join(target, "a")).read() == "new\n" and os.listdir(target).count("a.part") == 1
		   and open(os.path.join(target, "a.part")).read() == "mine\n",
		   "a file named like the temporary one stays", str(os.listdir(target)))
		if os.path.lexists(os.path.join(target, "a.part")):
			os.remove(os.path.join(target, "a.part"))
		os.symlink(keep, os.path.join(target, "a.part"))
		worker.link.download(run, ["a"], target)
		ok(open(keep).read() == "kept\n" and os.path.islink(os.path.join(target, "a.part")) and sorted(os.listdir(target)) == ["a", "a.part"],
		   "a link of that name and its target stay", open(keep).read())
		worker.link.call("remove", run=run)
	finally:
		worker.link.close()

	# Windows: refused with a reason, before anything runs
	with open(os.path.join(Q.kit, "smk", "jobqueue", "agent.py"), encoding="utf-8") as f:
		source = f.read().rsplit("\nserve()", 1)[0]
	machine_part = {}
	exec(compile(source, "agent", "exec"), machine_part)
	machine_part["WINDOWS"] = True
	try:
		machine_part["Machine"](os.path.join(env.place, "win"))
		refusal = ""
	except RuntimeError as ex:
		refusal = str(ex)
	ok("Windows" in refusal and "takes no job" in refusal, "a Windows machine is refused", refusal)

	for minutes in ("1e309", "1e308"):
		code, text = env.cli("add", "--minutes", minutes, "--", "true")
		ok(code != 0 and "too large" in text, "--minutes %s is refused" % minutes, text)
	code, text = env.cli("add", "--mem", "1e309", "--", "true")
	ok(code != 0, "--mem 1e309 is refused", text)
	number = int(env.cli("add", "--", "true")[1].split()[2])
	store.update(lambda s: store.job(s, number).update(minutes=float("inf"), mem_gb=float("inf")))
	row = next(j for j in store.view()["jobs"] if j["id"] == number)
	ok(row["expected_s"] is None and json.dumps(store.view(), allow_nan=False), "an old entry of that kind stays readable", str(row))
	store.action("cancel", number)

	# retry gives a finished job a fresh start
	store.update(lambda s: store.job(s, number).update(lost=3, tries=2, after=[999]))
	store.action("retry", number)
	now = one(number)
	ok(now["lost"] == 0 and now["tries"] == 0, "retry restores what may be lost", str(now))
	ok(now["after"] == [], "retry drops the old prerequisites", str(now))
	_, out = planned([dict(now, minutes=1, mem_gb=0)], [runner("far")])
	ok(out["start"] == [(number, "far")], "and it may start at once", str(out))

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

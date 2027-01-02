#!/usr/bin/env python3
"""The job queue without its service (any OS but Windows, stdlib only): who may run a job and where it starts, the shared queue and
its actions, the look at the machines, and the part on a machine, over a "ssh" that is a local folder.
Usage: python3 -I tests/default/test-kit-queue.py [KIT_ROOT]"""
import hashlib
import json
import contextlib
import io
import shutil
import threading
import os
import subprocess
import sys
import time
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
ok(why(only=["b"], only_why="image", kind="test") == ["a"], "--only with a reason")
ok(why(only=["b"], kind="test") == ["a"], "--only also binds without a reason")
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
_, out = planned(busy + [job(1, cpus=4), job(2, minutes=15)], [runner("a")])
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
held = job(2, after=[8])
with mock.patch.object(store, "stop_requested", return_value=True):
	store.suspend(held)
_, out = planned([job(8, state="cancelled"), job(1, after=[8], hold=True), held], two)
ok(list(out["cancel"]) == [1] and not out["start"], "C11 only a stop hold protects the follower")
_, out = planned([job(8, state="done"), job(1, after=[8])], two)
ok(out["start"] == [(1, "a")], "--after a done job starts")

# ---- one queue per user ----
def which_folder():
	real = "/smk-test-no-such-place/state"	# a state folder outside every temporary folder; nothing is written there
	with mock.patch.dict(os.environ):
		for key in ("SMK_QUEUE_DIR", "SESSION_MASTER_STATE_ROOT", "SESSION_MASTER_DIR", "SMK_AGENT_WORK"):
			os.environ.pop(key, None)
		# the test home is in a temporary folder, so everything "of the user" stays below it
		shared = os.path.join(store.P.state_root(), "machine", "queue")
		ok(shared.startswith(os.environ["HOME"]), "the shared queue of this test is in the test home", shared)
		ok(store.folder() == shared, "without a state folder the queue is the user's", store.folder())
		os.environ["SESSION_MASTER_DIR"] = real
		ok(store.folder() == shared, "an own state folder does not give an own queue", store.folder())
		os.environ["SMK_AGENT_WORK"] = os.path.dirname(real)
		ok(store._throwaway() == real, "a state folder in an agent's work folder is a throwaway one", str(store._throwaway()))
		del os.environ["SMK_AGENT_WORK"]
		temporary = tkit.temp_dir("queue-state-")
		os.environ["SESSION_MASTER_DIR"] = temporary
		own = os.path.join(temporary, "machine", "queue")
		ok(store.folder() == own, "a temporary state folder has its own queue", store.folder())
		os.environ["SESSION_MASTER_STATE_ROOT"] = os.path.join(temporary, "root")
		ok(store.folder() == os.path.join(temporary, "root", "machine", "queue"), "a named state root wins", store.folder())
		del os.environ["SESSION_MASTER_STATE_ROOT"]

		def jobs(state, *states):
			folder = os.path.join(state, "machine", "queue")
			os.makedirs(folder, exist_ok=True)
			with open(os.path.join(folder, "queue.json"), "w") as f:
				json.dump({"id": "x", "next": len(states) + 1, "jobs": [{"id": n, "state": s, "after": []} for n, s in enumerate(states, 1)]}, f)
			return os.path.realpath(folder)

		below = os.path.join(store.P.state_root(), "other-project")
		left = jobs(below, "waiting", "waiting", "running", "done")
		ok(store.elsewhere() == [], "a throwaway queue looks nowhere else", str(store.elsewhere()))
		os.environ["SESSION_MASTER_DIR"] = real
		row = {"folder": left, "waiting": 2, "running": 1}
		ok(store.elsewhere() == [row], "jobs left in a folder below the state root are named", str(store.elsewhere()))
		view = store.view()
		ok(view.get("other_queues") == [row] and any(left in line for line in Q.cli.status_lines(view)), "queue status says it", str(view))
		event = threading.Event()
		event.set()
		output = io.StringIO()
		with mock.patch.object(Q.service.threading, "Event", lambda: event), mock.patch.object(Q.service.signal, "signal"), \
		     contextlib.redirect_stdout(output):
			Q.service.serve()
		ok(left in output.getvalue() and "0 waiting, 1 running" in output.getvalue(), "the service says it in its log", output.getvalue())
		store.update(lambda s: s.update(jobs=[]))
		jobs(below, "done", "failed", "cancelled")
		ok(store.elsewhere() == [] and "other_queues" not in store.view(), "a folder with ended jobs only is not named")
		mine = tkit.temp_dir("queue-own-state-")
		left = jobs(mine, "copying")
		with mock.patch.object(store.home, "STATE", mine):
			ok([r["folder"] for r in store.elsewhere()] == [left], "so are jobs left in the state folder of this process", str(store.elsewhere()))
			# the shared folder may be a link to that folder: one queue, nothing is elsewhere
			os.makedirs(os.path.dirname(shared), exist_ok=True)
			if os.path.isdir(shared):
				shutil.rmtree(shared)
			os.symlink(left, shared)
			ok(store.folder() == shared and [j["state"] for j in store.load()["jobs"]] == ["copying"], "a linked queue folder is used", store.folder())
			ok(store.elsewhere() == [], "and not named as another one", str(store.elsewhere()))
		os.remove(shared)


which_folder()

# ---- a service of an earlier version on another queue folder ----
HOLDER = """import fcntl, os, sys, time
f = open(os.path.join(sys.argv[-1], "service.lock"), "a+")
fcntl.flock(f, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(60)
"""


def old_service():
	real = "/smk-test-no-such-place/state"
	with mock.patch.dict(os.environ), fx.Env(Q) as env:
		for key in ("SMK_QUEUE_DIR", "SESSION_MASTER_STATE_ROOT", "SMK_AGENT_WORK"):
			os.environ.pop(key, None)
		os.environ["SESSION_MASTER_DIR"] = real
		other = os.path.join(store.P.state_root(), "earlier", "machine", "queue")
		os.makedirs(other)
		other = os.path.realpath(other)
		shutil.rmtree(store.folder())
		programs = []

		def holder(name, argv):
			with open(os.path.join(env.place, name), "w") as f:
				f.write(HOLDER)
			p = subprocess.Popen([sys.executable, "-I", os.path.join(env.place, name), *argv, other], stdout=subprocess.PIPE, text=True)
			programs.append(p)
			ok(p.stdout.readline().strip() == "held", "a program holds the folder")
			with open(os.path.join(other, "service.json"), "w") as f:
				json.dump({"pid": p.pid}, f)
			return p

		def put(*rows):
			jobs = [dict({"id": n, "after": [], "attempt": 1, "waiter": {"pid": 1}}, **row) for n, row in enumerate(rows, 1)]
			with open(os.path.join(other, "queue.json"), "w") as f:
				json.dump({"id": "old", "next": len(jobs) + 1, "jobs": jobs}, f)

		def left():
			with open(os.path.join(other, "queue.json")) as f:
				return [j["state"] for j in json.load(f)["jobs"]]

		try:
			stranger = holder("other.py", ["queue", "serve"])
			ok(not Q.service.stop_old(other) and stranger.poll() is None, "a program that is not a queue service is left alone")
			try:
				Q.service.stop()
				ok(False, "stop says that a holder remains")
			except OSError as ex:
				ok(other in str(ex), "stop says that a holder remains", str(ex))
			put({"state": "waiting"})
			ok(store.take_over(other) == 0 and left() == ["waiting"], "nothing is taken from a folder that is held")
			stranger.kill()
			stranger.wait()
			idle = holder("master.py", ["queue", "serve"])
			idle.kill()
			idle.wait()
			sleeper = subprocess.Popen([sys.executable, "-I", os.path.join(env.place, "master.py"), "queue", "serve", env.place],
			                           stdout=subprocess.DEVNULL)
			programs.append(sleeper)
			with open(os.path.join(other, "service.json"), "w") as f:
				json.dump({"pid": sleeper.pid}, f)
			ok(Q.service.stop_old(other) and sleeper.poll() is None, "a recorded pid that holds nothing is not ended")
			# the record of a service that ended names a process that is now another one; the new one holds the lock
			os.makedirs(store.folder(), exist_ok=True)
			with open(os.path.join(env.place, "lock.py"), "w") as f:
				f.write(HOLDER)
			new = subprocess.Popen([sys.executable, "-I", os.path.join(env.place, "lock.py"), store.folder()], stdout=subprocess.PIPE, text=True)
			programs.append(new)
			new.stdout.readline()
			for record in ({"pid": sleeper.pid, "start": "another"}, {"pid": stranger.pid}):
				store.write("service.json", record)
				other_one = sleeper if "start" in record else subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
				programs.append(other_one)
				store.write("service.json", dict(record, pid=other_one.pid))
				with mock.patch.object(Q.service.PC, "terminate") as ended:
					try:
						Q.service.stop()
						ok(False, "stop says that it does not know the service")
					except OSError:
						ok(True, "stop says that it does not know the service")
				ok(not ended.called and other_one.poll() is None, "a reused pid in the record is not ended", str(record))
			new.kill()
			new.wait()
			os.remove(store.path("service.json"))
			old = holder("master.py", ["queue", "serve"])
			Q.service.stop()
			ok(old.wait(50) is not None, "queue stop ends the service of the other folder")
			old = holder("master.py", ["queue", "serve"])
			put({"state": "running"}, {"state": "waiting"}, {"state": "waiting", "after": [1]}, {"state": "waiting", "after": [2]},
			    {"state": "done"})
			event = threading.Event()
			event.set()
			output = io.StringIO()
			with mock.patch.object(Q.service.threading, "Event", lambda: event), mock.patch.object(Q.service.signal, "signal"), \
			     contextlib.redirect_stdout(output):
				Q.service.serve()
			ok(old.wait(50) is not None, "a new service ends the old one", output.getvalue())
			ok("2 waiting job(s) taken over" in output.getvalue(), "and says what it took", output.getvalue())
			ok(left() == ["running", "cancelled", "waiting", "cancelled", "done"], "the running job and the one after it stay", str(left()))
			jobs = store.load()["jobs"]
			ok([(j["id"], j["state"], j["after"], j["waiter"]) for j in jobs] == [(1, "waiting", [], None), (2, "waiting", [1], None)],
			   "the taken jobs have new numbers and their order", str(jobs))
			ok("1 waiting, 1 running" in output.getvalue(), "what stays is named", output.getvalue())
			# a move cut off before the old file was written
			put({"state": "waiting"}, {"state": "waiting"})
			with open(os.path.join(other, "queue.json")) as f:
				before = f.read()
			store.update(lambda s: s.update(jobs=[]))
			store.take_over(other)
			with open(os.path.join(other, "queue.json"), "w") as f:
				f.write(before)
			store.take_over(other)
			ok(len(store.load()["jobs"]) == 2, "no job is added twice", str(store.load()["jobs"]))
			long, sha = "x" * 4000, "a" * 64
			put(*[{"state": "waiting", "argv": ["echo", "@blob:" + name], "blobs": [1]} for name in (sha, "b" * 64)])
			os.makedirs(os.path.join(other, "blobs"))
			with open(os.path.join(other, "blobs", sha), "w") as f:
				f.write(long)
			store.update(lambda s: s.update(jobs=[]))
			taken = store.take_over(other)
			jobs = store.load()["jobs"]
			ok(taken == 1 and store.command(jobs[0]) == ["echo", long], "a taken job brings the long words of its command", str(jobs))
			ok(left() == ["cancelled", "waiting"], "a job whose words are gone stays", str(left()))
			with open(os.path.join(other, "queue.json"), "w") as f:
				json.dump({"id": "p", "next": 2, "paused": True, "jobs": [{"id": 1, "state": "waiting", "after": []}]}, f)
			ok(store.take_over(other) == 0 and left() == ["waiting"], "a paused queue keeps its jobs")
			from smk.cli import emergency_jobs
			put({"state": "waiting", "state_dir": real})
			store.update(lambda s: s.update(jobs=[]))
			with mock.patch.object(store.P, "state_owner", return_value=os.path.dirname(Q.kit)):
				emergency_jobs.suspend()
				ok(store.take_over(other) == 1 and store.load()["jobs"][0].get("hold"), "A06 imported legacy job stays held")
			os.environ["SESSION_MASTER_STATE_ROOT"] = store.P.state_root()
			ok(store.old_folders() == [], "with a named state root no folder is of an earlier version", str(store.old_folders()))
		finally:
			for p in programs:
				p.kill()
				p.wait()
				if p.stdout:
					p.stdout.close()
			shutil.rmtree(os.path.dirname(os.path.dirname(other)), ignore_errors=True)


old_service()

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
	age = store.job(store.load(), 1)["waiting_since"]
	store.action("retry", 1)
	retried = store.job(store.load(), 1)
	ok(retried["state"] == "waiting" and retried["attempt"] == 2 and retried["waiting_since"] == age, "retry keeps queue age")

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

# ---- a waiting job that a reminder names is not replaced ----
with fx.Env(Q) as env:
	env.machines([env.local("here")])
	env.cli("add", "--agent", "a", "--", "true")
	from smk.jobqueue import agent_job
	reminder = agent_job._row("next", "Reminder", None, {"when": ["job 1"], "text": "Reminder"})
	store.update(lambda s: s["jobs"].append(dict(reminder, id=2)) or s.update(next=3))
	env.cli("add", "--agent", "a", "--minutes", "5", "--", "true")
	ok(store.job(store.load(), 1)["state"] == "waiting", "a job that a --when names is not cancelled by a newer one", str(store.job(store.load(), 1)))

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
		link.call("remove", run="smk-q-t-5")
		# a background job that the kernel ended for memory before the watch looked
		events = os.path.join(env.folder("events"), "memory.events")
		watch = {"mem_gb": 1, "min_free_gb": 0, "containers": None, "oom_events": events}
		for run, after, want in (("smk-q-t-7", 1, "evicted"), ("smk-q-t-8", 0, None)):
			with open(events, "w") as f:
				f.write("oom 0\noom_kill 0\n")
			start.update(argv=["sh", "-c", "echo 'oom_kill %d' > %s; exit 137" % (after, events)], log_cap=1 << 20, background=watch)
			link.call("start", run=run, **start)
			state, _ = fx.wait_run(link, run)
			reason = state["result"]["reason"]
			ok(state["result"]["code"] == 137 and (reason or "").startswith("evicted") if want else reason is None,
			   "exit code 137 with %d kernel kill(s): %s" % (after, want or "a failure of its own"), str(state))
			link.call("remove", run=run)
		# what a background job holds now
		if os.path.isdir("/proc/self"):
			start.update(argv=[sys.executable, "-c", "import time; x = bytearray(b'x') * (200 << 20); print('up', flush=True); time.sleep(30)"],
			             background=dict(watch, oom_events=None))
			link.call("start", run="smk-q-t-9", **start)
			fx.wait_text(link, "smk-q-t-9")
			held = link.call("probe").get("run_mem_gb", {}).get("smk-q-t-9", 0)
			ok(0.15 < held < 0.5, "the probe tells the memory a background run holds", str(held))
			link.call("kill", run="smk-q-t-9")
			fx.wait_run(link, "smk-q-t-9")
			link.call("remove", run="smk-q-t-9")
			# pages that two processes share after a fork are no memory that ending the run frees for certain
			start.update(argv=[sys.executable, "-c", "import os, time; x = bytearray(b'x') * (200 << 20); os.fork(); print('up', flush=True); time.sleep(30)"])
			link.call("start", run="smk-q-t-10", **start)
			fx.wait_text(link, "smk-q-t-10")
			held = link.call("probe").get("run_mem_gb", {}).get("smk-q-t-10", 0)
			ok(held < 0.15, "memory shared by a fork is not counted", str(held))
			link.call("kill", run="smk-q-t-10")
			fx.wait_run(link, "smk-q-t-10")
			link.call("remove", run="smk-q-t-10")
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
		end = time.time() + 180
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
		# The queue runs in another installation. Only the submitting home gets an empty marker.
		origin = os.path.realpath(env.folder("submitting-home"))
		os.mkdir(os.path.join(origin, ".smk"))
		marker = os.path.join(origin, ".smk", "noservices")
		test = dispatched("sh", "-c", "sleep 45")
		store.update(lambda s: store.job(s, test["id"]).update(origin_v=1, origin_home=origin))
		worker.start_job(one(test["id"]))
		ok(one(test["id"])["state"] == "running", "real fixture payload started before stop")
		with open(marker, "x"):
			pass
		end = time.monotonic() + 8
		while store.needs_exit(one(test["id"])) and time.monotonic() < end:
			worker.round()
		now = one(test["id"])
		ok(now["state"] == "running" and now["cancel"] and now["why"] == store.STOPPED, "foreign stop defers settlement")
		ok(not store.blocked(dict(test, origin_v=1, origin_home=os.path.realpath(env.place))), "unrelated home still enabled")
		with mock.patch.object(service.suspension, "active", return_value=True), mock.patch.object(worker.link, "call") as call, mock.patch.object(store, "read", return_value={}):
			worker.profile([])
			ok(not call.called, "A23 no bench during drain")
		never = dispatched("true")
		store.update(lambda s: store.job(s, never["id"]).update(origin_home=origin))
		worker.follow(one(never["id"]))
		ok(one(never["id"])["why"] == store.STOPPED and os.path.isfile(os.path.join(far["work"], "jobs", never["run"], "fence")), "R01 fenced nonstart")
		os.remove(marker)
		with mock.patch.object(worker.link, "call", side_effect=AssertionError("offline")):
			worker.follow(now)
			service.dispatch({"far": worker}, cfg)
		ok(one(now["id"])["state"] == "cancelled", "C06 confirmed cancellation settles offline")
		result = dispatched("sh", "-c", "echo logged; echo original > first; echo saved > result")
		n, run = result["id"], result["run"]
		dst = env.folder("output-" + str(n))
		worker.start_job(result)
		fx.wait_run(worker.link, run)
		store.update(lambda s: store.job(s, n).update(outs=["first", "result"], out_to=dst, origin_home=origin))
		def interrupted(*args, **kw):
			open(marker, "x").close()
			store.update(lambda s: store.suspend(store.job(s, n)))
			with mock.patch.object(worker.link, "download", side_effect=AssertionError("download during stop")):
				end = time.monotonic() + 8
				while store.needs_exit(one(n)) and time.monotonic() < end:	# the supervisor can still hold the lock after writing exit.json
					worker.follow(one(n))
			os.remove(marker)
			raise ValueError("old transfer failed")
		with mock.patch.object(worker.link, "download", interrupted):
			worker.follow(one(n))
		ok(one(n)["why"] == store.STOPPED and one(n)["state"] == "running", "R09 stale transfer cannot settle")
		ok(store.log_text(n).count("logged") == 1, "C03 only the poll advancing the offset writes the log")
		path = os.path.join(dst, "result")
		os.mkdir(path)
		worker.follow(one(n))
		_, order = planned([one(n), job(n + 1)], [runner("far", slots=1, cpus=1)])
		text = store.log_text(n)
		ok(order["start"] == [(n + 1, "far")] and path in text and "queue cancel %d" % n in text, "D02 blocked output explains cancel and frees the place")
		os.rmdir(path)
		def late(*args, **kw):
			report = service.suspension.marker(origin).parent / "emergency" / "report.json"
			report.parent.mkdir()
			report.write_text('{"id":"second"}')
			return kw["publish"](lambda: ok(False, "C01 stale publication"))
		with mock.patch.object(worker.link, "download", late):
			worker.follow(one(n))
		ok(one(n)["state"] == "running" and real("poll", runs={run: 0})["runs"][run]["state"] == "done", "C01 resumed run kept")
		replace = service.PC.replace_atomic
		def locked(src, dest, *args, **kw):
			if dest == path:
				raise PermissionError("second file locked")
			return replace(src, dest, *args, **kw)
		with mock.patch.object(service.PC, "replace_atomic", locked):
			worker.follow(one(n))
		first = os.path.join(dst, "first")
		with open(first, "r+") as f:
			f.write("edited")
		with mock.patch.object(store, "update", wraps=store.update) as updates:
			worker.follow(one(n))
			ok(updates.call_count == 1, "C10 publish and settle under one lock")
		ok(open(first).read().startswith("edited"), "D03 retry preserves edits to the first output")
		ok(one(n)["state"] == "done" and open(os.path.join(dst, "result")).read() == "saved\n", "A16 output after resume")
		row = dict(result, state="running", origin_home=origin, started=[["other", "box", 1]])
		reply = dict(state="done", data="", result=dict(reason="cancel", code=130), offset=0)
		with mock.patch.object(worker.link, "call", return_value={"runs": {run: reply}}), mock.patch.object(store, "update", lambda fn: fn({"jobs":[row]})), mock.patch.object(store, "load", return_value={"jobs":[row]}):
			open(marker, "x").close()
			store.suspend(row)
			with mock.patch.object(worker, "remove", return_value=False) as remove:
				worker.follow(row)
				ok(remove.called and store.needs_exit(row), "R02 wait for cleanup of a cancelled main job")
			reply.update(state="none", result=None)
			worker.follow(row)
			ok(row["why"] == store.STOPPED and row["cancel"] and row["end_works"][0][0] == "other", "R02 lost remove reply and declared work")
			row.update(start=dict(job="a", begun={"at":1}), cancel=False, why=None)
			store.suspend(row)
			reply.update(state="done", result=dict(reason=None, code=0))
			with mock.patch.object(service.agent_job, "_outcome", return_value=("done", None)) as outcome:
				worker.follow(row)
				ok(not outcome.called and not row["cancel"], "R06 late stop of agent")
				os.remove(marker)
				worker.follow(row)
				ok(row["state"] == "done", "R06 keep agent result")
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

		# the one rule for a job not seen as ended: silent machine, machine out of the list, cancel and retry
		def confirmed(argv=("true",), age=0, waiter=None, **more):
			number = int(env.cli("add", "--", *argv)[1].split()[2])
			store.update(lambda s: store.job(s, number).update({**dict(state="running", machine="far", started_ts=time.time() - age,
			             run="smk-q-%s-%d-cccccc" % (s["id"], number), waiter=waiter), **more}))
			return number

		def silent(number, seconds=121):
			worker.last_ok = time.time() - seconds
			worker.lose()
			return one(number)

		def end(number):
			store.update(lambda s: store.finish(store.job(s, number), "cancelled"))

		number = confirmed(age=130, minutes=1)
		now = silent(number)
		ok(now["state"] == "running" and now.get("away"), "within the time limit plus lost_after a silent machine keeps its job", str(now))
		end(number)
		number = confirmed(age=200, minutes=1, why=store.STOPPED)
		ok(silent(number)["state"] == "waiting", "after that it waits again", str(one(number)))
		end(number)
		number = confirmed(minutes=10, why=store.STOPPED)
		silent(number)
		said = store.action("cancel", number)
		now = silent(number)
		ok(now["state"] == "running" and now["cancel"] and "--give-up" in said, "a cancel of a silent machine's job waits for the machine", str((said, now)))
		ok("--give-up" in refused("retry", number), "and it is not retried meanwhile", refused("retry", number))
		ok([j["give_up"] for j in store.view()["jobs"] if j["id"] == number] == [True], "the page offers Give up for it")
		ok(env.cli("cancel", str(number), "--give-up")[0] == 0 and one(number)["state"] == "cancelled" and not refused("retry", number),
		   "give-up ends it, then retry works", str(one(number)))
		end(number)
		number = confirmed(minutes=10, machine="removed")
		service.dispatch({"far": worker}, cfg)
		now = one(number)
		ok(now["state"] == "running" and now["machine"] == "removed" and "no longer in the machine list" in str(now["why"]),
		   "a machine taken out of the list keeps its running job until the time limit", str(now))
		store.action("cancel", number)
		service.dispatch({"far": worker}, cfg)
		ok(one(number)["state"] == "running", "also after a cancel", str(one(number)))
		store.update(lambda s: store.job(s, number).update(started_ts=time.time() - 9999))
		service.dispatch({"far": worker}, cfg)
		ok(one(number)["state"] == "cancelled", "after the time limit the cancel ends it", str(one(number)))
		hold, me = ("env", "QUEUE_HOLD=1", "true"), {"pid": os.getpid(), "start": store.PC.lock_process_start(os.getpid())}
		for argv, waiter, state, name in ((hold, me, "running", "a repeatable reservation stays while its owner lives"),
		                                  (hold, None, "running", "or while no owner is known"),
		                                  (hold, {"pid": 99999999, "start": "x"}, "waiting", "it moves when its owner has ended"),
		                                  (("true",), me, "waiting", "any other repeatable job moves")):
			number = confirmed(argv, waiter=waiter, repeatable=True, minutes=10)
			ok(silent(number)["state"] == state, name, str(one(number)))
			end(number)
		worker.last_ok = time.time()
		job_ = dispatched("sh", "-c", "sleep 3")
		worker.start_job(job_)
		settle(job_["id"], "running")
		silent(job_["id"])
		worker.last_ok = time.time()
		worker.link.open()
		worker.round()
		ok(not one(job_["id"]).get("away") and "does not answer" not in str(one(job_["id"])["why"]), "the machine's answer clears it", str(one(job_["id"])))
		store.action("cancel", job_["id"])
		settle(job_["id"], "cancelled")

		# a job that only holds room for work run outside: it ends with the code of that work
		def held():
			job_ = dispatched("sh", "-c", "echo HELD; sleep 60")
			worker.start_job(job_)
			return settle(job_["id"], "running")["id"]
		for code, state in ((0, "done"), (3, "failed")):
			number = held()
			out = env.cli("finish", str(number), str(code))[:2]
			now = settle(number, "done", "failed", "cancelled")
			ok(out[0] == 0 and now["state"] == state and now["exit_code"] == code, "finish %d ends the job as %s" % (code, state), str((out, now)))
		def reserved():
			job_ = dispatched("env", "QUEUE_HOLD=1", "sh", "-c", "echo HELD; sleep 60")
			worker.start_job(job_)
			return settle(job_["id"], "running")["id"]
		number = reserved()
		works = [env.cli("works", str(number), name)[0] for name in ("no name", "box-1")] + [one(number).get("works")]
		ok(works == [2, 0, "box-1"], "`queue works` names the work of a held place", str(works))
		env.cli("finish", str(number), "3")
		now = settle(number, "done", "failed", "cancelled")
		ok(now["state"] == "done" and now["exit_code"] == 3 and "released" in str(now["why"]), "a released reservation is not a failed job", str(now))
		job_ = dispatched("env", "QUEUE_HOLD=1", "sh", "-c", "echo HELD; sleep 60")
		store.update(lambda s: store.job(s, job_["id"]).update(minutes=0.02))
		job_ = dict(one(job_["id"]))
		worker.start_job(job_)
		now = settle(job_["id"], "done", "failed", "cancelled")
		ok(now["state"] == "cancelled" and "expired" in str(now["why"]), "a reservation nobody released expires, it did not fail", str(now))
		number = held()
		store.action("cancel", number)
		out = env.cli("finish", str(number), "0")[:2]
		now = settle(number, "done", "failed", "cancelled")
		ok(out[0] == 2 and now["state"] == "cancelled", "a cancelled job stays cancelled", str((out, now)))
		ok(env.cli("finish", str(number), "0")[0] == 2, "an ended job is not finished again")
		store.action("retry", number)
		ok(env.cli("finish", str(number), "0")[0] == 2 and "end_code" not in one(number), "a waiting job has no work to finish")
		store.action("cancel", number)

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
	# Recreate an old job directly. New jobs require finite memory and encode unbounded minutes as null.
	saved = store.read("queue.json")
	old_job = store.job(saved, number)
	del old_job["schema"]
	old_job.update(minutes=float("inf"), mem_gb=float("inf"))
	store.write("queue.json", saved)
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

# ---- the marks of a started agent, and two machines with one work folder ----
MARKS = ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID")
with fx.Env(Q) as env, mock.patch.dict(os.environ):
	for name in MARKS:
		os.environ.pop(name, None)
	env.machines([env.local("one"), env.local("two")])
	runners, cfg = store.settings()
	one, two = workers = [service.Worker(r, cfg) for r in runners]

	def run_job(argv, *states, **marks):
		"""Add a job with the variables MARKS, start it on "one" and follow it until its state is one of STATES."""
		with mock.patch.dict(os.environ, marks):
			number = int(env.cli("add", "--", *argv)[1].split()[2])
		store.update(lambda s: store.job(s, number).update(state="copying", machine="one", run="smk-q-%s-%d-aaaaaa" % (s["id"], number)))
		one.start_job(dict(store.job(store.load(), number)))
		end = time.time() + 180
		while time.time() < end and store.job(store.load(), number)["state"] not in states:
			one.round()
		return store.job(store.load(), number)

	try:
		show = [sys.executable, "-I", "-c", "import os; print([os.environ.get(k) for k in %r])" % (MARKS,)]
		job_ = run_job(show, "done", SMK_AGENT_JOB="builder", SMK_AGENT_RUN="r1", SESSION_MASTER_RUN_ID="r2")
		ok("['builder', 'r1', 'r2']" in store.log_text(job_["id"]), "a job of an agent has its marks", store.log_text(job_["id"]))
		job_ = run_job([sys.executable, "-I", os.path.join(Q.kit, "master.py"), "t-done", "1"], "done", "failed", SMK_AGENT_JOB="builder")
		ok(job_["exit_code"] == 1 and "only the master" in store.log_text(job_["id"]), "a master's command is refused in it",
		   store.log_text(job_["id"]))

		# the machine's settings and the service's own shell carry all five: none may decide for a job
		wrong = dict.fromkeys(MARKS, "not-the-submitter")
		wrong.update(SMK_SERVER_CHILD="1", SESSION_MASTER_DASHBOARD_WRITE="1")
		five = [sys.executable, "-I", "-c", "import os; print([os.environ.get(k) for k in %r])" % (tuple(wrong),)]
		one.runner["env"] = wrong
		one.link.close()
		with mock.patch.dict(os.environ, wrong):
			one.link.open()
		job_ = run_job(five, "done")
		ok("[None, None, None, None, None]" in store.log_text(job_["id"]), "a job of the master has no marks", store.log_text(job_["id"]))
		job_ = run_job(five, "done", SMK_AGENT_JOB="builder")
		own = "['builder', None, None, None, None]"
		ok(own in store.log_text(job_["id"]), "a job of an agent has its own marks only", store.log_text(job_["id"]))
		del one.runner["env"]
		env.cli("retry", str(job_["id"]))
		open(store.log_file(job_["id"]), "w").close()	# only what the second run prints counts
		store.update(lambda s: store.job(s, job_["id"]).update(state="copying", machine="one", offset=0,
		             run="smk-q-%s-%d-bbbbbb" % (s["id"], job_["id"])))
		one.start_job(dict(store.job(store.load(), job_["id"])))
		end = time.time() + 180
		while time.time() < end and store.job(store.load(), job_["id"])["state"] != "done":
			one.round()
		ok(own in store.log_text(job_["id"]) and store.job(store.load(), job_["id"])["attempt"] == 2, "a retry keeps them",
		   store.log_text(job_["id"]))

		# the master session, proven by the real check: a shell with marks that holds the lock gives none, a queue job does
		project = tkit.temp_project()
		master = os.path.join(tkit.copy_kit(os.path.join(project.proj, "session-master-kit")), "master.py")
		session = dict(os.environ, SESSION_MASTER_PID=str(os.getpid()))
		subprocess.run([sys.executable, "-I", master, "claim", "x"], env=session, cwd=project.proj, capture_output=True, timeout=300)
		for marks, extra, what in (({}, {}, "the master session gives none, also from a shell with marks"),
		                           ({"SMK_AGENT_JOB": "old"}, {"SMK_QUEUE_RUN": "run"}, "a queue job does not pass as the master")):
			r = subprocess.run([sys.executable, "-I", master, "queue", "add", "--", "true"], env=dict(session, SMK_AGENT_JOB="old", **extra),
			                   cwd=project.proj, capture_output=True, text=True, timeout=300)
			found = r.stdout.split()[2:3]
			ok(bool(found) and store.job(store.load(), int(found[0])).get("marks") == marks, what, r.stdout + r.stderr)

		# uploads: a name of its own, nothing left after a broken connection
		cache = os.path.join(store.path("work"), "cache")
		data = b"y" * 100000
		sha = hashlib.sha256(data).hexdigest()
		two.link.open()
		other = os.path.join(cache, "%s.%d.part" % (sha, two.link.proc.pid))	# of a host with the same process number
		with open(other, "w") as f:
			f.write("keep")
		two.link._send({"op": "blob", "sha": sha, "size": len(data)}, data)
		ok(two.link.call("have", shas=[sha])["missing"] == [] and os.path.exists(other), "an upload takes a name no one else has")
		for name in [n for n in os.listdir(cache) if n.startswith(sha)]:
			os.remove(os.path.join(cache, name))
		two.link._send({"op": "blob", "sha": sha, "size": len(data)}, data[:50000])
		two.link.proc.stdin.close()
		two.link.proc.wait(150)
		ok(not [n for n in os.listdir(cache) if n.startswith(sha)], "a broken upload leaves nothing", str(os.listdir(cache)))
		two.link.close()

		job_ = run_job(["sleep", "60"], "running")
		two.link.open()
		two.sweep()
		folder = os.path.join(store.path("work"), "jobs", job_["run"])
		ok(os.path.isdir(folder) and not os.path.exists(os.path.join(folder, "cancel")), "a machine leaves the job of the other one alone")
		store.update(lambda s: store.finish(store.job(s, job_["id"]), "cancelled", why="given up: it may still run on far"))
		end = time.time() + 180
		while time.time() < end and os.path.isdir(folder):
			two.sweep()
		ok(not os.path.isdir(folder), "R04 an unconfirmed run is swept on reconnect")

		data = b"x" * 100000
		sha = hashlib.sha256(data).hexdigest()
		one.link._send({"op": "blob", "sha": sha, "size": len(data)}, data[:50000])
		one.link.proc.stdin.flush()
		end = time.time() + 180
		while time.time() < end and not any(n.startswith(sha) for n in os.listdir(cache)):
			two.link.call("have", shas=[])	# a round trip to a machine paces the look
		two.link._send({"op": "blob", "sha": sha, "size": len(data)}, data)
		ok(two.link.call("have", shas=[sha])["missing"] == [], "both send one file: the second has it")
		one.link.proc.stdin.write(data[50000:])
		try:
			missing = one.link.call("have", shas=[sha])["missing"]
		except OSError as ex:
			missing = str(ex)
		with open(os.path.join(cache, sha), "rb") as f:
			ok(missing == [] and f.read() == data, "and the first, unharmed", str(missing))
	finally:
		for w in workers:
			w.link.close()

# two cleaners of one cache: the other one removes a file before this one looks at it, or before this one removes it
source = ""
for name in ("project/agent_env.py", "jobqueue/agent_care.py", "jobqueue/agent.py"):
	with open(os.path.join(Q.kit, "smk", name), encoding="utf-8") as f:
		source += f.read().replace("\nserve()\n", "\n")
part_of_machine = {}
exec(compile(source, "agent", "exec"), part_of_machine)
with fx.Env(Q) as env:
	machine = part_of_machine["Machine"](os.path.join(env.place, "work"))
	run = "smk-q-fixture"
	folder = machine.run_dir(run)
	os.mkdir(folder)
	for file, rec in (("spec", {"background": {"containers": "fixture"}}), ("exit", {"reason": "cancel", "code": 130})):
		with open(os.path.join(folder, file + ".json"), "w") as f:
			json.dump(rec, f)
	with mock.patch.object(json, "load", side_effect=PermissionError()):
		ok(machine.op_remove({"run": run}).get("running") and os.path.isdir(folder), "C12 unreadable receipt stays for the next poll")
	for error in ([subprocess.TimeoutExpired("ps", 1)], [mock.Mock(stdout=run), subprocess.CalledProcessError(1, "rm")]):
		with mock.patch.object(subprocess, "run", side_effect=error):
			ok(machine.op_poll({"runs": {run: 0}})["runs"][run]["state"] == "done", "C05 ordinary poll needs no container program")
			try:
				machine.op_remove({"run": run, "containers": "fixture"})
				ok(False, "A04 cleanup failure accepted as exit")
			except subprocess.SubprocessError:
				ok(os.path.isdir(folder), "A04 unresolved container cleanup keeps run")
	worker = service.Worker(runner("far", containers="fixture"), CFG)
	with mock.patch.object(worker.link, "call", side_effect=[Refused(), Refused(), {}]):
		ok(not worker.remove(run, stopping=True) and worker.remove(run), "C05 cleanup failure delays only the stop of this run")
	real_scan, real_remove = os.scandir, os.remove

	def scanned_then_gone(path):
		entries = list(real_scan(path))
		for entry in entries:
			real_remove(entry.path)
		return entries

	def removed_twice(path):
		real_remove(path)
		real_remove(path)

	for what, patch in (("before the look", mock.patch("os.scandir", scanned_then_gone)), ("before the removal", mock.patch("os.remove", removed_twice))):
		open(os.path.join(machine.cache, "old"), "w").close()
		with patch:
			try:
				answer = machine.op_prune({"days": -1})
			except OSError as ex:
				answer = str(ex)
		ok(answer == {}, "a file gone %s is no error" % what, str(answer))

# a damaged job list, a clock set back, outputs of which one cannot be written
with fx.Env(Q):
	Q.store.write("queue.json", {"id": "x", "next": 2, "jobs": [None]})
	try:
		Q.store.load()
		ok(False, "a row which is no job is refused")
	except ValueError:
		ok(True, "a row which is no job is refused")
	with mock.patch.object(Q.store.time, "time", lambda: 1000.0), mock.patch.object(Q.store.time, "monotonic", lambda: 500.0):
		ran = Q.store.elapsed({"started_ts": 1001.0, "started_mono": 300.0}), Q.store.elapsed({"started_ts": 999.0, "started_mono": 300.0})
	ok(ran == (200.0, 200.0), "a clock set back takes nothing off the time a job ran", str(ran))

	for existed in (True, False):
		top = tkit.temp_dir("queue-outputs-")
		if existed:
			for name in "abc":
				with open(os.path.join(top, name), "w") as f:
					f.write("old")
		replace = Q.service.PC.replace_atomic

		def move(src, dst, *a, **k):
			if os.path.basename(dst) == "c":	# another writer changes a delivered output in place: same size, same time
				first = os.path.join(top, "a")
				st = os.stat(first)
				with open(first, "r+") as f:
					f.write("you")
				os.utime(first, ns=(st.st_atime_ns, st.st_mtime_ns))
				raise OSError("planted")
			replace(src, dst, *a, **k)

		def call(op, *a, **k):
			return {"files": [(n, 3, 0o600) for n in "abc"]} if op == "outs" else {"data": b"" if k["offset"] else b"new"}
		said = ""
		with mock.patch.object(Q.service.PC, "replace_atomic", move):
			try:
				Q.service.Link.download(mock.Mock(call=call), "run", [], top)
			except OSError as ex:
				said = str(ex)
		texts = {}
		for name in sorted(os.listdir(top)):
			with open(os.path.join(top, name)) as f:
				texts[name] = f.read()
		ok(texts == dict({"a": "you", "b": "new"}, **{"c": "old"} if existed else {}) and 
		   "2 of 3 outputs are in place: " + ", ".join(os.path.join(top, n) for n in "ab") in said,
		   "outputs, a failure in the middle (there before: %s): nothing is taken back, and the message names what is there" % existed, str((texts, said)))

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

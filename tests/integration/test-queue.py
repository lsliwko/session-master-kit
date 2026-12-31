#!/usr/bin/env python3
"""The job queue with its service, over machines that are local folders (POSIX, stdlib only; takes about a minute): jobs run by
themselves, output and exit code reach a waiting caller, cancel, retries, --after, a machine that drops out, a restart of the
service, a second service, the post about a failed job.
Usage: python3 -I tests/integration/test-queue.py [KIT_ROOT]"""
import json
import os
import subprocess
import sys
import time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "default")]
import kit as tkit  # noqa: E402
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(HERE))
ok = tkit.ok
Q = fx.load(ROOT)
store = Q.store
MASTER = os.path.join(Q.kit, "master.py")


def queue(*args, **kw):
	return subprocess.run([sys.executable, "-I", MASTER, "queue", *args], capture_output=True, text=True, timeout=450, **kw)


def add(*args):
	r = queue("add", *args)
	ok(r.returncode == 0, "add " + " ".join(args[:6]), r.stdout + r.stderr)
	return int(r.stdout.split()[2])


def get(number):
	return store.job(store.load(), number)


def until(cond, what, seconds=30):
	end = time.time() + seconds
	while time.time() < end:
		if cond():
			return ok(True, what)
		time.sleep(0.05)
	return ok(False, what, json.dumps(store.load())[-2000:])


def state(number, *states):
	until(lambda: get(number)["state"] in states, "job %d is %s" % (number, "/".join(states)))


with fx.Env(Q) as env:
	# planted speeds: the measured ones would decide which of two equal machines a job gets
	far, near = env.remote("far", tags=["far"], slots=2, order=1, speed=1), env.local("near", tags=["near"], order=2, speed=1)
	env.machines([far, near], interval=0.2, idle_interval=0.5, lost_after=1, fresh_seconds=0, log_mb=1)
	try:
		ok(queue("start").returncode == 0, "queue start")
		second = queue("serve")
		ok(second.returncode == 3, "a second service does not run", second.stdout + second.stderr)
		tree = env.folder("tree")
		with open(os.path.join(tree, "in.txt"), "w") as f:
			f.write("from the tree\n")
		r = queue("add", "--only", "far", "--why-only", "test", "--tree", tree, "--out", "res", "--wait", "--", "sh", "-c",
		          "cat in.txt; mkdir res; echo done > res/a.txt; exit 7")
		ok(r.returncode == 7 and "from the tree" in r.stdout, "--wait passes output and exit code on", r.stdout + r.stderr)
		ok(open(os.path.join(tree, "res", "a.txt")).read() == "done\n", "--out files are back in the folder")
		ok(get(1)["state_dir"].startswith(os.environ["SESSION_MASTER_STATE_ROOT"]), "the test posts into its own state folder only",
		   get(1)["state_dir"])
		inbox = os.path.join(get(1)["state_dir"], "master-inbox.jsonl")
		posted = lambda: open(inbox).read() if os.path.exists(inbox) else ""
		ok("queue job 1" not in posted(), "a failed job with a waiting caller is not posted")
		n = add("--only", "near", "--why-only", "test", "--", "false")
		state(n, "failed")
		until(lambda: "queue job %d " % n in posted(), "a failed job nobody waits for is posted")
		marker = os.path.join(env.place, "tries")
		n = add("--only", "far", "--why-only", "test", "--retries", "2", "--", "sh", "-c", "echo x >> %s; test $(wc -l < %s) -ge 3" % (marker, marker))
		state(n, "done", "failed")
		ok(get(n)["state"] == "done" and get(n)["attempt"] == 3, "--retries runs a failed job again", str(get(n)))
		first = add("--only", "near", "--why-only", "test", "--", "sleep", "1")
		then = add("--only", "far", "--why-only", "test", "--after", str(first), "--", "true")
		state(then, "done")
		ok(get(then)["started_ts"] >= get(first)["ended_ts"], "--after starts after the end")
		# cancel
		n = add("--only", "far", "--why-only", "test", "--", "sh", "-c", "echo $$; sleep 60")
		until(lambda: "\n" in store.log_text(n), "the log arrives while the job runs")
		pid = int(store.log_text(n).split()[0])
		queue("cancel", str(n))
		state(n, "cancelled")
		ok(fx.gone(pid), "cancel ends the process on the machine")
		n = add("--only", "far", "--why-only", "test", "--", "sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!")
		state(n, "done")
		ok(fx.gone(int(store.log_text(n).split()[0])), "what a finished job left in its process group is ended")
		# restart of the service
		n = add("--only", "far", "--why-only", "test", "--", "sh", "-c", "echo start; sleep 4; echo end >> %s.end; echo end" % marker)
		until(lambda: "start" in store.log_text(n), "running")
		ok(queue("stop").returncode == 0 and not store.service_alive(), "queue stop")
		ok(queue("start").returncode == 0, "started again")
		state(n, "done")
		ok(get(n)["attempt"] == 1 and store.log_text(n).split() == ["start", "end"] and open(marker + ".end").read() == "end\n",
		   "the running job was found again, not started twice", str(get(n)))
		# a machine drops out: the job goes to another machine, the old run is ended when it comes back
		n = add("--repeatable", "--", "sh", "-c", "echo $$ >> %s.pids; sleep 8" % marker)
		until(lambda: get(n)["state"] == "running" and os.path.exists(marker + ".pids"), "running on the first machine")
		ok(get(n)["machine"] == "far", "order picks the machine")
		old = int(open(marker + ".pids").read().split()[0])
		down = os.path.join(env.place, "home-far", "down")
		open(down, "w").close()
		until(lambda: get(n)["machine"] == "near" and get(n)["state"] == "running", "lost: it runs on the other machine")
		ok(get(n)["attempt"] == 2 and get(n)["lost"] == 1, "as the next attempt", str(get(n)))
		view = store.view()
		ok([m["state"] for m in view["machines"]][0] == "offline", "the machine shows as offline", str(view["machines"][0]))
		os.remove(down)
		until(lambda: fx.gone(old, 0.1), "the run left on the machine is ended when it is back")
		state(n, "done")
		until(lambda: not os.listdir(os.path.join(far["work"], "jobs")), "no run folder is left")
	finally:
		queue("stop")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

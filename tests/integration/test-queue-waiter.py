#!/usr/bin/env python3
"""The process that waits for a job of the queue (`queue add --wait`, `queue wait`): it is small, passes on the log, ends with the job.
Usage: python3 -I tests/integration/test-queue-waiter.py [KIT_ROOT]"""
import os
import subprocess
import sys
import time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "default")]
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

if os.name == "nt":
	print("SKIP a process is not replaced on Windows: the full client waits there")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(HERE))
ok = tkit.ok
Q = fx.load(ROOT)
store = Q.store
MASTER = os.path.join(Q.kit, "master.py")


def client(*args):
	return subprocess.Popen([sys.executable, "-I", MASTER, "queue", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def shown(p):
	"""(KB, command) of process P."""
	out = subprocess.run(["ps", "-o", "rss=,command=", "-ww", "-p", str(p.pid)], capture_output=True, text=True).stdout.split(None, 1)
	return (int(out[0]), out[1]) if len(out) == 2 else (0, "")


def until(what, seconds=20):
	end = time.monotonic() + seconds
	while time.monotonic() < end:
		found = what()
		if found:
			return found
		time.sleep(0.02)
	return None


def end(number, state, code, why=None, log=b""):
	with open(store.log_file(number), "ab") as f:
		f.write(log)
	store.update(lambda s: store.job(s, number).update(state=state, exit_code=code, why=why, machine="one", started_ts=60.0, ended_ts=180.0))


with fx.Env(Q) as env:
	env.machines([env.local("one")])
	done = client("add", "--wait", "--", "true")
	line = done.stdout.readline()
	ok(line.startswith("queue job "), "the client adds its job", line or done.communicate()[1])
	first = int(line.split()[2])
	small = until(lambda: "queue_waiter.py" in shown(done)[1])
	ok(small, "the client that waits becomes the small waiter")
	owner = store.job(store.load(), first)["waiter"]
	ok(owner["pid"] == done.pid and Q.service._waiter_alive({"id": first, "waiter": owner}), "the job still knows it as its waiter")

	failed = client("wait", str(first))
	until(lambda: "queue_waiter.py" in shown(failed)[1])
	with open(store.log_file(first), "ab") as log:
		log.write(b"zero\n")
	ok(done.stdout.readline() == "zero\n", "the log is passed on while the job runs")
	size = shown(done)[0]
	ok(0 < size < 20 * 1024, "it takes less than 20 MB (%d KB)" % size)
	end(first, "failed", 7, "exit code 7", "one\ntwo ü\n".encode())
	out, err = done.communicate(timeout=100)
	ok(done.returncode == 7, "its exit code is that of the job")
	ok(out == "one\ntwo ü\n", "the whole log is passed on once")
	ok("queue job %d failed on one, exit code 7, 2.0 min (exit code 7)" % first in err, "the last line names state, machine and time")
	ok(failed.wait(100) == 7 and "two ü" in failed.stdout.read(), "`queue wait` of a second process ends the same way")

	late = client("wait", str(first))
	ok(late.wait(100) == 7, "a wait for a job that has ended returns at once")
	store.update(lambda s: store.job(s, first).update(state="waiting", ended_ts=None))
	ok(not os.path.exists(store.note_file(first)), "a job that starts again has no end note")
	stopped = client("wait", str(first))
	until(lambda: "queue_waiter.py" in shown(stopped)[1])
	ok(stopped.poll() is None, "it waits for the new run")
	end(first, "cancelled", None)
	ok(stopped.wait(100) == 130, "a cancelled job ends the wait with 130")
	end(first, "done", 0)
	store.update(lambda s: s["jobs"][0].update(ended_ts=1.0))
	store.update(lambda s: store.tidy(s, {"keep_days": 1, "keep_jobs": 0}))
	ok(not os.path.exists(store.note_file(first)), "the note goes with the log of an old job")

	# no note was written (the job is gone, or a service of another version ended it): the waiter asks for one
	gone = subprocess.run([sys.executable, "-I", "-S", os.path.join(Q.kit, "smk", "cli", "queue_waiter.py"), store.log_file(99), store.note_file(99),
	                       store.log_file(99) + ".beat-1", "0", sys.executable, "-I", MASTER, "queue", "note", "99"], capture_output=True, text=True, timeout=150)
	ok(gone.returncode == 1 and "queue job 99 is not in the queue" in gone.stderr, "a job that is gone ends the wait")
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

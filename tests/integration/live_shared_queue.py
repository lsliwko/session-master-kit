#!/usr/bin/env python3
"""Shared-machine queue with real processes (shared-queue.py; POSIX): two and three jobs on one queue folder, shortest first, the max_wait
limit, a holder killed with -9, the legacy folder lock both ways, a reservation between two runs, --wait, run with its exit code and a
stop signal, and --host through a fake ssh (the source goes over stdin, --until-pid, status-all lines).
Run via integration/run.py --only live-shared-queue"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

if os.name == "nt":
	print("SKIP shared queue processes need POSIX")
	sys.exit(0)
SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENTRY = os.path.join(tkit.kit_dir(SRC), "shared-queue.py")
T = os.path.realpath(tempfile.mkdtemp(prefix="kitsq-"))
Q = os.path.join(T, "queue")
LEGACY = os.path.join(T, "folder.lock")
FAKE = os.path.join(T, "bin")	# ssh that runs the remote command here, python3 = this interpreter
os.makedirs(FAKE)
with open(os.path.join(FAKE, "ssh"), "w") as f:
	f.write("#!/bin/sh\nwhile [ $# -gt 1 ]; do shift; done\nexec sh -c \"$1\"\n")
os.chmod(os.path.join(FAKE, "ssh"), 0o755)
os.symlink(sys.executable, os.path.join(FAKE, "python3"))
ENV = dict(os.environ, PATH=FAKE + os.pathsep + os.environ.get("PATH", ""), SESSION_MASTER_DIR=os.path.join(T, "smk"))
ok = tkit.ok
CHILDREN = []


def start(*args, folder=Q):
	"""Start `shared-queue.py --dir FOLDER ARGS` with stdin and stdout pipes."""
	p = subprocess.Popen([sys.executable, "-I", ENTRY, "--dir", folder] + list(args), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
	                     stderr=subprocess.DEVNULL, env=ENV, text=True)
	CHILDREN.append(p)
	return p


def cli(*args, folder=Q, timeout=300):
	"""Run the queue command; return its exit code and output."""
	r = subprocess.run([sys.executable, "-I", ENTRY, "--dir", folder] + list(args), stdin=subprocess.DEVNULL, capture_output=True, text=True,
	                   env=ENV, timeout=timeout)
	return r.returncode, r.stdout


def granted(p, timeout=100):
	"""The id line of a hold process (it prints the id once granted), or '' after TIMEOUT seconds."""
	import selectors
	sel = selectors.DefaultSelector()
	sel.register(p.stdout, selectors.EVENT_READ)
	ready = sel.select(timeout)
	sel.close()
	return p.stdout.readline().strip() if ready else ""


def status(folder=Q):
	"""Return the queue status as a dictionary."""
	return json.loads(cli("status", "--json", folder=folder)[1])


def wait_queued(n, folder=Q, timeout=75):
	"""Wait until N jobs are queued."""
	end = time.time() + timeout
	while time.time() < end:
		if len(status(folder)["waiting"]) >= n:
			return True
		time.sleep(0.1)
	return False


def end(p):
	"""Release a hold by closing its stdin."""
	p.stdin.close()
	p.wait(100)


def test_order():
	"""Real processes: the shortest announced job goes first."""
	a = start("hold", "first", "--minutes", "10")
	ok(granted(a), "a free queue grants at once")
	long_ = start("hold", "long", "--minutes", "60", "--owner", "job-l")
	ok(wait_queued(1), "the long job waits")
	short = start("hold", "short", "--minutes", "5")
	ok(wait_queued(2), "the short job waits")
	st = status()
	ok([w["name"] for w in st["waiting"]] == ["short", "long"] and st["holder"]["name"] == "first", "status: holder, grant order")
	code, out = cli("status")
	ok("waiting 1: short" in out and "waiting 2: long (job-l) 60 min" in out, "status lines", out)
	end(a)
	ok(granted(short), "after the release the short job goes first, though it came later")
	end(short)
	ok(granted(long_), "then the long job")
	end(long_)
	ok(status()["holder"] is None and not status()["waiting"], "the queue is empty again")


def test_max_wait():
	"""A job that waited too long goes first."""
	q = os.path.join(T, "queue-max-wait")
	h = start("hold", "h", "--minutes", "10", "--max-wait", "0.02", folder=q)	# 1.2 s
	ok(granted(h), "holder")
	long_ = start("hold", "long", "--minutes", "90", folder=q)
	ok(wait_queued(1, q), "long waits")
	time.sleep(1.5)
	short = start("hold", "short", "--minutes", "1", folder=q)
	ok(wait_queued(2, q), "short waits")
	end(h)
	ok(granted(long_), "a job past max_wait goes before a shorter one")
	end(long_)
	ok(granted(short), "then the short one")
	end(short)


def test_dead_holder_and_legacy():
	"""A dead holder and an old folder lock are handled."""
	os.mkdir(LEGACY)	# a job of an old script holds the folder lock
	with open(os.path.join(LEGACY, "owner"), "w") as f:
		f.write("oldjob pid 1 2026-12-21 10:00\n")
	a = start("hold", "a", "--minutes", "5", "--legacy", LEGACY)
	ok(wait_queued(1) and granted(a, 3) == "", "the queue waits for the folder lock of an old script")
	ok("folder lock: oldjob" in cli("status", "--legacy", LEGACY)[1], "status shows the folder lock")
	shutil.rmtree(LEGACY)
	ok(granted(a), "free folder lock: granted")
	with open(os.path.join(LEGACY, "owner")) as f:
		owner = f.read()
	ok(owner.startswith("a pid "), "owner line for the old scripts", owner)
	ok(subprocess.run(["mkdir", LEGACY], capture_output=True).returncode != 0, "old scripts (mkdir) wait for the queue holder")
	b = start("hold", "b", "--minutes", "5", "--legacy", LEGACY)
	ok(wait_queued(1), "b waits")
	os.kill(a.pid, signal.SIGKILL)
	a.wait()
	ok(granted(b), "a holder killed with -9 is dropped; the next job gets the machine")
	with open(os.path.join(LEGACY, "owner")) as f:
		ok(f.read().startswith("b pid "), "and the folder lock")
	end(b)
	ok(not os.path.exists(LEGACY), "the folder lock goes with the release")


def test_keep_and_wait():
	"""--keep holds longer jobs back until the reserved job has run; --wait limits the waiting."""
	code, _ = cli("run", "bench", "--minutes", "40", "--keep", "1", "--let-in", "5", "--", sys.executable, "-c", "raise SystemExit(3)")
	ok(code == 3, "run returns the exit code of the command")
	ok(status()["reserved"]["name"] == "bench", "--keep reserves the machine for the next run")
	big = start("hold", "big", "--minutes", "30")
	ok(wait_queued(1) and granted(big, 3) == "", "a longer job waits during the reservation")
	tiny = start("hold", "tiny", "--minutes", "3", "--wait", "10")	# with an open stdin: a closed one ends the waiting
	ok(granted(tiny), "a job within --let-in goes in")
	end(tiny)
	bench = start("hold", "bench", "--minutes", "40")
	ok(granted(bench), "the next run of the reserved job comes before the waiting one")
	code = start("hold", "late", "--minutes", "1", "--wait", "1").wait(100)
	ok(code == 75 and [w["name"] for w in status()["waiting"]] == ["big"], "--wait: exit 75, the job leaves the queue")
	end(bench)
	ok(granted(big), "then the waiting job")
	ok(cli("release", "big") == (0, "released 1\n"), "release by name from another process")
	big.wait(100)
	st = status()
	ok(big.returncode == 0 and st["holder"] is None, "the released hold ends", "exit %s, %s" % (big.returncode, st))


def test_run_stop():
	"""Stopping run ends its command and frees the queue."""
	p = subprocess.Popen([sys.executable, "-I", ENTRY, "--dir", Q, "run", "slow", "--minutes", "1", "--", "sleep", "60"], env=ENV,
	                     stderr=subprocess.DEVNULL)
	CHILDREN.append(p)
	end_t = time.time() + 90
	while time.time() < end_t and not (status()["holder"] or {}).get("name") == "slow":
		time.sleep(0.1)
	time.sleep(0.5)
	p.send_signal(signal.SIGTERM)
	p.wait(200)
	ok(status()["holder"] is None, "SIGTERM ends run, its command and the hold")


def test_until_pid_local():
	"""A hold ends with the process it follows."""
	sleeper = subprocess.Popen(["sleep", "60"])
	CHILDREN.append(sleeper)
	code, out = cli("hold", "bg", "--minutes", "3", "--until-pid", str(sleeper.pid))
	time.sleep(2.5)	# more than one look of the next caller
	h = status()["holder"]
	ok(code == 0 and h and h["name"] == "bg" and h["pid"] != os.getpid(), "local --until-pid: the background half keeps the hold", out)
	sleeper.kill()
	sleeper.wait()
	end_t = time.time() + 100
	while time.time() < end_t and status()["holder"]:
		time.sleep(0.2)
	ok(status()["holder"] is None, "and ends it with the watched process")


def test_host():
	"""hold and status work through --host."""
	sleeper = subprocess.Popen(["sleep", "60"])
	CHILDREN.append(sleeper)
	r = subprocess.run([sys.executable, "-I", ENTRY, "--host", "fake", "--dir", Q, "hold", "remote", "--minutes", "7", "--until-pid",
	                    str(sleeper.pid)], capture_output=True, text=True, env=ENV, timeout=150)
	ok(r.returncode == 0 and len(r.stdout.strip()) == 12, "--host hold --until-pid returns after the grant with the id", r.stdout)
	r = subprocess.run([sys.executable, "-I", ENTRY, "--host", "fake", "--dir", Q, "status"], capture_output=True, text=True, env=ENV,
	                   timeout=150)
	ok(r.returncode == 0 and r.stdout.startswith("holder: remote"), "--host status; the hold stays while the process runs", r.stdout)
	QM = tkit.load_path("kit_shared_queue_live", tkit.kit_path("smk/session/shared_queue.py", root=SRC))
	old = os.environ["PATH"]
	os.environ["PATH"] = ENV["PATH"]
	try:
		lines = QM.status_lines({"box": {"ssh": "fake", "dir": Q}, "off": {"ssh": "fake", "dir": "/dev/null/x"}})
	finally:
		os.environ["PATH"] = old
	ok(lines[0].startswith("shared queue box: holder: remote") and lines[1] == "shared queue off: not reachable",
	   "status-all lines over ssh", "\n".join(lines))
	sleeper.kill()
	sleeper.wait()
	end_t = time.time() + 100
	while time.time() < end_t and status()["holder"]:
		time.sleep(0.2)
	ok(status()["holder"] is None, "the hold ends with the watched process (ssh closed)")
	h = subprocess.Popen([sys.executable, "-I", ENTRY, "--host", "fake", "--dir", Q, "hold", "piped", "--minutes", "2"],
	                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, text=True)
	CHILDREN.append(h)
	ok(granted(h), "--host hold without --until-pid")
	end(h)
	end_t = time.time() + 100
	while time.time() < end_t and status()["holder"]:
		time.sleep(0.2)
	ok(status()["holder"] is None, "closing the client's stdin ends the remote hold")


try:
	for test in (test_order, test_max_wait, test_dead_holder_and_legacy, test_keep_and_wait, test_run_stop, test_until_pid_local, test_host):
		print("-- " + test.__name__, flush=True)
		test()
finally:
	for child in CHILDREN:
		if child.poll() is None:
			child.kill()
		child.wait()
	shutil.rmtree(T, ignore_errors=True)

print("shared queue live: %s" % ("all passed" if not tkit.failures() else "%d FAILED" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)

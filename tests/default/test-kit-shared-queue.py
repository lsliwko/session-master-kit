#!/usr/bin/env python3
"""Shared-machine queue tests (smk/session/shared_queue.py; in-process, no ssh, no waiting): grant order (shortest first, the max_wait
limit, a reservation between two runs with its let-in), dead holders and waiters, the legacy folder lock both ways, release by id and
name, status lines, damaged state files and the status-all lines.
Usage: python3 test-kit-shared-queue.py [KIT_PROJECT_ROOT]"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitqueue-"))
Q = tkit.load_path("kit_shared_queue", tkit.kit_path("smk/session/shared_queue.py", root=SRC))
ok = tkit.ok
NOW = 1000000.0
DEAD = subprocess.Popen([sys.executable, "-c", "pass"])
DEAD.wait()	# a pid that has ended


def entry(i, minutes, since, name=None, pid=None, now=NOW):
	"""Return a waiting job I that expects MINUTES and joined SINCE minutes ago."""
	return {"id": i, "name": name or i, "owner": "", "minutes": float(minutes), "since": now - since * 60, "pid": pid or os.getpid(),
	        "start": Q.start_time(os.getpid()) if pid is None else None, "legacy": None}


def state(*waiting, holder=None, reserved=None, max_wait=120):
	"""Return a queue state."""
	return {"holder": holder, "waiting": list(waiting), "reserved": reserved, "max_wait": max_wait}


def test_order():
	"""The shortest job goes first, within the longest allowed wait."""
	st = state(entry("long", 60, 10), entry("short", 5, 1), entry("mid", 20, 30))
	ok(Q.pick(st, NOW)["id"] == "short", "the shortest announced job goes first")
	st = state(entry("a", 5, 1), entry("b", 5, 9))
	ok(Q.pick(st, NOW)["id"] == "b", "same length: the longest waiting first")
	st = state(entry("long", 60, 130), entry("short", 5, 1), entry("older", 90, 125))
	ok(Q.pick(st, NOW)["id"] == "long", "a job past max_wait goes before shorter ones (oldest first)")
	st["max_wait"] = 200
	ok(Q.pick(st, NOW)["id"] == "short", "max_wait is the queue's setting")
	ok(Q.pick(state(), NOW) is None, "empty queue: nobody")


def test_reservation():
	"""A reservation lets only its owner and small jobs in."""
	res = {"name": "bench", "let_in": 10.0, "until": NOW + 600}
	st = state(entry("big", 30, 5), entry("tiny", 4, 1), reserved=dict(res))
	ok(Q.pick(st, NOW)["id"] == "tiny", "reservation: a job within the let-in goes in")
	Q.grant(st, st["waiting"][1])
	ok(st["reserved"]["let_in"] == 6.0 and st["holder"]["id"] == "tiny", "the let-in shrinks by the minutes of that job")
	st["holder"] = None
	ok(Q.pick(st, NOW) is None, "a longer job waits for the reserved job")
	st["waiting"].append(entry("b2", 45, 0, name="bench"))
	ok(Q.pick(st, NOW)["name"] == "bench", "the reserved job's next hold gets it")
	Q.grant(st, Q.pick(st, NOW))
	ok(st["reserved"] is None, "the reservation ends with that grant")
	st = state(entry("big", 30, 5), reserved=dict(res, until=NOW - 1))
	Q.clean(st, NOW)
	ok(st["reserved"] is None and Q.pick(st, NOW)["id"] == "big", "an expired reservation is dropped")
	st = state(entry("big", 30, 200), reserved=dict(res))
	ok(Q.pick(st, NOW)["id"] == "big", "max_wait beats a reservation")


def test_dead():
	"""A holder whose process ended is removed."""
	legacy = os.path.join(T, "dead.lock")
	h = entry("gone", 5, 3, pid=DEAD.pid)
	h["legacy"] = legacy
	ok(Q.take_legacy(legacy, h), "folder lock taken")
	st = state(entry("w-dead", 1, 1, pid=DEAD.pid), entry("w-live", 9, 1), holder=h)
	Q.clean(st, NOW)
	ok(st["holder"] is None and not os.path.exists(legacy), "a dead holder is dropped with its folder lock")
	ok([w["id"] for w in st["waiting"]] == ["w-live"], "a dead waiter is dropped")
	me = entry("me", 1, 1)
	ok(Q.alive(me), "own process is alive")
	if me["start"] is not None:
		ok(not Q.alive(dict(me, start="1")), "same pid, other start time: dead (pid reused)")
	ok(not Q.alive({"pid": "x"}) and not Q.alive({}), "entries without a pid are dead")


def test_legacy():
	"""The folder lock of older scripts is respected."""
	legacy = os.path.join(T, "sub", "folder.lock")
	os.makedirs(legacy)
	with open(os.path.join(legacy, "owner"), "w") as f:
		f.write("oldjob pid 123 2026-12-21\n")
	me = entry("q1", 5, 1)
	ok(not Q.take_legacy(legacy, me), "the queue waits for a folder lock of an old script")
	Q.drop_legacy(legacy, "q1")
	ok(os.path.isdir(legacy), "a folder lock the queue did not make stays")
	shutil.rmtree(legacy)
	ok(Q.take_legacy(legacy, me), "free folder lock: taken")
	ok(Q.legacy_owner(legacy).endswith("shared-queue q1") and Q.legacy_owner(legacy).startswith("q1 pid %d " % os.getpid()),
	   "owner line in the format of the old scripts (JOB pid PID ...)")
	try:
		os.mkdir(legacy)
		blocked = False
	except FileExistsError:
		blocked = True
	ok(blocked, "old scripts (mkdir) wait for a queue holder")
	Q.drop_legacy(legacy, "other")
	ok(os.path.isdir(legacy), "another id does not remove it")
	Q.drop_legacy(legacy, "q1")
	ok(not os.path.exists(legacy), "released with the hold")
	ok(Q.legacy_owner(legacy) is None and Q.take_legacy(None, me), "no folder lock: none, nothing to take")


def test_stale_legacy():
	"""A folder lock of an ended process is removed."""
	legacy = os.path.join(T, "stale.lock")
	host = Q.socket.gethostname()

	def take(owner, twice=True):
		"""Leave a folder lock of OWNER and try to take it, up to two times; return both results and the messages."""
		os.makedirs(legacy, exist_ok=True)
		with open(os.path.join(legacy, "owner"), "w") as f:
			f.write(owner + "\n")
		me = entry("q2", 5, 1)
		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			first = Q.take_legacy(legacy, me)
			second = Q.take_legacy(legacy, me) if twice else None
		return first, second, err.getvalue().splitlines()

	got, _, said = take("oldjob pid %d host %s 2026-12-21 20:00:00" % (DEAD.pid, host), twice=False)
	ok(got and Q.legacy_owner(legacy).startswith("q2 pid %d host " % os.getpid()), "a folder lock of a dead process of this machine is removed")
	ok(len(said) == 1 and "removed the folder lock" in said[0], "removing it is said in one line", said)
	shutil.rmtree(legacy)
	for owner, why in (("oldjob pid %d 2026-12-21 20:00:00" % DEAD.pid, "a pid without the host (it may be another computer's)"),
	                   ("oldjob pid %d host other-machine 2026-12-21" % DEAD.pid, "a dead pid of another machine"),
	                   ("oldjob pid %d host %s 2026-12-21" % (os.getpid(), host), "a live process"),
	                   ("oldjob 20:00:01", "an owner line without a pid")):
		first, second, said = take(owner)
		ok(not first and not second and os.path.isdir(legacy), "kept: " + why)
		ok(len(said) == 1 and "kept" in said[0] and owner in said[0], "kept is said once: " + why, said)
		shutil.rmtree(legacy)


def run_main(*argv):
	"""Run the command in this process; return its exit code and output."""
	out = io.StringIO()
	with contextlib.redirect_stdout(out):
		code = Q.main(list(argv))
	return code, out.getvalue()


def test_release_status():
	"""Release and status show the right jobs."""
	folder = os.path.join(T, "q")
	with Q.Locked(folder):
		st = Q.load(folder)
		now = time.time()
		st["holder"] = dict(entry("h1", 50, 20, name="bench", now=now), granted=now, owner="job-a")
		st["waiting"] = [entry("w1", 30, 5, name="gates", now=now), entry("w2", 3, 1, name="smoke", now=now)]
		Q.save(folder, st)
	code, out = run_main("--dir", folder, "status")
	lines = out.splitlines()
	ok(code == 0 and lines[0].startswith("holder: bench (job-a) 50 min"), "status: holder line", out)
	ok(len(lines) == 3 and lines[1].startswith("waiting 1: smoke") and lines[2].startswith("waiting 2: gates"),
	   "status: waiting jobs in grant order", out)
	code, out = run_main("--dir", folder, "status", "--json")
	js = json.loads(out)
	ok([w["name"] for w in js["waiting"]] == ["smoke", "gates"] and js["legacy_owner"] is None, "status --json")
	ok(run_main("--dir", folder, "release", "nobody")[0] == 1, "release of an unknown job: exit 1")
	ok(run_main("--dir", folder, "release", "gates") == (0, "released 1\n"), "release by name (a waiting job)")
	ok(run_main("--dir", folder, "release", "h1")[0] == 0 and Q.load(folder)["holder"] is None, "release by id (the holder)")
	Q.release(folder, "nobody", keep=5, let_in=2)
	ok(Q.load(folder)["reserved"] is None, "keep without a hold reserves nothing")
	with Q.Locked(folder):
		st = Q.load(folder)
		st["holder"] = dict(entry("h2", 50, 20, name="bench"), granted=time.time())
		Q.save(folder, st)
	Q.release(folder, "h2", keep=5, let_in=2)
	r = Q.load(folder)["reserved"]
	ok(r and r["name"] == "bench" and r["let_in"] == 2 and r["until"] > time.time() + 200, "release --keep reserves the machine")
	code, out = run_main("--dir", folder, "status")
	ok("reserved for bench" in out and "lets in 2 min" in out, "status shows the reservation", out)
	lines = Q.status_lines({"box": {"dir": folder}, "bad": "x", "far": {"dir": os.path.join(T, "q2")}})
	ok(len(lines) == 2 and lines[0].startswith("shared queue box: holder: none") and "waiting 1: smoke" in lines[0],
	   "status-all line of a local queue", "\n".join(lines))
	ok(lines[1] == "shared queue far: holder: none", "status-all line of an empty queue", "\n".join(lines))


def test_damaged():
	"""A damaged queue file does not stop the queue."""
	folder = os.path.join(T, "bad")
	os.makedirs(folder)
	with open(os.path.join(folder, "queue.json"), "w") as f:
		f.write("{not json")
	st = Q.load(folder)
	ok(st["holder"] is None and st["waiting"] == [] and any(n.startswith("queue.json.damaged-") for n in os.listdir(folder)),
	   "a damaged state file is kept aside, the queue starts empty")


def test_parse():
	"""The command line is parsed as documented."""
	a = Q.parse(["--host", "box", "run", "x", "--minutes", "5", "--", "sh", "-c", "true"])
	ok(a.command == ["sh", "-c", "true"] and a.host == "box" and a.minutes == 5, "run: the command after --")
	a = Q.parse(["run", "x", "--minutes", "5", "--", "tool", "--minutes", "9", "--", "y"])
	ok(a.command == ["tool", "--minutes", "9", "--", "y"] and a.minutes == 5, "run: options of the command stay the command's")
	try:
		with contextlib.redirect_stderr(io.StringIO()):
			Q.parse(["hold", "x"])
		missing = False
	except SystemExit:
		missing = True
	ok(missing, "hold without --minutes is a usage error")
	ok(isinstance(Q.parse(["status"]), argparse.Namespace), "status needs nothing")
	fork = getattr(os, "fork", None)
	if fork is not None:	# a system without fork (Windows): one clear error line
		del os.fork
		err = io.StringIO()
		try:
			with contextlib.redirect_stderr(err):
				Q.parse(["hold", "x", "--minutes", "5", "--until-pid", "1"])
			code = None
		except SystemExit as exc:
			code = exc.code
		finally:
			os.fork = fork
		ok(code == 2 and len(err.getvalue().splitlines()) == 1 and "POSIX" in err.getvalue(), "--until-pid without fork: one error line", err.getvalue())


try:
	for test in (test_order, test_reservation, test_dead, test_legacy, test_stale_legacy, test_release_status, test_damaged, test_parse):
		print("-- " + test.__name__)
		test()
finally:
	shutil.rmtree(T, ignore_errors=True)

print("shared queue: %s" % ("all passed" if not tkit.failures() else "%d FAILED" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)

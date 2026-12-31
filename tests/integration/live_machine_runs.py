#!/usr/bin/env python3
"""Machine-wide coordination tests (machine_runs.py; any OS, Python 3.12+, stdlib only): registry of live masters of two projects with
different providers, heavy-run slots, queue, stale slots, exit codes, interrupts, inbox posts, quiet runs, the command hook, the agent limit
and damaged shared files. Every shared file lies in a temp folder (SESSION_MASTER_STATE_ROOT).
Run via integration/run.py --only live-machine-runs"""
import atexit
import contextlib
import glob
import importlib.util
import io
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

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitconc-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
PC = tkit.load_path("kitmachine_platform", tkit.kit_path("platform_compat", root=SRC))

ROOT = os.path.join(T, "root")	# the state root of this test
SHARED = os.path.join(ROOT, "machine")
HEAVY = os.path.join(SHARED, "heavy.json")
MASTERS = os.path.join(SHARED, "masters.json")
LOG = os.path.join(T, "log.txt")
JOB = os.path.join(T, "job.py")	# job.py NAME SECONDS [EXIT CODE]: logs its start and its end; the file NAME.end ends it earlier
with open(JOB, "w") as f:
	f.write("import os, sys, time\n"
	        "def log(what):\n"
	        "\twith open(%r, 'a') as f:\n"
	        "\t\tf.write(what + ' ' + sys.argv[1] + '\\n')\n"
	        "log('start')\nprint('out of ' + sys.argv[1], flush=True)\nuntil = time.time() + float(sys.argv[2])\n"
	        "while time.time() < until and not os.path.exists(os.path.join(%r, sys.argv[1] + '.end')):\n\ttime.sleep(0.05)\nlog('end')\n"
	        "sys.exit(int(sys.argv[3]) if len(sys.argv) > 3 else 0)\n" % (LOG, T))
CLI = os.path.join(T, "cli.py")	# cli.py MASTER.PY ARGS: master.py without the search for an agent session above this test
with open(CLI, "w") as f:
	f.write("import importlib.util, sys\n"
	        "spec = importlib.util.spec_from_file_location('kitmachine_cli', sys.argv[1])\n"
	        "M = sys.modules['kitmachine_cli'] = importlib.util.module_from_spec(spec)\n"
	        "spec.loader.exec_module(M)\nM.detect_provider_cmd = lambda cmd: None\ndel sys.argv[1]\nM.main()\n")
CHILDREN = []


ok = tkit.ok


def start(args, **kw):
	"""Start a process that is stopped at the end of the test."""
	if os.name != "nt":	# a test started in the background inherits "ignore SIGINT": the child must see Ctrl-C as a terminal sends it
		kw.setdefault("preexec_fn", lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
	p = subprocess.Popen(args, **kw)
	CHILDREN.append(p)
	return p


def sleeper():
	"""Start a process that stands in for an agent session."""
	return start([sys.executable, "-c", "import time; time.sleep(900)"])


def until(check, seconds=60):
	"""Wait until CHECK() is true, for at most SECONDS; return its last value."""
	end = time.monotonic() + seconds
	while not check() and time.monotonic() < end:
		time.sleep(0.05)
	return check()


def load(path):
	"""Return the JSON content of PATH, {} when it is missing or just being replaced."""
	try:
		with open(path, encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return {}


def log_lines():
	"""Return the lines the jobs logged and empty the log."""
	with open(LOG) as f:
		lines = f.read().splitlines()
	open(LOG, "w").close()
	return lines


class Project:
	"""A project with its own kit copy, its own configured state folder and one master session."""

	def __init__(self, name, provider):
		"""Create the project folder NAME whose session runs under PROVIDER."""
		self.name, self.provider = name, provider
		self.path, self.state = os.path.join(T, name), os.path.join(T, "state of " + name)
		self.kit = tkit.copy_kit(os.path.join(self.path, "session-master-kit"), os.path.join(SRC, "session-master-kit"))
		self.config()
		self.session = sleeper()
		self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "CLAUDE", "MASTER_", "CODEX", "GEMINI", "CURSOR"))}
		self.env["MASTER_TEST_LOAD"] = "1"	# independent of the real load
		self.env.update(SESSION_MASTER_STATE_ROOT=ROOT, SESSION_MASTER_PROVIDER=provider, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                PYTHONIOENCODING="utf-8", SESSION_MASTER_CLAUDE_SESSIONS_DIR=os.path.join(T, "sessions"))
		for k in ("COVERAGE_PROCESS_START", "SMK_COVERAGE"):
			if os.environ.get(k):
				self.env[k] = os.environ[k]

	def config(self, **machine):
		"""Write the project configuration with the "machine" settings MACHINE."""
		with open(os.path.join(self.kit, "session-master-config.json"), "w") as f:
			json.dump({"state_dir": self.state, "machine": machine}, f)

	def args(self, *args):
		"""Return the command line of master.py with ARGS."""
		return [sys.executable, "-I", CLI, os.path.join(self.kit, "master.py")] + list(args)

	def environ(self, session=None, **extra):
		"""Return the environment of a command of the session process SESSION (default: the master session)."""
		return dict(self.env, SESSION_MASTER_PID=str((session or self.session).pid), **extra)

	def run(self, *args, **kw):
		"""Run master.py with ARGS; return (exit code, stdout, stderr). Keyword arguments: session, stdin and environment variables."""
		data = kw.pop("stdin", "")
		r = subprocess.run(self.args(*args), input=data.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.environ(**kw),
		                   cwd=self.path, timeout=900)
		return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

	def spawn(self, *args, **kw):
		"""Start master.py with ARGS in the background."""
		return start(self.args(*args), env=self.environ(**kw), cwd=self.path, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

	def job(self, name, seconds, *opts):
		"""Start a heavy run of the job NAME in the background."""
		return self.spawn("heavy", "run", *(list(opts) + ["--what", name, "--", sys.executable, JOB, name, str(seconds)]))

	def agent(self):
		"""Return the registry entry of a running agent of the master session."""
		return {"kind": "agent", "agent": "job", "pid": self.session.pid,
		        "lstart": next(e["lstart"] for e in load(MASTERS)["masters"] if e["pid"] == self.session.pid)}

	def posts(self):
		"""Return the posts in the inbox of the project and empty it."""
		path = os.path.join(self.state, "master-inbox.jsonl")
		if not os.path.exists(path):
			return []
		with open(path, encoding="utf-8") as f:
			rows = [json.loads(line) for line in f]
		os.unlink(path)
		for side in (".offset", ".top", ".cursor"):	# the given post numbers go too: without them the next post is not taken for a loss
			side = path[:-len(".jsonl")] + side if side == ".cursor" else path + side
			if os.path.exists(side):
				os.unlink(side)
		return rows


def held():
	"""Return the slots in the shared file."""
	return load(HEAVY).get("slots") or []


def queued():
	"""Return the tickets in the shared file."""
	return load(HEAVY).get("queue") or []


A, B = Project("alpha", "claude"), Project("beta", "aider")	# aider has no hooks
open(LOG, "w").close()


def test_waiting():
	"""A taken slot lets the second run wait; posts go to the other master only; --no-wait and --wait give up."""
	first = A.job("one", 120, "--minutes", "20")
	ok(until(held) and held()[0]["what"] == "one", "the first run holds the slot")
	second = B.job("two", 0)
	ok(until(queued), "the second run waits in the queue")
	code, out, _ = B.run("heavy", "list")
	ok("one (alpha, since" in out and "announced 20 min" in out and "waits 1: two (beta" in out, "heavy list shows the slot and the queue: " + out)
	code, _, err = B.run("heavy", "run", "--no-wait", "--", sys.executable, JOB, "never", "0")
	ok(code == 75 and "not free" in err and "one (alpha" in err, "--no-wait gives up with exit code 75: " + err)
	code, _, err = B.run("heavy", "run", "--wait", "0.2", "--what", "timeout", "--", sys.executable, JOB, "never", "0")
	ok(code == 75, "--wait gives up after its time")
	open(os.path.join(T, "one.end"), "w").close()
	ok(first.wait(300) == 0 and second.wait(300) == 0, "both runs end")
	ok(log_lines()[-4:] == ["start one", "end one", "start two", "end two"], "the second run starts after the end of the first")
	ok(held() == [] and queued() == [], "slot and queue are empty afterwards")
	to_a, to_b = A.posts(), B.posts()
	events = [p["text"].split(" (")[0] for p in to_a]
	ok(sorted(events[:2]) == ["heavy run waits: timeout", "heavy run waits: two"]
	   and events[2:] == ["heavy run started: two", "heavy run ended: two"]
	   and all(p["from"] == "heavy-run beta" for p in to_a), "the other master gets one post per event: %s" % to_a)
	texts = [p["text"] for p in to_b]
	ok([t.split(":")[0] for t in texts] == ["heavy run started", "heavy run ended"] and all("one" in t for t in texts), "no project gets posts about its own runs: %s" % texts)
	ok("announced 20 min" in texts[0] and "exit code 0" in texts[1] and to_b[0]["from"] == "heavy-run alpha"
	   and to_b[0]["schema"] == 1 and to_b[0]["project_id"] == "home" and {"schema", "project_id", "ts", "from", "pid", "text"} == set(to_b[0]), "inbox format: %s" % to_b[0])


def test_order():
	"""Five waiting runs start in their order, and eight at once never overlap."""
	code, out, _ = A.run("heavy", "start", "--what", "holder")
	ok(code == 0 and held()[0]["pid"] == A.session.pid and held()[0]["minutes"] == 60, "heavy start takes the slot for the session: " + out)
	code, out, err = B.run("heavy", "start", "--what", "second")
	ok(code == 75 and "holder" in err, "heavy start does not wait by default")
	runs = []
	for n in range(5):
		runs.append((A, B)[n % 2].job("q%d" % n, 0.1))
		until(lambda: len(queued()) == n + 1)
	ok([t["what"] for t in queued()] == ["q%d" % n for n in range(5)], "queue in order of arrival")
	log_lines()
	code, out, _ = B.run("heavy", "end")
	ok(code == 1 and held(), "heavy end of another project frees nothing")
	code, out, _ = A.run("heavy", "end")
	ok(code == 0 and "is free" in out, "heavy end frees the slot")
	ok([p.wait(600) for p in runs] == [0] * 5, "all five end")
	ok(log_lines() == [w + " q%d" % n for n in range(5) for w in ("start", "end")], "first come, first served")
	runs = [(A, B)[n % 2].job("c%d" % n, 0.1) for n in range(8)]
	ok([p.wait(900) for p in runs] == [0] * 8, "eight concurrent runs end")
	lines = log_lines()
	ok(len(lines) == 16 and all(a.split()[1] == b.split()[1] for a, b in zip(lines[::2], lines[1::2])), "eight concurrent runs never overlap: %s" % lines)


def test_killed():
	"""The slot of a killed runner is free when its command is gone too."""
	p = A.job("killed", 900)
	ok(until(lambda: held() and held()[0].get("cmd_pid")), "the slot names the process of the command")
	command = held()[0]["cmd_pid"]
	p.kill()
	p.wait()
	code, _, _ = B.run("heavy", "run", "--no-wait", "--", sys.executable, JOB, "never", "0")
	ok(code == 75, "a command that outlives its runner keeps the slot")
	# The orphan is no longer a direct child. Use the fixture's own completion file.
	ok(PC.names_path(PC.command_line_of(command) or "", JOB), "the orphan still runs this fixture's job")
	open(os.path.join(T, "killed.end"), "w").close()
	code, _, err = B.run("heavy", "run", "--wait", "30", "--", sys.executable, JOB, "after", "0")
	ok(code == 0, "the slot is free when the command is gone: " + err)
	waiting = A.run("heavy", "start", "--what", "hold")[0], B.job("waiter", 0)
	until(queued)
	waiting[1].kill()
	waiting[1].wait()
	ok(json.loads(A.run("heavy", "list", "--json")[1])["queue"] == [], "a killed waiting run leaves the queue")
	A.run("heavy", "end")
	code, _, _ = B.run("heavy", "run", "--wait", "30", "--", sys.executable, JOB, "next", "0")
	ok(code == 0 and queued() == [], "a killed waiting run does not block the next one")
	log_lines()


def test_interrupt():
	"""Ctrl-C and a stop request end the command and free the slot."""
	if os.name == "nt":	# no signal reaches one process there: test_inprocess covers the same code
		return
	for number, code in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
		p = A.spawn("heavy", "run", "--", "%s %s stopped 900; echo" % (sys.executable, JOB))
		until(lambda: "start stopped" in open(LOG).read() and held() and held()[0].get("cmd_pid"))
		command = held()[0]["cmd_pid"]
		# Exercise the runner's own child cleanup after its interrupt grace period.
		p.send_signal(number)
		ok(p.wait(150) == code and held() == [], "signal %d: exit code %d, slot free" % (number, code))
		ok(until(lambda: PC.process_row(command) is None, 10), "signal %d: the command is stopped" % number)
		log_lines()


def test_stale():
	"""A `start` slot without its session or over twice its time is reported and may be taken."""
	lost = sleeper()
	code, out, err = A.run("heavy", "start", "--what", "lost session", session=lost)
	ok(code == 0, "slot of a second session: " + out + err)
	lost.kill()
	lost.wait()
	ok(until(lambda: "STALE (owner gone)" in B.run("heavy", "list")[1], 10), "a slot without its session is reported as stale")
	ok(B.run("heavy", "start", "--what", "long", "--minutes", "1")[0] == 0, "and may be taken")
	ok([s["what"] for s in held()] == ["long"], "the stale slot is gone")
	data = load(HEAVY)
	data["slots"][0]["ts"] -= 90
	json.dump(data, open(HEAVY, "w"))
	ok("STALE" not in A.run("heavy", "list")[1], "a slot over its announced time is still held")
	data["slots"][0]["ts"] -= 60
	json.dump(data, open(HEAVY, "w"))
	ok("STALE (over twice its announced time)" in A.run("heavy", "list")[1], "over twice the announced time: stale")
	ok(A.run("heavy", "run", "--no-wait", "--", sys.executable, JOB, "x", "0")[0] == 0, "and may be taken by a run")
	code, out, _ = B.run("heavy", "end")
	ok(code == 1 and "no heavy slot" in out, "heavy end after the slot was taken: " + out)
	log_lines()


def test_limits():
	"""Parallel run limits and exclusive quiet runs."""
	for p in (A, B):
		p.config(max_heavy_runs=2)
	runs = [A.job("m1", 60), B.job("m2", 60)]	# ended below, so that a slow start does not matter
	ok(until(lambda: len(held()) == 2), "max_heavy_runs 2: two runs at once")
	quiet = A.job("silent", 2, "--quiet")
	until(queued)
	late = B.job("late", 0)
	until(lambda: len(queued()) == 2)
	for name in ("m1", "m2"):
		open(os.path.join(T, name + ".end"), "w").close()
	ok([p.wait(300) for p in runs + [quiet, late]] == [0] * 4, "all end")
	ok(log_lines()[-4:] == ["start silent", "end silent", "start late", "end late"], "a quiet run starts alone and nothing starts beside it")
	for p in (A, B):
		p.config()


def test_lost_queue():
	"""A waiting job survives queue loss and a dead master drops from the registry."""
	waits = B.run("claim", "beta-master"), A.run("heavy", "start", "--what", "h"), B.job("lost-place", 0)
	until(queued)
	os.unlink(HEAVY)
	ok(waits[2].wait(300) == 0, "a waiting run goes on when the file is lost")
	B.session.kill()
	B.session.wait()
	ok(until(lambda: "OTHER MASTER" not in A.run("status")[1], 10), "a dead master is ignored")
	A.run("claim", "alpha-master")
	ok([e["name"] for e in load(MASTERS)["masters"]] == ["alpha-master"], "and removed at the next claim")


try:
	# Registry contents and command handling are covered by the unit suite.
	for project, name in ((A, "alpha-master"), (B, "beta-master")):
		ok(project.run("claim", name)[0] == 0, "registered " + name)
		receipts = project.posts()
		ok(len(receipts) == 1 and receipts[0]["from"] == "master-hooks" and receipts[0]["to"] == name
		   and receipts[0]["text"].startswith("Master hooks for %s, fence #%d." % (project.provider, receipts[0]["fence"])),
		   "the claim posts only its hook receipt for %s: %s" % (name, receipts))
	for test in (test_waiting, test_order, test_killed, test_interrupt, test_stale, test_limits, test_lost_queue):
		print("-- " + test.__name__)
		test()
finally:
	for child in CHILDREN:
		if child.poll() is None:
			child.kill()
		child.wait()

print("machine runs: %s" % ("all passed" if not tkit.failures() else "%d FAILED" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)

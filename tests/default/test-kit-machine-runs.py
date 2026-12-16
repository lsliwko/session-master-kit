#!/usr/bin/env python3
"""Machine-wide coordination tests (machine_runs.py; any OS, Python 3.8+, stdlib only): registry of live masters of two projects with
different providers, heavy-run slots, queue, stale slots, exit codes, interrupts, inbox posts, quiet runs, the command hook, the agent limit
and damaged shared files. Every shared file lies in a temp folder (SESSION_MASTER_STATE_ROOT).
Usage: python3 test-kit-machine-runs.py [KIT_PROJECT_ROOT]"""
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

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitconc-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
spec = importlib.util.spec_from_file_location("kitcopy", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kitcopy.py"))
kitcopy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kitcopy)
spec = importlib.util.spec_from_file_location("kitmachine_platform", os.path.join(SRC, "session-master-kit", "platform_compat.py"))
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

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
fails = 0
CHILDREN = []


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + str(what))
	if not cond:
		fails += 1


def start(args, **kw):
	"""Start a process that is stopped at the end of the test."""
	p = subprocess.Popen(args, **kw)
	CHILDREN.append(p)
	return p


def sleeper():
	"""Start a process that stands in for an agent session."""
	return start([sys.executable, "-c", "import time; time.sleep(900)"])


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
		self.kit = kitcopy.copy_kit(os.path.join(self.path, "session-master-kit"), os.path.join(SRC, "session-master-kit"))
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
		                   cwd=self.path, timeout=180)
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
		return rows


def held():
	"""Return the slots in the shared file."""
	return load(HEAVY).get("slots") or []


def queued():
	"""Return the tickets in the shared file."""
	return load(HEAVY).get("queue") or []


A, B = Project("alpha", "claude"), Project("beta", "aider")	# aider has no hooks
open(LOG, "w").close()


def test_registry():
	"""Registry of live masters, the claim and status lines and the machine command."""
	code, out, err = A.run("claim", "alpha-master")
	ok(code == 0 and "MASTER = alpha-master" in out and "OTHER MASTER" not in out, "claim of the only master names no other: " + (err or "ok"))
	code, out, _ = A.run("status")
	ok("OTHER MASTER" not in out, "status of the only master names no other")
	entry = load(MASTERS)["masters"][0]
	ok(entry["project"] == A.path and entry["pid"] == A.session.pid and entry["lstart"] and entry["provider"] == "claude"
	   and entry["state"] == A.state and entry["project_id"].startswith("alpha-") and entry["kit"], "claim registers project, id, process, provider, kit, state")
	code, out, _ = A.run("heavy", "run", "--", sys.executable, JOB, "single", "0", "7")
	ok(code == 7 and "out of single" in out, "exit code and output of the command are passed on: %s" % code)
	ok(not A.posts() and held() == [], "no post without another live master; the slot is free again")
	code, out, _ = B.run("claim", "beta-master")
	ok("OTHER MASTER on this machine: alpha (alpha-master, pid %d, claude)" % A.session.pid in out and "heavy run" in out, "claim names the other master: " + out)
	code, out, _ = A.run("status")
	ok("OTHER MASTER on this machine: beta (beta-master" in out and out.count("OTHER MASTER") == 1, "status prints one line about the other master")
	ok(os.listdir(ROOT) == ["machine"] and not os.path.exists(os.path.join(A.state, "machine")), "configured state folders: the shared folder stays in the state root")

	os.makedirs(os.path.join(B.path, "docs"))
	with open(os.path.join(B.path, "docs", "done.md"), "w") as f:
		f.write("work\nSTATUS: DONE\n")
	gone = sleeper()
	gone.kill()
	gone.wait()
	live = B.agent()
	rows = [dict(live, agent="busy-job"), dict(live, agent="done-job", status="docs/done.md"), dict(live, agent="old-job", archived="x"),
	        dict(live, agent="lost-job", pid=gone.pid),
	        {"pid": B.session.pid, "owner": "x"}, "damaged", {"kind": "agent"}]
	with open(os.path.join(B.state, "procs.json"), "w") as f:
		json.dump(rows, f)
	code, out, _ = A.run("machine", "--json")
	view = json.loads(out)
	beta = next(e for e in view["masters"] if not e["own"])
	ok(code == 0 and len(view["masters"]) == 2 and beta["provider"] == "aider" and beta["agents"] == ["busy-job"], "machine --json lists the masters and their running agents: %s" % beta)
	code, out, _ = A.run("machine")
	ok("alpha (this project)" in out and "1 agents running: busy-job" in out and "no heavy run" in out, "machine prints both masters: " + out)
	os.unlink(os.path.join(B.state, "procs.json"))


def test_commands():
	"""Check nested heavy runs, launch failures, invalid arguments and command help."""
	inner = " ".join('"%s"' % a for a in A.args("heavy", "run", "--wait", "5", "--", sys.executable, JOB, "inner", "0", "4"))
	code, out, err = A.run("heavy", "run", "--", inner)
	ok(code == 4 and "out of inner" in out, "one argument runs in the shell; a heavy run inside a heavy run takes no second slot: %s %s" % (code, err))
	code, _, err = A.run("heavy", "run", "--", "no-such-program-here", "x")
	ok(code == 127 and held() == [], "a command that cannot start: exit code 127, slot free: " + err)
	for args in (["run"], ["run", "--minutes", "x", "--", "a"], ["start"], ["what"], ["end", "a", "b"], ["run", "--bad", "--", "a"]):
		code, _, err = A.run("heavy", *args)
		ok(code == 2 and "usage: master.py heavy" in err, "usage error: heavy " + " ".join(args))
	ok("heavy run" in A.run("help", "heavy")[1] and "machine" in A.run("help", "machine")[1], "help knows both commands")
	log_lines()


def test_hook():
	"""The command hook blocks a configured command only while another project holds the slot."""
	def decide(command):
		"""Return the reason with which the PreToolUse hook of project alpha blocks COMMAND ("" = not blocked)."""
		payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": A.path}
		code, _, err = A.run("hook", stdin=json.dumps(payload))
		return err if code == 2 else ""

	A.config(heavy_commands=["(", r"run-all-tests\b"])
	ok(not decide("./run-all-tests --fast"), "free slot: not blocked")
	B.run("heavy", "start", "--what", "bench")
	out = decide("./run-all-tests --fast")
	ok("bench (beta" in out and "heavy run -- " in out and "run-all-tests --fast" in out, "slot of another project: blocked with the form to use: " + out)
	ok(not decide("ls"), "another command is not blocked")
	ok(not decide("python3 -I session-master-kit/master.py heavy run -- './run-all-tests'"), "heavy run is not blocked")
	A.config()
	ok(not decide("./run-all-tests"), "no heavy_commands: not blocked")
	A.config(heavy_commands=["run-all-tests"])
	lock = os.path.join(B.state, "master.json")
	os.rename(lock, lock + ".away")
	ok(not decide("./run-all-tests"), "no other live master: not blocked")
	ok("OTHER MASTER" not in A.run("status")[1], "a released master is ignored")
	os.rename(lock + ".away", lock)
	B.run("heavy", "end")
	A.run("heavy", "start", "--what", "own")
	ok(not decide("./run-all-tests"), "own slot: not blocked")
	A.run("heavy", "end")
	A.config()


def test_inprocess():
	"""Agent limit of the task loop, quiet runs, interrupt without a signal and the isolated session, on the loaded modules."""
	os.environ.update(A.environ(CLAUDE_PROJECT_DIR=A.path))
	for name in ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR"):	# the test runners set a state folder
		os.environ.pop(name, None)
	s = importlib.util.spec_from_file_location("kitmachine_master", os.path.join(A.kit, "master.py"))
	M = importlib.util.module_from_spec(s)
	sys.modules["kitmachine_master"] = M
	s.loader.exec_module(M)
	M.detect_provider_cmd = lambda cmd: None
	R = M._submod("machine_runs")
	s = importlib.util.spec_from_file_location("kitmachine_loop", os.path.join(SRC, "examples", "plugins", "task_progress.py"))
	loop = importlib.util.module_from_spec(s)
	s.loader.exec_module(loop)
	ok(M.STATE == A.state and R.agent_slots(6) == (6, ""), "max_agents off: own limit")
	ok(R.agent_slots(0) == (0, ""), "max_agents off: unlimited project stays unlimited")
	with open(os.path.join(B.state, "procs.json"), "w") as f:
		json.dump([B.agent() for _ in range(3)], f)
	M.CONFIG["machine"] = {"max_agents": 5}
	ok(R.agent_slots(6)[0] == 2 and "3 agents of other projects" in R.agent_slots(6)[1], "max_agents 5 and 3 foreign agents: 2 left")
	ok(R.agent_slots(0) == R.agent_slots(6), "machine cap applies to the unlimited project too")
	ok(R.agent_slots(1) == (1, ""), "a lower own limit stays")
	M.CONFIG["machine"] = {"max_agents": 2, "max_heavy_runs": True, "heavy_commands": "x"}
	slots, note = R.agent_slots(0)
	(line,) = loop._loop_lines({"pending": [1], "stalled": []}, 0, slots, limit_note=note)
	ok(slots == 0 and "waiting T1 — machine.max_agents 2" in line and not loop._loop_blocking(line), "machine cap names the waiting task: " + line)
	ok(R.settings() == {"max_heavy_runs": 1, "max_agents": 2, "heavy_commands": []}, "invalid settings fall back to their defaults")
	M.CONFIG["machine"] = "damaged"

	class Api:
		"""Plugin API stand-in for the snapshot of the task loop."""
		state_dir, project_dir = A.state, A.path
		state_path = staticmethod(lambda name: os.path.join(A.state, name))

	loop._load_ledger_titles = lambda *a: {1: {"open": True, "title": "t", "ledger_status": ""}}
	loop._loop_quota = lambda *a: True
	lines = loop._loop_snapshot(Api, M, {"provider": "claude", "pid": A.session.pid})[1]
	ok(any("no limit: start T1" in x for x in lines), "the task loop starts agents without limits: %s" % lines)
	B.run("heavy", "start", "--quiet", "--what", "benchmark")
	lines = loop._loop_snapshot(Api, M, {"provider": "claude", "pid": A.session.pid})[1]
	ok(any("waiting T1 — quiet heavy run: benchmark (beta" in x for x in lines) and not any("free slots" in x for x in lines), "quiet run of another project: no new agents: %s" % lines)
	ok("start no new agents" in A.posts()[-1]["text"], "the post about a quiet run says so")
	B.run("heavy", "end")
	os.unlink(os.path.join(B.state, "procs.json"))

	class Interrupted:
		"""A Popen stand-in whose first wait is interrupted and which ends only when it is killed."""
		pid, waits = 0, 0

		def __init__(self, **kw):
			"""Accept the arguments of Popen."""

		def wait(self, seconds=None):
			"""Raise KeyboardInterrupt, then time out, until stop_tree was called with force."""
			self.waits += 1
			if self.waits == 1:
				raise KeyboardInterrupt
			if [True] not in stops:
				raise subprocess.TimeoutExpired("x", seconds)

	stops, popen, stop, handlers = [], subprocess.Popen, M.PC.stop_tree, M.PC.on_stop_signals
	real_start = M.proc_start_time
	R.subprocess = type("S", (), {"Popen": Interrupted, "TimeoutExpired": subprocess.TimeoutExpired})
	M.PC.stop_tree, M.PC.on_stop_signals = lambda pid, force=False: stops.append([force]), lambda handler: None
	M.proc_start_time = lambda pid: real_start(pid) if pid else ""
	with contextlib.redirect_stderr(io.StringIO()):
		code = R.cli("heavy", ["run", "--", "a", "b"])
	R.subprocess, M.PC.stop_tree, M.PC.on_stop_signals, M.proc_start_time = subprocess, stop, handlers, real_start
	ok(code == 130 and stops == [[False], [True]] and held() == [], "interrupt: the command is stopped, then killed, the slot is free: %s %s" % (code, stops))
	ok(M.PC.exit_code(3) == 3 and (os.name == "nt" or M.PC.exit_code(-9) == 137) and M.PC.exit_code(0xC000013A) == 0xC000013A - 2 ** 32, "exit codes")

	blocked = os.path.join(T, "blocked")
	open(blocked, "w").close()	# a file where the state root should be: nothing can be written
	code, out, err = A.run("heavy", "run", "--", sys.executable, JOB, "free", "0", "3", SESSION_MASTER_STATE_ROOT=blocked)
	ok(code == 3 and "not coordinated with other projects" in err, "shared folder not writable: the command runs with a warning: " + err)
	ok(A.run("claim", "alpha-master", SESSION_MASTER_STATE_ROOT=blocked)[0] == 0, "claim works without the shared folder")
	code, out, _ = A.run("heavy", "start", "--what", "x", SESSION_MASTER_STATE_ROOT=blocked)
	ok(code == 1 and "no heavy slot" in out, "heavy start without the shared folder")

	home = os.path.join(T, "home")
	os.makedirs(home)
	alone = dict(SESSION_MASTER_STATE_ROOT="", SESSION_MASTER_DIR=os.path.join(T, "isolated"), HOME=home, USERPROFILE=home)
	code, out, err = A.run("claim", "isolated", **alone)
	ok(code == 0 and not os.path.exists(os.path.join(home, ".cache", "claude-master", "machine")), "state folder set by the environment: not registered: " + err)
	code, out, err = A.run("heavy", "run", "--", sys.executable, JOB, "iso", "0", "2", **alone)
	ok(code == 2 and "not coordinated" in err, "and its heavy runs are not coordinated")
	ok("not coordinated" in A.run("machine", **alone)[1] and "not coordinated" in A.run("heavy", "start", "--what", "x", **alone)[1], "machine and heavy start say so")


def test_damaged():
	"""Damaged shared files are copied aside and replaced; a dead master leaves the registry at the next claim."""
	with open(HEAVY, "w") as f:
		f.write("{broken")
	with open(MASTERS, "w") as f:
		f.write("[1, 2]")
	ok("OTHER MASTER" not in A.run("status")[1] and "no heavy run" in A.run("heavy", "list")[1], "damaged files read as empty")
	ok(A.run("heavy", "run", "--", sys.executable, JOB, "x", "0", "5")[0] == 5 and held() == [], "a run replaces the damaged file")
	ok(A.run("claim", "alpha-master")[0] == 0 and len(load(MASTERS)["masters"]) == 1, "claim replaces the damaged registry")
	ok(glob.glob(HEAVY + ".corrupt-*") and glob.glob(MASTERS + ".corrupt-*"), "the damaged files are kept")
	json.dump({"slots": [1, {"pid": "x"}, {"pid": 1}], "queue": 5}, open(HEAVY, "w"))
	ok(A.run("heavy", "run", "--", sys.executable, JOB, "x", "0")[0] == 0, "damaged entries are dropped")
try:
	for test in (test_registry, test_commands, test_hook, test_inprocess, test_damaged):
		print("-- " + test.__name__)
		test()
finally:
	for child in CHILDREN:
		if child.poll() is None:
			child.kill()
		child.wait()

print("machine runs: %s" % ("all passed" if not fails else "%d FAILED" % fails))
sys.exit(1 if fails else 0)

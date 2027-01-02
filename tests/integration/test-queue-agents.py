#!/usr/bin/env python3
"""Agent jobs in the queue with its service (POSIX, stdlib only; no real agent runs). First a stub launcher that registers, runs and ends as
its brief says: an agent that ends well, asks, never registers, outlives its supervisor and the service, is cancelled. Then the kit's own
agent-run with a fake provider program, behind a task and a question of a real ledger.
Usage: python3 -I tests/integration/test-queue-agents.py [KIT_ROOT]"""
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "default")]
import kit as tkit  # noqa: E402
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(HERE))
ok = tkit.ok
Q = fx.load(ROOT)
store = Q.store
from smk.base import platform_compat as PC  # noqa: E402
from smk.jobqueue import agent_job, starts  # noqa: E402
from smk.session import home, inbox, master_lock, processes, running  # noqa: E402

FREE = {"enabled": True, "max": 0, "max_load": 0, "min_free_mem_pct": 0, "min_disk_gb": 0, "gap_seconds": 0, "min_quota_pct": 0}
STUB = """import fcntl, json, os, signal, subprocess, sys, time
sys.path.insert(0, %(kit)r)
from smk.base import platform_compat as PC
if "--check" in sys.argv:
	sys.exit(0)
job, brief = sys.argv[-2:]
how = open(brief).read().split()[0]
with open(os.path.join(%(place)r, "starts"), "a") as f:
	f.write(job + "\\n")
if how == "crash":
	sys.exit(3)
work = os.path.join(%(place)r, "work-" + job)
os.makedirs(work, exist_ok=True)
go = os.path.join(work, "go")
agent = subprocess.Popen([sys.executable, "-I", "-c", "import os, sys, time\\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.05)",
                          go if how == "hang" else brief], start_new_session=True)
start = lambda pid: PC.fresh_process_row(pid)["start"]

def record(**more):
	with open(%(procs)r + ".test-lock", "a") as guard:
		fcntl.flock(guard, fcntl.LOCK_EX)
		rows = json.load(open(%(procs)r)) if os.path.exists(%(procs)r) else []
		row.update(more)
		with open(%(procs)r + ".part", "w") as f:
			json.dump([r for r in rows if r["agent"] != job] + [row], f)
		os.replace(%(procs)r + ".part", %(procs)r)

row = {"kind": "agent", "agent": job, "run_id": os.environ["SMK_QUEUE_RUN_ID"], "work_dir": work, "status": os.path.join(work, "status.md"),
       "added": time.strftime("%%Y-%%m-%%d %%H:%%M:%%S"), "launcher_pid": os.getpid(), "launcher_lstart": start(os.getpid()),
       "worker_pid": agent.pid, "worker_lstart": start(agent.pid)}
signal.signal(signal.SIGTERM, lambda *a: agent.terminate())
record()
rc = agent.wait()
with open(row["status"], "w") as f:
	f.write("STATUS: DONE\\n")
with open(os.path.join(work, "report.md"), "w") as f:
	f.write("QUESTIONS: %%s\\n" %% ("which one?" if how == "ask" else "none"))
record(worker_exit=time.time(), worker_rc=rc)
sys.exit(rc and 1)
"""


def queue(*args, **kw):
	return subprocess.run([sys.executable, "-I", os.path.join(Q.kit, "master.py"), "queue", *args], capture_output=True, text=True, timeout=450, **kw)


def get(number):
	return store.job(store.load(), number)


def until(cond, what, seconds=40):
	end = time.time() + seconds
	while time.time() < end:
		if cond():
			return ok(True, what)
		time.sleep(0.05)
	return ok(False, what, json.dumps(store.read("agents.json")) + store.log_text(1)[-500:] + json.dumps(store.load())[-2500:])


def state(number, *states):
	until(lambda: get(number)["state"] in states, "job %d is %s" % (number, "/".join(states)))


def entry(job):
	return next((e for e in running.read_procs() if e.get("agent") == job), None)


def posts():
	return [p["text"] for p in inbox.read_inbox(wait=5)[0]]


os.makedirs(home.STATE, exist_ok=True)
with fx.Env(Q) as env, mock.patch.object(processes, "session_pid", lambda *a: os.getpid()):
	path = lambda *parts: os.path.join(env.place, *parts)
	with open(path("stub.py"), "w") as f:
		f.write(STUB % {"kit": Q.kit, "place": env.place, "procs": running.PROCS})
	with open(os.path.join(env.folder("bin"), "claude"), "w") as f:	# a provider that is not installed starts nothing
		f.write("#!/bin/sh\nexit 1\n")
	os.chmod(f.name, 0o755)
	os.environ["PATH"] = os.path.dirname(f.name) + os.pathsep + os.environ["PATH"]
	with open(os.environ["SMK_QUEUE_SETTINGS"], "w") as f:
		json.dump({"machine": {"runners": [env.local("near")], "queue": {"interval": 0.2, "idle_interval": 0.5},
		                       "agents": dict(FREE, launchers={"claude": [sys.executable, "-I", path("stub.py")]})}}, f)
	with open(master_lock.LOCK, "w") as f:
		json.dump({"pid": os.getpid(), "lstart": processes.proc_row(os.getpid())["start"], "fence_token": 5, "provider": "claude", "name": "m"}, f)

	def agent(job, how, *more):
		with open(path(job + ".md"), "w") as f:
			f.write(how + "\n")
		code, out = env.cli("agent", job, path(job + ".md"), "--task", "1", "--provider", "claude", *more)
		ok(code == 0, "hand in %s" % job, out)
		return int(out.split("queue job ")[1].split()[0])

	started = lambda job: open(path("starts")).read().split().count(job)
	try:
		ok(queue("start").returncode == 0, "queue start")
		late = agent("late", "well", "--when", "agent first")
		first = agent("first", "well")
		state(late, "done", "failed")
		ok(get(first)["state"] == get(late)["state"] == "done" and open(path("starts")).read().split() == ["first", "late"], "an agent starts after the one it waits for",
		   str((get(first), get(late))))
		asks = agent("asks", "ask")
		behind = agent("behind", "well", "--when", "job %d" % asks)
		crash = agent("crash", "crash")
		remind = env.cli("next", "Look at asks", "--when", "file " + path("late.md"))[1]
		state(asks, "failed")
		state(crash, "failed")
		ok("start not confirmed" in get(crash)["why"] and "exit code 3" in get(crash)["why"], "a launcher that ends before the agent is registered", str(get(crash)["why"]))
		until(lambda: len(posts()) == 4, "the master is told of each once")
		ok(sum("Look at asks" in t for t in posts()) == 1 and sum("(agent crash) failed" in t for t in posts()) == 1 and
		   sum("(agent asks) failed" in t for t in posts()) == 1 and sum("job %d (agent behind) does not start" % behind in t for t in posts()) == 1, "with these texts", str(posts()))
		ok(get(behind)["state"] == "waiting", "the follower of an asking agent waits")
		env.cli("cancel", str(behind))
		# the supervisor is ended, the service starts again: the agent lives on and is not started twice
		hang = agent("hang", "hang")
		until(lambda: entry("hang"), "the agent is registered")
		row = entry("hang")
		supervisor = processes.proc_row(row["launcher_pid"])["ppid"]
		os.kill(supervisor, signal.SIGKILL)
		until(lambda: fx.gone(supervisor, 0.1), "its supervisor is gone")
		ok(queue("stop").returncode == 0 and queue("start").returncode == 0, "the service starts again")	# its first look sweeps
		after = agent("after", "well")
		state(after, "done")
		ok(get(hang)["state"] == "running" and PC.pid_alive(row["worker_pid"]) and PC.pid_alive(row["launcher_pid"]) and started("hang") == 1,
		   "the agent goes on, its row says running", str(get(hang)))
		open(path("work-hang", "go"), "w").close()
		state(hang, "done", "failed")
		ok(get(hang)["state"] == "done" and started("hang") == 1, "and its end is seen", str(get(hang)))
		# cancel, with and without its supervisor
		for job, kill in (("stop1", False), ("stop2", True)):
			n = agent(job, "hang")
			until(lambda: entry(job), "running")
			row = entry(job)
			if kill:
				os.kill(processes.proc_row(row["launcher_pid"])["ppid"], signal.SIGKILL)
			env.cli("cancel", str(n))
			state(n, "cancelled")
			ok(fx.gone(row["worker_pid"]) and fx.gone(row["launcher_pid"]), "a cancel ends the agent, supervisor %s" % ("gone" if kill else "there"))
	finally:
		queue("stop")

# ---- the kit's own launcher, a fake provider program and a real ledger ----
FAKE = r'''#!%s
import os, pathlib, sys
if "-o" not in sys.argv:
	sys.exit(1)
work = pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).parent
print("OpenAI Codex v0.0.0\n--------\nmodel: actual-model\nreasoning effort: high\nsession id: 12ab3456-1234-4567-89ab-0123456789ab\n--------\nuser", flush=True)
sys.stdin.read()
with open("docs/agent-status/real.md", "a") as f:
	f.write("2026-01-01 10:00 done\nSTATUS: DONE\n")
(work / "report.md").write_text("QUESTIONS: none\n")
pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).write_text("QUESTIONS: none\n")
''' % sys.executable
with fx.Env(Q) as env:
	root = env.folder("project")
	kit, folder = os.path.join(root, "session-master-kit"), env.folder("bin")
	tkit.copy_kit(kit, Q.kit, skip=(".state", "plugins", "session-master*.json", "__pycache__"))
	with open(os.path.join(folder, "codex"), "w") as f:
		f.write(FAKE)
	os.chmod(os.path.join(folder, "codex"), 0o755)
	with open(os.path.join(kit, "session-master-config.json"), "w") as f:
		json.dump({"task_loop": {"wake_batch_seconds": 0}, "machine": {"queue": {"interval": 0.2}, "agents": FREE}}, f)
	real = {k: v for k, v in os.environ.items() if k not in ("SMK_QUEUE_SETTINGS", "SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID")}
	real.update(SESSION_MASTER_PROJECT_DIR=root, SESSION_MASTER_DIR=env.folder("state"), MASTER_NO_PLUGINS="1", SESSION_MASTER_SERVER="off",
	            SESSION_MASTER_RAG_DIR=env.folder("index"), PATH=folder + os.pathsep + os.environ["PATH"], CLAUDE_SESSION_PID=str(os.getpid()), SESSION_MASTER_PROVIDER="gpt")

	def master(*args):
		r = subprocess.run([sys.executable, "-I", os.path.join(kit, "master.py"), *args], cwd=root, env=real, capture_output=True, text=True, timeout=450)
		ok(r.returncode == 0, "master.py " + " ".join(args[:3]), r.stdout + r.stderr)
		return r.stdout

	with open(os.path.join(root, "real.md"), "w") as f:
		f.write("Status file: docs/agent-status/real.md\nDo it.\n")
	try:
		master("claim", "boss")
		master("t-add", "--title", "work", "the work")
		master("t-add", "--title", "before", "the work before")
		master("q-add", "--title", "which", "Which one?\n(a) This.\n(b) That.")
		master("agent-add", "--from", "boss", "real", "work", "--status", "docs/agent-status/real.md")
		master("queue", "start")
		master("queue", "agent", "real", os.path.join(root, "real.md"), "--task", "1", "--provider", "gpt", "--kind", "code", "--when", "T2, Q1=a")
		until(lambda: "waits for T2; waits for your answer to Q1" in master("queue", "status", "--agents"), "it waits for the task and the answer")
		master("t-done", "2", "--note", "done")
		master("q-answer", "1", "--prompt", get(1)["start"]["_pins"]["Q1=a"], "--chosen", "a", "--", "This.")
		state(1, "done", "failed")
		ok(get(1)["state"] == "done", "the kit's own launcher ran and ended well", str(get(1)) + store.log_text(1))
		rows = json.load(open(os.path.join(real["SESSION_MASTER_DIR"], "procs.json")))
		lock = json.load(open(os.path.join(real["SESSION_MASTER_DIR"], "master.json")))
		ok(rows[-1].get("detached") and rows[-1].get("owner") == "boss" and rows[-1].get("pid") == lock["pid"] and rows[-1]["tasks"] == [1], "as a detached run of the master", str(rows[-1]))
		records = {}
		for found in pathlib.Path(root).rglob("ledger.jsonl"):
			for line in found.read_text().splitlines():
				records.update({k: v for k, v in json.loads(line)["put"].items() if k.startswith("R:") and "/" not in k})
		ok(["time" in v for v in records.values() if v["agent"] == "real"] == [True], "a registration before the queued start: one run record", str(records))
	finally:
		master("queue", "stop")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

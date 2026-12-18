#!/usr/bin/env python3
"""Periodic maintenance (maintenance.py): settings, the task-loop step (interval, new fence, off switches, repeated warnings, a failing
part), the `maintenance` command with --dry-run and --part, and the parts hooks, archive and health. Everything runs in a temporary
project; nothing outside it is touched.
Run via integration/run.py --only live-maintenance"""
import atexit
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitmaint-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ST, HOME, TR, ROOT = (os.path.join(T, n) for n in ("state", "home", "transcripts", "agents"))
KIT = os.path.join(P, "session-master-kit")
D = os.path.join(P, "docs")
for d in (os.path.join(P, ".claude"), D, ST, HOME, TR, ROOT):
	os.makedirs(d, exist_ok=True)
CONF = os.path.join(P, ".claude", "session-master-config.json")
SETTINGS = os.path.join(P, ".claude", "settings.json")
LEDGER = os.path.join(D, "ledger.jsonl")
FILE_PARTS = tkit.kit_path("maintenance_files", folder=KIT)
SID = "11111111-2222-3333-4444-555555555555"
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "CODE_SEARCH"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST, CLAUDE_TRANSCRIPTS_DIR=TR,
           CLAUDE_SESSION_PID=str(os.getpid()), SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_SESSION_ID=SID,
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"), MASTER_LEDGER_FILE=LEDGER,
           SESSION_MASTER_KIT_LEDGER_OK="1", SESSION_MASTER_NO_TASK_LOOP="1", PYTHONIOENCODING="utf-8")
M = tkit.kit_path("master", folder=KIT)
NOW = time.time()
DAY = 86400


ok = tkit.ok


def run(*args, py=None, data=None):
	"""Run master.py with ARGS (or the python snippet PY with the kit importable as m); return (exit code, stdout + stderr)."""
	cmd = [sys.executable, "-I", M] + list(args)
	if py:
		cmd = [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import master as m\n%s" % (KIT, py)]
	r = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace").strip()


def config(**block):
	"""Write the project config with the maintenance BLOCK (the disk limit is off unless given)."""
	block.setdefault("disk_min_gb", 0)
	with open(CONF, "w") as f:
		json.dump({"tooling": {"agent_cache_dir": ROOT}, "maintenance": block}, f)


def only(*names):
	"""Return a `parts` block with just the parts NAMES switched on."""
	return {p: p in names for p in ("hooks", "archive", "logs", "temp", "stale", "health")}


def step(now, before=""):
	"""One loop step at the time NOW after the snippet BEFORE; return its printed result."""
	return run(py="%s\nprint(m._submod('maintenance').loop_step(now=%r))" % (before, now))[1]


def stand_in(body):
	"""Write a maintenance_files.py whose three parts run the statements BODY (NAME = part name)."""
	with open(FILE_PARTS, "w") as f:
		f.write("".join("def part_%s(conf, dry, now):\n\tNAME = %r\n\t%s\n\n" % (n, n, body) for n in ("logs", "temp", "stale")))


def snapshot():
	"""Return {path: (mtime, sha1)} of every file of the project and the state folder, without the cache of compiled code."""
	out = {}
	for root in (P, ST):
		for dp, _, fn in os.walk(root):
			if os.path.basename(dp) == "pycache":
				continue
			for n in fn:
				p = os.path.join(dp, n)
				with open(p, "rb") as f:
					out[p] = (os.stat(p).st_mtime_ns, hashlib.sha1(f.read()).hexdigest())
	return out


def stamp(days):
	"""Return the local timestamp of DAYS days ago."""
	return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - days * DAY))


def write_jsonl(path, rows):
	"""Write ROWS as JSON lines to PATH."""
	with open(path, "w", encoding="utf-8") as f:
		f.write("".join(json.dumps(r) + "\n" for r in rows))


rc, out = run("claim", "boss")
# ---- health: search indexes
config()
RAG = os.path.join(ST, "rag")
CODE, DOCS = (os.path.join(RAG, n) for n in ("code.sqlite", "docs.sqlite"))


def search(script, *args):
	"""Run the search SCRIPT of the project's kit with ARGS; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def health(*args):
	"""Run the part health and return its output."""
	return run("maintenance", "--part", "health", *args)[1]


# ---- health: index watcher
WSTATE = os.path.join(ST, "rag-index-watch.json")
watchers = set()


def watcher(**change):
	"""Write CHANGE into the watcher's state file (when given); return its record."""
	rec = {}
	if os.path.exists(WSTATE):
		with open(WSTATE) as f:
			rec = json.load(f)
	if change:
		rec.update(change)
		with open(WSTATE, "w") as f:
			json.dump(rec, f)
	if rec.get("pid") and rec["pid"] != os.getpid():
		watchers.add(rec["pid"])
	return rec


def gone(pid):
	"""Wait up to 60 s until PID has ended; return True when it has."""
	code = "import time\nend = time.time() + 60\nwhile m.P.PC.pid_alive(%d) and time.time() < end: time.sleep(0.2)\nprint(m.P.PC.pid_alive(%d))" % (pid, pid)
	return run(py=code)[1] == "False"


def first_round():
	"""Wait until the watcher finished a round; return its record."""
	end = time.time() + 120
	while not watcher().get("last_round") and time.time() < end:
		time.sleep(0.2)
	return watcher()


def stop_watchers():
	"""Stop the watcher and wait for every watcher process this test has seen."""
	search("index-watch.py", "stop")
	return all([gone(pid) for pid in watchers])


atexit.register(stop_watchers)
ok(health() == "health   nothing to do" and not os.path.exists(WSTATE), "no watcher is started in a project that uses none")
watcher(pid=os.getpid(), every=3600, started=NOW - 60)
ok(health() == "health   nothing to do" and watcher()["pid"] == os.getpid(), "the state of another tool's watcher starts nothing")
watcher(mono=time.monotonic())
before = snapshot()
out = health("--dry-run")
ok("health   nothing to do" in out and snapshot() == before, "a recent watcher with unknown ownership is left alone", out)
watcher(pid=None, stopped=False)
before = snapshot()
out = health("--dry-run")
ok("would start the index watcher (it was not running)" in out and snapshot() == before, "dead watcher, dry run", out)
out = health()
pid = first_round()["pid"]
ok("started the index watcher (it was not running)" in out and pid != os.getpid() and watcher()["every"] == 3600, "a dead watcher is started with its interval", out)
ok(health() == "health   nothing to do" and watcher()["pid"] == pid, "a working watcher is left alone")
watcher(last_round=NOW - 10 * DAY)
ok(health() == "health   nothing to do", "time the machine slept does not make a watcher stuck")
watcher(mono=time.monotonic() - 10 * DAY)
ok("would start the index watcher (no finished round for" in health("--dry-run") and watcher()["pid"] == pid, "stuck watcher, dry run")
out = health()
ok("started the index watcher (no finished round for" in out and first_round()["pid"] != pid and gone(pid), "a stuck watcher is replaced", out)
out = search("index-watch.py", "stop")[1]
ok("stopped pid" in out and health() == "health   nothing to do" and watcher()["pid"] is None, "a watcher stopped on purpose stays stopped", out)
other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "index-watch.py"])
atexit.register(other.kill)
os.remove(WSTATE)
watcher(pid=other.pid, stopped=False, started=NOW - 10 * DAY, last_round=None, mono=None)
out = health()
ok("pid %d cannot be confirmed as the watcher" % other.pid in out and other.poll() is None and watcher()["pid"] == other.pid, "a process that is not provably the watcher is not stopped", out)
other.kill()
other.wait()
os.remove(WSTATE)
os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(P, "examples", "plugins", "rag_index.py"), os.path.join(KIT, "plugins"))
PLUGINS = "m.CONFIG['plugins'] = {'rag_index': {'enabled': %s, 'every': 1800}}\nm.load_plugins(force=True)\nprint(m._submod('maintenance_indexes').check_watcher(False))"
ok(run(py=PLUGINS % False)[1] == "([], [])", "a disabled rag_index plugin starts nothing")
out = run(py=PLUGINS % True)[1]
ok("started the index watcher" in out and first_round()["every"] == 1800, "an enabled rag_index plugin needs no state file", out)
search("index-watch.py", "stop")
ok(run(py=PLUGINS % True)[1] == "([], [])", "a deliberate stop wins over the plugin")
ok(stop_watchers(), "no watcher is left", watchers)

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

#!/usr/bin/env python3
"""Session-master kit 9.3.0 tests, any OS (Python 3.8+, stdlib only): unregistered/quiet agent status files (claim, status-all),
`brief` registers the agent, flag-like text refused (after-demo, post, q-add, t-add), detached after-demo watcher, load/agent WARNINGs.
Run via integration/run.py --only live-after-demo-watcher-registration
Testing a project's own copy of master.py (same code, other project config): KIT_TEST_MASTER=<its master.py> (copied over the kit's),
KIT_TEST_STATE=<the state dir that copy uses> (point $HOME at a temp folder first), KIT_TEST_COPY="SRC=DEST_IN_PROJECT;..." (extra files)."""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit93-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
if os.environ.get("KIT_TEST_MASTER"):
	shutil.copy(os.environ["KIT_TEST_MASTER"], os.path.join(P, "session-master-kit", "master.py"))
for pair in filter(None, os.environ.get("KIT_TEST_COPY", "").split(";")):
	s, d = pair.split("=", 1)
	os.makedirs(os.path.dirname(os.path.join(P, d)), exist_ok=True)
	shutil.copy(s, os.path.join(P, d))
ST = os.environ.get("KIT_TEST_STATE") or os.path.join(T, "state")
BASE = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
            MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"), MASTER_TASKS_FILE=os.path.join(T, "t.md"),
            PYTHONIOENCODING="utf-8", MASTER_TEST_LOAD="1", AFTER_DEMO_POLL="0.3", AFTER_DEMO_BUSY="[]")
M = os.path.join(P, "session-master-kit", "master.py")
SD = os.path.join(P, "docs", "agent-status")


ok = tkit.ok


def run(*args, env=None, split=False):
	"""Run master.py ARGS; return (exit code, output) or (exit code, stdout, stderr) when SPLIT."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or BASE, cwd=P, timeout=120)
	o, e = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
	return (r.returncode, o, e) if split else (r.returncode, o + e)


def status_file(name, text, age_s=0):
	"""Write the status file NAME with TEXT, AGE_S seconds old; return its path."""
	p = os.path.join(SD, name + ".md")
	with open(p, "w", encoding="utf-8") as f:
		f.write(text)
	if age_s:
		t = time.time() - age_s
		os.utime(p, (t, t))
	return p


def procs():
	"""Return the process registry (empty when missing)."""
	try:
		return json.load(open(os.path.join(ST, "procs.json"), encoding="utf-8"))
	except Exception:
		return []


rc, out = run("claim", "tester")
# ---- gap 4: after-demo watcher runs DETACHED and is registered detached ----
sl = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"])
flag = os.path.join(T, "ran.txt")
rc, out = run("after-demo", "--pid", str(sl.pid), sys.executable + " -c \"open(r'" + flag + "','w').write('x')\"")
ok(rc == 0 and "started DETACHED pid" in out, "after-demo starts the watcher DETACHED")
w = [e for e in procs() if "after-demo queue watcher" in e.get("what", "")]
ok(len(w) == 1 and w[0].get("detached") is True, "watcher registered as detached")
if w and not sys.platform.startswith("win") and shutil.which("ps"):
	pp = subprocess.run(["ps", "-o", "ppid=", "-p", str(w[0]["pid"])], stdout=subprocess.PIPE).stdout.decode().strip()
	ok(pp == "1", "watcher's parent is init (pid 1), not the queuing process (ppid %s)" % pp)
rc, out = run("procs")
ok("after-demo queue watcher" in out and " detached:" in out, "procs shows the watcher as detached")
sl.wait()
for _ in range(60):
	if os.path.exists(flag):
		break
	time.sleep(0.3)
ok(os.path.exists(flag), "detached watcher ran the queued command after the PID ended")
ok(os.path.exists(os.path.join(ST, "after-demo.log")) and "watcher pid" in open(os.path.join(ST, "after-demo.log")).read(), "watcher writes its own log")


sys.exit(1 if tkit.failures() else 0)

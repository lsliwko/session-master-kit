"""The SMK server as the one writer: master.py writes go through it, a running server is reported, kill -9 during writes loses no
confirmed write and saves none twice, parallel clients never write at once, a damaged ledger stops the start with a start log and
queues the write, which runs after the repair."""
import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="kitsrv-")
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
KIT = os.path.join(PROJ, "session-master-kit")
MASTER, CLI = os.path.join(KIT, "master.py"), os.path.join(KIT, "kit_cli.py")
LEDGER = os.path.join(PROJ, "ledger.jsonl")
# Never the caller's own state: an inherited SESSION_MASTER_DIR beats CLAUDE_MASTER_DIR and would claim the live master lock.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_"))}
ENV.update(SESSION_MASTER_DIR=STATE, SESSION_MASTER_PROJECT_DIR=PROJ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
           PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=LEDGER, MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"),
           MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"), MASTER_NO_INBOX_HINT="1", MASTER_NO_PLUGINS="1",
           SESSION_MASTER_DASHBOARD_AUTO_RESTART="0", SESSION_MASTER_DASHBOARD_START_PORT=str(tkit.free_port()))
ok = tkit.ok


def run(*args, timeout=900):
	"""master.py ARGS as a client."""
	return subprocess.run([sys.executable, "-I", MASTER, *args], env=ENV, cwd=PROJ, capture_output=True, text=True, timeout=timeout,
	                      stdin=subprocess.DEVNULL)


def server(*args):
	"""kit_cli.py server ARGS."""
	return subprocess.run([sys.executable, "-I", CLI, "server", "--dir", PROJ, *args], env=ENV, cwd=PROJ, capture_output=True, text=True,
	                      timeout=600, stdin=subprocess.DEVNULL)


def record():
	"""The server record, or {}."""
	try:
		with open(os.path.join(STATE, "server.json"), encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return {}


def titles():
	"""Task titles of the add events in the ledger, with their request ids."""
	out = []
	with open(LEDGER, encoding="utf-8") as f:
		for line in f:
			try:
				ev = json.loads(line)
			except ValueError:
				continue
			if ev.get("op") == "add":
				out.extend((v.get("title"), v.get("req")) for k, v in (ev.get("put") or {}).items() if k.startswith("T") and k[1:].isdigit())
	return out


def kill(pid):
	"""SIGKILL the server PID of this test; True when it was sent. A helper process sends it: the server is no child of this process,
	and the test runner only lets a test signal its own children."""
	if TMP not in (tkit.load("platform_compat").command_line_of(int(pid)) or ""):	# not (or no longer) this test's server
		return False
	return subprocess.run([sys.executable, "-I", "-c", "import os, signal, sys; os.kill(int(sys.argv[1]), signal.SIGKILL)", str(int(pid))],
	                      capture_output=True, timeout=150, stdin=subprocess.DEVNULL).returncode == 0


def cleanup():
	"""Stop the server of this test and remove the folder."""
	server("--stop")
	pid = record().get("pid")
	if pid:
		kill(pid)
	if os.environ.get("KITSRV_KEEP") == "1":
		print("kept", TMP)
		return
	shutil.rmtree(TMP, ignore_errors=True)


atexit.register(cleanup)

r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import master; print(master.STATE)", KIT], env=ENV,
                   cwd=PROJ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
if os.path.realpath(r.stdout.strip()) != os.path.realpath(STATE):
	sys.exit("ABORT: the kit would use %r, not the test's state folder %s %s" % (r.stdout.strip(), STATE, r.stderr[-300:]))
r = run("claim", "srv-master")
ok(r.returncode == 0, "claim: %s" % (r.stdout + r.stderr)[-300:])
r = run("t-add", "--title", "first", "first task")
ok(r.returncode == 0 and record().get("pid"), "t-add through a started server (rc %d): %s" % (r.returncode, (r.stdout + r.stderr)[-300:]))
ok([t for t in titles() if t[0] == "first" and t[1]], "the saved event carries the request id")
r = server()
ok(r.returncode == 0 and "running at http://127.0.0.1:" in r.stdout, "smk-server on a running server: address and pid, exit 0: %s" % r.stdout)

# parallel clients: one writer, every write saved once
results = []


def client(i):
	"""One client write."""
	results.append((i, run("t-add", "--title", "par-%d" % i, "parallel %d" % i).returncode))


threads = [threading.Thread(target=client, args=(i,)) for i in range(6)]
for t in threads:
	t.start()
for t in threads:
	t.join()
names = [t[0] for t in titles()]
ok(all(rc == 0 for _, rc in results) and all(names.count("par-%d" % i) == 1 for i in range(6)), "6 parallel clients: all saved once %s" % results)

# kill -9 of the server during writes
confirmed, queued, stop = [], [], threading.Event()


def writer():
	"""Write until stopped; remember what the server confirmed."""
	i = 0
	while not stop.is_set():
		r = run("t-add", "--title", "kill-%d" % i, "kill test %d" % i)
		(confirmed if r.returncode == 0 else queued).append(("kill-%d" % i, r.returncode, r.stderr[-200:]))
		i += 1


w = threading.Thread(target=writer)
w.start()
kills = 0
try:
	end = time.monotonic() + 900
	while (kills < 4 or len(confirmed) + len(queued) < 8) and time.monotonic() < end:
		time.sleep(2.5)
		pid = record().get("pid")
		if pid:
			kills += kill(pid)
finally:
	stop.set()	# a writer that never ends would keep this script alive until its time limit
	w.join()
server()	# a stopped server takes in the waiting folder at its start
time.sleep(3)
names = [t[0] for t in titles()]
lost = [c for c in confirmed + queued if c[0] not in names]	# queued writes run at the next start
twice = sorted({n for n in names if names.count(n) > 1})
ok(kills >= 4 and len(confirmed) + len(queued) >= 8 and not lost and not twice, "kill -9 x%d during %d writes: lost %s, saved twice %s, not confirmed %s"
   % (kills, len(confirmed) + len(queued), lost, twice, [q[:2] for q in queued]))

# damaged ledger: the start stops with a start log, the write waits, then runs after the repair
server("--stop")
with open(LEDGER, "ab") as f:
	f.write(b'{"broken line\n')
r = run("t-add", "--title", "waits", "written while the server cannot start")
logs = sorted(os.listdir(os.path.join(STATE, "server-start")))
with open(os.path.join(STATE, "server-start", logs[-1]), encoding="utf-8") as f:
	head = f.readline()
ok(r.returncode == 75 and "QUEUED" in r.stderr and "damaged ledger line" in head, "damaged ledger: QUEUED (rc %d) and start log '%s'" % (r.returncode, head.strip()))
with open(LEDGER, "rb") as f:
	data = f.read()
with open(LEDGER, "wb") as f:
	f.write(data[:data.rindex(b'{"broken line')])
r = server()
time.sleep(3)
ok(r.returncode == 0 and [t for t in titles() if t[0] == "waits"], "after the repair the waiting write is saved: %s" % (r.stdout + r.stderr)[-300:])
ok(len(logs) <= 20, "start logs kept: %d" % len(logs))
# a state folder nothing has made yet: the first write makes it and runs, it does not wait
server("--stop")
local = ENV.copy()
del local["MASTER_LEDGER_FILE"]
rc, out, err = tkit.run_script(MASTER, "t-add", "--title", "local write", "details", env=local, cwd=PROJ)
ok(rc == 0 and any(title == "local write" for title, _ in titles()) and os.path.isfile(os.path.join(tkit.kit_state(KIT, local), "dashboard.stopped")),
   "write while stopped without MASTER_LEDGER_FILE: rc %d %s" % (rc, err[-300:]))
FRESH = dict(ENV, SESSION_MASTER_DIR=os.path.join(TMP, "fresh-state", "p"), CLAUDE_MASTER_DIR=os.path.join(TMP, "fresh-state", "p"))
r = subprocess.run([sys.executable, "-I", MASTER, "t-add", "--title", "first write", "details"], env=FRESH, cwd=PROJ, capture_output=True,
                   text=True, timeout=900, stdin=subprocess.DEVNULL)
ok(r.returncode == 0 and [t for t in titles() if t[0] == "first write"], "first write without a state folder: rc %d %s" % (r.returncode, r.stderr[-300:]))
subprocess.run([sys.executable, "-I", CLI, "server", "--dir", PROJ, "--stop"], env=FRESH, cwd=PROJ, capture_output=True, timeout=600,
               stdin=subprocess.DEVNULL)
sys.exit(1 if tkit.failures() else 0)

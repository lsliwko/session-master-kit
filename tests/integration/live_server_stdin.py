"""The SMK server and its clients exit normally while their stdin stays open (a daemon thread blocked on a buffered stdin aborts
Python 3.12 at exit with -6), and two starts at once leave one server that both starts report."""
import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="kitsrvin-")
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
KIT = os.path.join(PROJ, "session-master-kit")
MASTER, CLI = os.path.join(KIT, "master.py"), os.path.join(KIT, "kit_cli.py")
LEDGER = os.path.join(PROJ, "ledger.jsonl")
# Never the caller's own state: an inherited SESSION_MASTER_DIR beats CLAUDE_MASTER_DIR and would claim the live master lock.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_"))}
ENV.update(SESSION_MASTER_DIR=STATE, SESSION_MASTER_PROJECT_DIR=PROJ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8", MASTER_LEDGER_FILE=LEDGER, MASTER_NO_INBOX_HINT="1",
           MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"), MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"), MASTER_NO_PLUGINS="1",
           SESSION_MASTER_DASHBOARD_AUTO_RESTART="0", SESSION_MASTER_DASHBOARD_START_PORT=str(tkit.free_port()))
ok = tkit.ok


def open_stdin(argv, timeout=600):
	"""Run ARGV with a stdin pipe that is never closed: (exit code, output); exit code None when it hung."""
	p = subprocess.Popen(argv, env=ENV, cwd=PROJ, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
	chunks = []
	reader = threading.Thread(target=lambda: chunks.append(p.stdout.read()), daemon=True)
	reader.start()
	try:
		p.wait(timeout=timeout)
	except subprocess.TimeoutExpired:
		p.kill()
		p.wait()
	reader.join(25)	# a child that keeps the pipe (a detached server) must not hold the test
	p.stdin.close()
	rc = None if p.returncode == -signal.SIGKILL else p.returncode
	return rc, b"".join(chunks).decode("utf-8", "replace")


def record():
	"""The server record, or {}."""
	try:
		with open(os.path.join(STATE, "server.json"), encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return {}


def kill(pid):
	"""SIGKILL the server PID of this test; True when it was sent. A helper process sends it: the server is no child of this process,
	and the test runner only lets a test signal its own children."""
	if TMP not in (tkit.load("platform_compat").command_line_of(int(pid)) or ""):	# not (or no longer) this test's server
		return False
	return subprocess.run([sys.executable, "-I", "-c", "import os, signal, sys; os.kill(int(sys.argv[1]), signal.SIGKILL)", str(int(pid))],
	                      capture_output=True, timeout=150, stdin=subprocess.DEVNULL).returncode == 0


def cleanup():
	"""Stop the server of this test and remove the folder."""
	subprocess.run([sys.executable, "-I", CLI, "server", "--dir", PROJ, "--stop"], env=ENV, cwd=PROJ, capture_output=True, timeout=600,
	               stdin=subprocess.DEVNULL)
	pid = record().get("pid")
	if pid:
		kill(pid)
	shutil.rmtree(TMP, ignore_errors=True)


atexit.register(cleanup)

r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import master; print(master.STATE)", KIT], env=ENV,
                   cwd=PROJ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
if os.path.realpath(r.stdout.strip()) != os.path.realpath(STATE):
	sys.exit("ABORT: the kit would use %r, not the test's state folder %s %s" % (r.stdout.strip(), STATE, r.stderr[-300:]))
rc, out = open_stdin([sys.executable, "-I", MASTER, "claim", "stdin-master"])
ok(rc == 0, "claim with an open stdin: exit %s %s" % (rc, out[-300:]))

# two starts at once: one server, both report it
starts = []


def start():
	"""One smk-server start with an open stdin."""
	starts.append(open_stdin([sys.executable, "-I", CLI, "server", "--dir", PROJ, "--quiet"]))


threads = [threading.Thread(target=start) for _ in range(2)]
for t in threads:
	t.start()
for t in threads:
	t.join()
pid = record().get("pid")
ok(all(rc == 0 for rc, _ in starts) and pid and all("(pid %d)" % pid in o for _, o in starts),
   "two starts at once: both exit 0 and name the one server (pid %s): %s" % (pid, [(rc, o.strip()[-160:]) for rc, o in starts]))
for cmd in (["t-add", "--title", "piped", "stdin stays open"], ["t-list"], ["q-list"], ["inbox"]):
	rc, out = open_stdin([sys.executable, "-I", MASTER, *cmd])
	ok(rc == 0, "client %s with an open stdin exits 0 (exit %s, -6 = abort at exit): %s" % (cmd[0], rc, out[-300:]))
rc, out = open_stdin([sys.executable, "-I", CLI, "server", "--dir", PROJ, "--stop"])
ok(rc == 0, "server --stop with an open stdin exits 0 (exit %s): %s" % (rc, out[-300:]))
with open(LEDGER, encoding="utf-8") as f:
	ok('"piped"' in f.read(), "the write of the piped client is saved")
sys.exit(1 if tkit.failures() else 0)

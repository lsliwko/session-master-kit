"""inbox-wait: an idle session wakes at once on a dashboard post and after --other-after on others; a busy session keeps waiting;
the end of the session ends the wait (exit 4); nothing within --hours is exit 3."""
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

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="kitwait-")
PROJ, STATE, SESSIONS = os.path.join(TMP, "proj"), os.path.join(TMP, "state"), os.path.join(TMP, "sessions")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(SESSIONS)
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
MASTER = os.path.join(PROJ, "session-master-kit", "master.py")
ENV = tkit.fixture_env(TMP, SESSION_MASTER_DIR=STATE, SESSION_MASTER_PROJECT_DIR=PROJ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE,
                       CLAUDE_SESSION_PID=str(os.getpid()), SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_CLAUDE_SESSIONS_DIR=SESSIONS,
                       SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_INBOX_HINT="1",
                       PYTHONIOENCODING="utf-8")
ok = tkit.ok
session = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(600)"], stdin=subprocess.DEVNULL)


def run(*args, timeout=300):
	"""master.py ARGS in the test project: (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", MASTER, *map(str, args)], env=ENV, cwd=PROJ, capture_output=True, text=True, timeout=timeout,
	                   stdin=subprocess.DEVNULL)
	return r.returncode, r.stdout + r.stderr


def status(pid, value):
	"""Write the host's session record of PID with STATUS VALUE."""
	with open(os.path.join(SESSIONS, "%d.json" % pid), "w", encoding="utf-8") as f:
		json.dump({"pid": pid, "status": value, "name": "test"}, f)


def wait(*extra):
	"""inbox-wait for the fake session, polling fast: (exit code, output, seconds)."""
	start = time.monotonic()
	rc, out = run("inbox-wait", "--pid", session.pid, "--every", "0.1", *extra)
	return rc, out, time.monotonic() - start


try:
	r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import master; print(master.STATE)",
	                    os.path.dirname(MASTER)], env=ENV, cwd=PROJ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
	if os.path.realpath(r.stdout.strip()) != os.path.realpath(STATE):
		sys.exit("ABORT: the kit would use %r, not the test's state folder %s %s" % (r.stdout.strip(), STATE, r.stderr[-300:]))
	status(session.pid, "idle")
	rc, out, _ = wait("--hours", "0.0003")
	ok(rc == 3 and "nothing new" in out, "empty inbox: exit 3 after --hours (rc %d): %s" % (rc, out[-200:]))
	ok(run("post", "--from", "agent-x", "worker note")[0] == 0, "post from an agent")
	rc, out, took = wait("--hours", "0.0006", "--other-after", "600")	# posts that wait are printed when --hours ends, not before
	ok(rc == 0 and took >= 2, "an agent post waits for --other-after or the end of --hours (rc %d, %.1f s): %s" % (rc, took, out[-200:]))
	ok(run("post", "--from", "agent-x", "worker note")[0] == 0, "post from an agent")
	rc, out, _ = wait("--hours", "0.01", "--other-after", "0")
	ok(rc == 0 and "worker note" in out, "--other-after 0 wakes on the agent post (rc %d): %s" % (rc, out[-200:]))
	ok(run("post", "--from", "dashboard", "author answer")[0] == 0, "post from the dashboard")
	status(session.pid, "busy")
	rc, out, _ = wait("--hours", "0.0003", "--other-after", "600")
	ok(rc == 3, "a busy session keeps waiting (rc %d): %s" % (rc, out[-200:]))
	status(session.pid, "idle")
	rc, out, took = wait("--hours", "0.01", "--other-after", "600")
	ok(rc == 0 and "author answer" in out and took < 100, "idle session wakes at once on a dashboard post (rc %d, %.1f s): %s" % (rc, took, out[-200:]))
	session.kill()
	session.wait()
	rc, out, _ = wait("--hours", "0.01")
	ok(rc == 4 and "ended" in out, "the ended session ends the wait (rc %d): %s" % (rc, out[-200:]))
	rc, out = run("inbox-wait", "--every", "0")
	ok(rc != 0, "--every 0 is refused: %s" % out[-200:])
finally:
	session.kill()
	shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if tkit.failures() else 0)

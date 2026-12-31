"""The real SMK server under its guard: a killed server comes back on its port, four kills in a row end the guard with a start log and a
post to the master, a restart through the API stays guarded, --stop leaves no process, and a niced caller gets a server at nice 0.
Usage: python3 -I live_server_guard.py [KIT_ROOT]"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="kitguard-")
PROJ, STATE = os.path.join(TMP, "proj"), os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(STATE)
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
CLI = os.path.join(PROJ, "session-master-kit", "kit_cli.py")
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_"))}
ENV.update(SESSION_MASTER_DIR=STATE, SESSION_MASTER_PROJECT_DIR=PROJ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8",
           MASTER_LEDGER_FILE=os.path.join(PROJ, "ledger.jsonl"), MASTER_NO_PLUGINS="1", SESSION_MASTER_DASHBOARD_AUTO_RESTART="0",
           SESSION_MASTER_DASHBOARD_START_PORT=str(tkit.free_port()))
ok = tkit.ok


def server(*args, prefix=()):
	"""kit_cli.py server ARGS, optionally behind a PREFIX command."""
	return subprocess.run([*prefix, sys.executable, "-I", CLI, "server", "--dir", PROJ, *args], env=ENV, cwd=PROJ, capture_output=True,
	                      text=True, timeout=600, stdin=subprocess.DEVNULL)


def running():
	"""(port, pid) of the running server, or None."""
	m = re.search(r":(\d+)/v2/dashboard \(pid (\d+)\)", server("--status").stdout)
	return (int(m[1]), int(m[2])) if m else None


def wait(what, seconds=90.0):
	"""The first true value of WHAT() within SECONDS."""
	end = time.monotonic() + seconds
	while True:
		value = what()
		if value or time.monotonic() >= end:
			return value
		time.sleep(0.2)


def send(pid, sig):
	"""Signal a server of this test's kit; a helper does it, as the runner limits os.kill to direct children."""
	pc = tkit.load("platform_compat")
	assert pc.names_path(pc.command_line_of(pid) or "", os.path.dirname(CLI)), "not a process of this test: %d" % pid
	code = "import importlib, os, sys; os.kill(int(sys.argv[1]), int(sys.argv[2]))"
	subprocess.run([sys.executable, "-I", "-c", code, str(pid), str(int(sig))], check=True, timeout=150, stdin=subprocess.DEVNULL)


def another(old):
	"""The running server when it is not the process OLD."""
	found = running()
	return found if found and found[1] != old else None


def post(port, path, body):
	"""A POST of the dashboard API."""
	import urllib.request
	req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=json.dumps(body).encode(), method="POST",
	                             headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % port})
	with urllib.request.urlopen(req, timeout=150) as r:
		return r.status


def get(port, path):
	"""The JSON of a GET."""
	import urllib.request
	with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=150) as r:
		return json.load(r)


def main():
	"""Run the checks; return the exit code."""
	r = server()
	ok(r.returncode == 0 and running(), "the server starts: %s" % (r.stdout + r.stderr).strip())
	first = running()
	kill = getattr(signal, "SIGKILL", signal.SIGTERM)
	send(first[1], kill)
	second = wait(lambda: another(first[1]))
	ok(second and second[0] == first[0], "a killed server starts again on its port: %s -> %s" % (first, second))
	ok(server().returncode == 0 and running() == second, "a second start reports the same server")
	sid = get(second[0], "/api/server-id")["server_id"]
	post(second[0], "/api/v2/server/restart", {"server_id": sid})
	third = wait(lambda: another(second[1]))
	ok(third and third[0] == first[0], "a restart through the API starts a new process on the port: %s" % (third,))
	flag, dash = os.path.join(TMP, "broken"), os.path.join(PROJ, "session-master-kit", "dashboard.py")
	with open(dash, encoding="utf-8") as f:
		code = f.read()
	with open(dash, "w", encoding="utf-8") as f:	# a replacement cannot start while the flag is there
		f.write(code.replace('if __name__ == "__main__":\n', 'if __name__ == "__main__":\n\tif "--generation" in sys.argv and os.path.exists(%r):\n'
		                     '\t\tsys.exit(3)\n' % flag))
	open(flag, "w").close()
	post(third[0], "/api/v2/server/restart", {"server_id": get(third[0], "/api/server-id")["server_id"]})
	time.sleep(15)
	ok(running() == third, "a replacement that cannot start leaves the old server serving: %s" % (running(),))
	os.remove(flag)
	last = third[1]
	for n in range(1, 4):
		send(last, kill)
		found = wait(lambda: another(last), 30 if n < 3 else 8)
		if n < 3:
			ok(found, "after crash %d in a row (the first was before the restart) the server runs again" % (n + 1))
			last = found[1] if found else last
	ok(not found and not running(), "the fourth crash in a row ends the guard")
	inbox = os.path.join(STATE, "master-inbox.jsonl")
	ok(wait(lambda: os.path.exists(inbox) and "crashed 4 times" in open(inbox, encoding="utf-8").read()), "the reason is posted to the master")
	logs = os.path.join(STATE, "server-start")	# written before the post
	texts = [open(os.path.join(logs, n), encoding="utf-8").read() for n in sorted(os.listdir(logs))]
	ok(any(t.startswith("RESULT failed: ") and "crashed 4 times" in t for t in texts), "the reason is in a start log")
	ok(server().returncode == 0 and running(), "a start by hand works again")
	pid = running()[1]
	server("--stop")
	ok(wait(lambda: not running()), "--stop stops the server")
	time.sleep(5)
	ok(not running() and not tkit.load("platform_compat").pid_alive(pid), "and it stays stopped")
	# a server that was started without a guard, as the replacement of an earlier version is
	code = ("import os, subprocess, sys; sys.path.insert(0, sys.argv[1]); import master\n"
	        "from smk.dashboard import ownership\n"
	        "kit, project = sys.argv[1], sys.argv[2]\n"
	        "with ownership.transition(kit) as state:\n"
	        "    ownership.launch([sys.executable, '-I', os.path.join(kit, 'dashboard.py')], state, project, None, timeout=60,\n"
	        "                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)\n")
	r = subprocess.run([sys.executable, "-I", "-c", code, os.path.dirname(CLI), PROJ], env=ENV, cwd=PROJ, capture_output=True, text=True,
	                   timeout=600, stdin=subprocess.DEVNULL)
	lone = wait(running, 150)
	ok(r.returncode == 0 and lone, "a server starts without a command of the guard: %s" % r.stderr[-500:])
	time.sleep(5)
	send(lone[1], kill)
	ok(wait(lambda: another(lone[1])), "and it has a guard that starts it again")
	for how in ("the page", "Ctrl-C"):	# wanted ends of a server that replaced itself
		ok(server().returncode == 0 and running(), "started for %s" % how)
		old = running()
		post(old[0], "/api/v2/server/restart", {"server_id": get(old[0], "/api/server-id")["server_id"]})
		new = wait(lambda: another(old[1]))
		ok(new, "replaced before %s" % how)
		time.sleep(5)	# the guard has taken it over
		if how == "the page":
			post(new[0], "/api/v2/server/shutdown", {"server_id": get(new[0], "/api/server-id")["server_id"]})
		elif os.name != "nt":
			send(new[1], signal.SIGINT)
		else:
			server("--stop")
		ok(wait(lambda: not running(), 150), "%s stops the replaced server" % how)
		time.sleep(10)
		ok(not running(), "and it stays stopped after %s" % how)
	ok(server().returncode == 0 and running(), "started again")
	server("--stop")
	ok(wait(lambda: not running()), "--stop stops it")
	time.sleep(5)
	ok(not running(), "for good")
	if os.name != "nt":
		r = server(prefix=("nice", "-n", "10"))
		found = running()
		nice = os.getpriority(os.PRIO_PROCESS, found[1]) if found else None
		log = max((os.path.join(logs, n) for n in os.listdir(logs)), key=os.path.getmtime)
		if "no service manager" in open(log, encoding="utf-8").read():
			print("SKIP no service manager: the server keeps the caller's nice value")
		else:
			ok(nice == 0, "a niced caller gets a server at nice 0 (got %s)" % nice)
		server("--stop")
		ok(wait(lambda: not running()), "the niced start stops too")
	return 1 if tkit.failures() else 0


if __name__ == "__main__":
	code = 1
	try:
		code = main()
	finally:
		server("--stop")
		shutil.rmtree(TMP, ignore_errors=True)
	sys.exit(code)

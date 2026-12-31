"""The guard between registered projects through the running SMK server and the hook launcher (hook.sh, curl): agents of two added
projects write into their own folder only, also at the same time, and a session of the home is not restricted. The same through
hook_client.py, with values of several lines and with the folder in another letter case."""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

if os.name == "nt" or not shutil.which("curl"):
	print("SKIP: needs sh and curl")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitserved-"))
HOME, STATE = os.path.join(TMP, "local"), os.path.join(TMP, "state")
FOLDERS = {None: HOME, "home": HOME, "one": os.path.join(TMP, "code one"), "two": os.path.join(TMP, "code two")}
for folder in (HOME, STATE, FOLDERS["one"], FOLDERS["two"]):
	os.mkdir(folder)
for folder in set(FOLDERS.values()):
	open(os.path.join(folder, "x.py"), "w").close()	# agents write no new entry into the root of a project
KIT = os.path.join(HOME, "session-master-kit")
tkit.copy_kit(KIT, tkit.kit_dir(root=ROOT))
tkit.write(os.path.join(KIT, "session-master-config.json"), json.dumps({"projects": {k: {"folder": FOLDERS[k]} for k in ("one", "two")}}))
# Never the caller's own state: an inherited SESSION_MASTER_DIR would reach the live server.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE", "MASTER_", "SMK_"))}
ENV.update(SESSION_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
           SESSION_MASTER_DASHBOARD_AUTO_RESTART="0", SESSION_MASTER_DASHBOARD_START_PORT=str(tkit.free_port()))
CALLS = []	# one entry per call of hook_client.py
ok = tkit.ok


def server(*args):
	"""kit_cli.py server ARGS."""
	return subprocess.run([sys.executable, "-I", os.path.join(KIT, "kit_cli.py"), "server", "--dir", HOME, *args], env=ENV, cwd=HOME,
	                      capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)


def cleanup():
	"""Stop the server of this test and remove the folder."""
	server("--stop")
	shutil.rmtree(TMP, ignore_errors=True)


def write(project, owner, folder=None, client=False, **env):
	"""Exit code and stderr of hook.sh (CLIENT: of hook_client.py) for a write of an agent of PROJECT (None: no selection) into the
	folder of OWNER, spelled FOLDER; the project is the last variable, after those of ENV."""
	env = dict(ENV, **env, **({"SESSION_MASTER_PROJECT_ID": project} if project else {}))
	data = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {
		"file_path": os.path.join(folder or FOLDERS[owner], "x.py"), "content": ""}, "cwd": FOLDERS[project], "session_id": "s"})
	command = ["sh", os.path.join(KIT, "hook.sh"), "hook"]
	if client:
		body = os.path.join(TMP, "input")
		tkit.write(body, data)
		CALLS.append(project)
		command = [sys.executable, "-I", os.path.join(KIT, "hook_client.py"), "hook", "client-%04d" % len(CALLS), body]
	r = subprocess.run(command, input=data, env=env, cwd=FOLDERS[project], capture_output=True, text=True, timeout=150)
	return r.returncode, r.stderr


atexit.register(cleanup)
r = server()
ok(r.returncode == 0 and os.path.isfile(os.path.join(STATE, "server.curl")), "the server runs: %s" % (r.stdout + r.stderr)[-300:])
for project, owner in ((None, "home"), ("one", "home"), ("one", "two"), ("one", "one"), ("two", "home"), ("two", "one"), ("two", "two"), (None, "home")):
	rc, err = write(project, owner)
	if project in (None, owner):
		ok(rc == 0, "%s writes into %s: allowed (rc %d) %s" % (project, owner, rc, err[-200:]))
	else:
		ok(rc == 2 and "agent of project %s cannot write" % project in err, "%s writes into %s: refused (rc %d) %s" % (project, owner, rc, err[-200:]))
results = []
jobs = [(p, o) for _ in range(4) for p in ("one", "two") for o in ("one", "two")]
threads = [threading.Thread(target=lambda job=job: results.append((job, write(*job)[0]))) for job in jobs]
for t in threads:
	t.start()
for t in threads:
	t.join()
wrong = [(job, rc) for job, rc in results if rc != (0 if job[0] == job[1] else 2)]
ok(len(results) == len(jobs) and not wrong, "%d calls of two projects at the same time: wrong %s" % (len(jobs), wrong))
text = "a\nSESSION_MASTER_PROJECT_ID=two\nb"
for client in (False, True):
	for env in ({}, {"A_TEXT": text, "ZZ_TEXT": text}):
		got = [write("one", owner, client=client, **env)[0] for owner in ("one", "two", "home")]
		ok(got == [0, 2, 2], "%s, %s: own folder, another project, home: %s" % (
			"hook_client.py" if client else "hook.sh", "a value of several lines" if env else "the project last", got))
stubs = os.path.join(TMP, "stubs")	# no Python for the launcher: the answer comes from curl alone
for name in ("python3.14", "python3.13", "python3.12", "python3", "python"):
	tkit.write(os.path.join(stubs, name), "#!/bin/sh\nexit 1\n")
	os.chmod(os.path.join(stubs, name), 0o755)
rc, err = write("one", "two", A_TEXT=text, PATH=stubs + os.pathsep + os.environ["PATH"])
ok(rc == 2 and "agent of project one cannot write" in err, "hook.sh without hook_client.py: another project refused (rc %d) %s" % (rc, err[-200:]))
other = os.path.join(TMP, "CODE TWO")
if os.path.exists(other):	# a case-insensitive disk
	got = [write(project, "two", folder=other)[0] for project in ("one", "two")]
	ok(got == [2, 0], "the folder in another letter case: another project, own folder: %s" % got)
log = os.path.join(STATE, "hook-errors.log")
local = [line for line in (tkit.read(log).splitlines() if os.path.exists(log) else []) if "guard-local" in line]
ok(not local, "the server answered every call: %s" % local[:3])
sys.exit(1 if tkit.failures() else 0)

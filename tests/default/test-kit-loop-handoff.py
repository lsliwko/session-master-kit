#!/usr/bin/env python3
"""Session-master kit loop hand-off tests, any OS (Python 3.8+, stdlib only): (1) the stop hook shows plugin stop text when the
payload has no transcript_path, (2) the on_stop docstring describes the stop chain, (3) plugin callback failures are logged to
STATE/plugin-errors.jsonl and counted by `master.py plugins`.
Usage: python3 test-kit-loop-handoff.py KIT_ROOT"""
import atexit
import json, os, shutil, subprocess, sys, tempfile

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitloop-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
STATE = os.path.join(T, "state")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_NO_PLUGINS", None)
M = os.path.join(P, "session-master-kit", "master.py")
PD = os.path.join(P, "session-master-kit", "plugins")
os.makedirs(PD, exist_ok=True)
with open(os.path.join(PD, "loopprobe.py"), "w") as f:
	f.write('''PLUGIN = {"name": "loopprobe", "version": "1.0", "api": "10.2.0"}
def register(api):
	api.on_stop(lambda data: "LOOPPROBE-STOP-TEXT")
	api.on_prompt(lambda prompt, data: 1 / 0)
''')
fails = 0


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def run(*args, stdin=None):
	"""Run master.py ARGS; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), input=stdin.encode() if stdin else None, stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


rc, out, err = run("stop-hook", stdin=json.dumps({"hook_event_name": "Stop"}))
ok("LOOPPROBE-STOP-TEXT" in out, "item 1: stop text shown without transcript_path (%r)" % out[:120])
rc, out, err = run("stop-hook", stdin=json.dumps({"hook_event_name": "Stop", "transcript_path": os.path.join(T, "missing.jsonl")}))
ok("LOOPPROBE-STOP-TEXT" in out, "item 1: stop text shown with a missing transcript file")

src = open(os.path.join(SRC, "session-master-kit", "master_plugins.py"), encoding="utf-8").read()
ok("never twice in a row" not in src and "stop-chain.json" in src, "item 2: on_stop doc describes the stop chain")

rc, out, err = run("prompt-hook", stdin=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "hi"}))
log = os.path.join(STATE, "plugin-errors.jsonl")
rows = [json.loads(l) for l in open(log, encoding="utf-8")] if os.path.exists(log) else []
ok(rows and rows[0]["plugin"] == "loopprobe" and rows[0]["type"] == "ZeroDivisionError" and "hook" in rows[0],
   "item 3: failure logged (%s)" % rows[:1])
rc, out, err = run("plugins")
ok("failures logged: %d" % max(1, len(rows)) in out, "item 3: `plugins` shows the failure count")
with open(log, "w") as f:
	f.write("".join('{"n": %d}\n' % i for i in range(450)))
run("prompt-hook", stdin=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "hi"}))
n = sum(1 for _ in open(log))
ok(n <= 210, "item 3: log trimmed (%d lines)" % n)
shutil.rmtree(T, ignore_errors=True)
print("%s" % ("ALL PASS" if not fails else "%d FAIL" % fails))
sys.exit(1 if fails else 0)

#!/usr/bin/env python3
"""Claim, post, plugin-command and push-counter tests (any OS, Python 3.8+, stdlib only): the session title shown for an older
master at claim, no self-message hint after post by the master, handover skills naming plugin commands only when the plugin is
installed, the "provided by plugin" notice for known plugin commands, and push-record / push-check with the daily limit.
Usage: python3 test-kit-claim-push.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitclaimpush-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
fails = 0
SLEEPERS = []


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def project():
	"""Return (project dir, env) of a fresh isolated copy of the kit with empty question, task and ledger files."""
	P = os.path.join(T, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	d = os.path.join(T, "docs")
	os.makedirs(d)
	q, t, led = os.path.join(d, "q.md"), os.path.join(d, "t.md"), os.path.join(d, "ledger.jsonl")
	open(q, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
	open(t, "w").write("# Open tasks\n\n## Open\n\n## Done\n\n")
	env = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
	           MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t, MASTER_LEDGER_FILE=led, SESSION_MASTER_KIT_LEDGER_OK="1",
	           SESSION_MASTER_CLAUDE_SESSIONS_DIR=os.path.join(T, "sessions"), PYTHONIOENCODING="utf-8")
	for k in ("MASTER_TASK_PROJECT", "SESSION_MASTER_PID", "CLAUDE_SESSION_PID", "SESSION_MASTER_FENCE_TOKEN"):
		env.pop(k, None)
	os.makedirs(env["SESSION_MASTER_CLAUDE_SESSIONS_DIR"])
	return P, env


P, ENV = project()


def run(*args, pid=None, extra=None):
	"""Run master.py with ARGS as the session process PID (default: this test) in the isolated project; return (exit code, stdout, stderr)."""
	env = dict(ENV, CLAUDE_SESSION_PID=str(pid or os.getpid()), **(extra or {}))
	r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def sleeper():
	"""Start a throw-away process standing in for a second session; return its PID."""
	p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
	SLEEPERS.append(p)
	return p.pid


try:
	# T100: in-process, with a stand-in session process; separate state directory
	import contextlib
	import importlib.util
	import io
	from unittest import mock
	st = os.path.join(T, "state-inproc")
	os.environ.update(CLAUDE_PROJECT_DIR=P, SESSION_MASTER_DIR=st, CLAUDE_MASTER_DIR=st, MASTER_LEDGER_FILE=os.path.join(T, "inproc-ledger.jsonl"),
	                  SESSION_MASTER_CLAUDE_SESSIONS_DIR=ENV["SESSION_MASTER_CLAUDE_SESSIONS_DIR"], MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
	for k in ("SESSION_MASTER_FENCE_TOKEN", "CLAUDE_CODE_SESSION_ID", "SESSION_MASTER_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET"):
		os.environ.pop(k, None)
	spec = importlib.util.spec_from_file_location("kitclaimpush_master", os.path.join(P, "session-master-kit", "master.py"))
	M = importlib.util.module_from_spec(spec)
	sys.modules["kitclaimpush_master"] = M
	spec.loader.exec_module(M)
	cur = [None]
	M.session_pid_and_provider = lambda start=None: (cur[0], "claude")

	def say(fn, *a):
		"""Run fn(*a) with stdout captured; return the output."""
		buf = io.StringIO()
		with contextlib.redirect_stdout(buf):
			fn(*a)
		return buf.getvalue()

	old, new = sleeper(), sleeper()
	sessions = ENV["SESSION_MASTER_CLAUDE_SESSIONS_DIR"]
	json.dump({"pid": old, "name": "Old Session Title"}, open(os.path.join(sessions, "%d.json" % old), "w"))
	cur[0] = old
	out = say(M.claim, "old-master")
	ok("MASTER = old-master" in out, "first claim: " + out)
	out = say(M.post, "old-master", "hello")
	ok("you are the master" in out and "now message the same text to" not in out, "post by the master prints no self-message hint: " + out)
	cur[0] = new
	out = say(M.claim, "new-master")
	ok("older session still alive: 'Old Session Title' (claimed as 'old-master')" in out, "claim names the older session by its title: " + out)
	ok("message it as 'Old Session Title'" in out, "claim says which name to message")
	out = say(M.post, "other", "hi")
	ok("you are the master" in out, "the new master posting gets no self-message hint: " + out)
	cur[0] = old
	out = say(M.post, "old-master", "hi new")
	ok("now message the same text to: new-master" in out, "post by another session still names the master: " + out)
	os.remove(os.path.join(sessions, "%d.json" % old))
	cur[0] = new
	out = say(M.claim, "new-master")
	cur[0] = old
	out = say(M.claim, "old-again")
	ok("older session still alive: 'new-master'" in out and "session-list name may differ" in out, "no title known: claim falls back to the claimed name: " + out)

	# T109: skill step 5 and plugin command notice
	sys.path.insert(0, os.path.join(P, "session-master-kit"))
	import installer
	plain = installer._provider_handover_skill("gpt", "OpenAI Codex")
	withp = installer._provider_handover_skill("gpt", "OpenAI Codex", notes=True)
	ok("q-requests" not in plain and "improvements next" not in plain and "t-list" in plain, "skill without master_notes omits q-requests/improvements")
	ok("q-requests" in withp and "improvements next" in withp, "skill with master_notes names q-requests/improvements")
	tgt = os.path.join(T, "target")
	os.makedirs(os.path.join(tgt, "session-master-kit", "plugins"))
	installer.install_provider_handover_skills(tgt)
	gpt = open(os.path.join(tgt, installer.PROVIDER_HANDOVER_SKILLS["gpt"][0]), encoding="utf-8").read()
	ok("improvements next" not in gpt, "install without the plugin writes the short step 5")
	open(os.path.join(tgt, "session-master-kit", "plugins", "master_notes.py"), "w").write("# plugin\n")
	installer.install_provider_handover_skills(tgt)
	gpt = open(os.path.join(tgt, installer.PROVIDER_HANDOVER_SKILLS["gpt"][0]), encoding="utf-8").read()
	ok("improvements next" in gpt, "install with the plugin refreshes the skill with the full step 5")
	for cmd in ("improvements", "q-requests"):
		rc, out, err = run(cmd, "next")
		ok(rc == 0 and ("%s: provided by plugin master_notes, not installed" % cmd) in out, "%s without the plugin: notice, exit 0: %s%s" % (cmd, out, err))
	rc, out, err = run("improvementz")
	ok(rc != 0 and "unknown command" in (out + err), "a truly unknown command still fails")

	# T110: push counter
	rc, out, err = run("push-check")
	ok(rc == 0 and "pushes today: 0 of 3" in out, "push-check with none: " + out)
	for h in ("abc1234", "abc1235", "abc1236"):
		rc, out, err = run("push-record", h)
		ok(rc == 0 and "recorded" in out, "push-record " + h)
	rc, out, err = run("push-record", "abc1234")
	ok(rc == 0 and "already recorded" in out, "same hash is not counted twice")
	rc, out, err = run("push-check")
	ok(rc == 1 and "pushes today: 3 of 3" in out and "LIMIT REACHED" in out, "push-check at the limit exits 1: %d %s" % (rc, out))
	rc, out, err = run("push-check", "--limit", "5")
	ok(rc == 0 and "3 of 5" in out, "push-check --limit 5 allows")
	rc, out, err = run("push-check", "--limit", "0")
	ok(rc == 0 and "no daily limit" in out, "limit 0 turns the check off")
	rc, out, err = run("push-record", "not-a-hash")
	ok(rc != 0 and "usage" in (out + err), "push-record rejects a bad hash")
	# yesterday's push is not counted
	led = ENV["MASTER_LEDGER_FILE"]
	with open(led, "a") as f:
		f.write(json.dumps({"ts": "2000-01-01T10:00:00+00:00", "kind": "push", "id": 0, "event": "push", "hash": "deadbeef"}) + "\n")
	rc, out, err = run("push-check")
	ok("3 of 3" in out, "older days are not counted: " + out)
	rc, out, err = run("t-list")
	ok(rc == 0, "t-list and the ledger replay ignore push events: " + out + err)
	rc, out, err = run("ledger-stats")
	ok(rc == 0, "ledger-stats ignores push events: " + out + err)
	# configured limit
	cfgp = os.path.join(P, "session-master-kit", "session-master-config.json")
	cfg = json.load(open(cfgp)) if os.path.exists(cfgp) else {}
	cfg["push_limit_per_day"] = 2
	json.dump(cfg, open(cfgp, "w"))
	rc, out, err = run("push-check")
	ok(rc == 1 and "3 of 2" in out, "config push_limit_per_day is used: " + out)
finally:
	for p in SLEEPERS:
		p.kill()
	shutil.rmtree(T, ignore_errors=True)
print("FAILED %d" % fails if fails else "ALL PASS")
sys.exit(1 if fails else 0)

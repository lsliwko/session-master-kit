#!/usr/bin/env python3
"""Session-master kit 9.9.0 tests, any OS (Python 3.8+, stdlib only): q-add option-label warning, q-add --supersedes,
"context_cap_hook": "off" silences the claim warning, proc-wait re-arm hint after SIGTERM (not on Windows), template/doc texts.
Usage: python3 test-kit-990.py KIT_FOLDER_OR_ZIP"""
import atexit
import json, os, shutil, signal, subprocess, sys, tempfile, time, zipfile

SRC = sys.argv[1]
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit99-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
Q = os.path.join(T, "q.md")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=Q,
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), PYTHONIOENCODING="utf-8")
M = os.path.join(P, "session-master-kit", "master.py")
fails = 0


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def run(*args):
	"""Run master.py ARGS in the temp project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def text(path):
	"""Return the text of the file at PATH."""
	with open(path, encoding="utf-8") as f:
		return f.read()


# ---- d) option labels
rc, out, err = run("q-add", "--title", "Rocks", "Keep the rocks? (b) remove them (c) move them")
ok(rc == 0 and "added Q1" in out and "label EVERY option" in err, "option (b) without (a): WARNING, question still added")
rc, out, err = run("q-add", "--title", "Rocks2", "Keep the rocks? a = keep, b = remove")
ok(rc == 0 and "label EVERY option" not in err, '"a = ... b = ..." labels both: no label warning')
rc, out, err = run("q-add", "--title", "Rocks3", "Keep the rocks? b = remove")
ok(rc == 0 and "label EVERY option" in err, '"b =" without "a =": WARNING')
rc, out, err = run("q-add", "--title", "Plain", "Is this fine?")
ok(rc == 0 and "label EVERY option" not in err, "question without options: no label warning")
rc, out, err = run("q-add", "--title", "Both", "--default", "a", "Keep? (a) keep (b) remove")
ok(rc == 0 and "label EVERY option" not in err and "no --default" not in err, "(a) and (b) labelled with a default: no warning")
# ---- d) --supersedes
rc, out, err = run("q-add", "--title", "Better", "--supersedes", "1", "Keep the rocks? (a) keep (b) remove", "--default", "a")
ok(rc == 0 and "Q1 superseded" in out, "--supersedes 1: added and Q1 reported superseded")
rc, out, err = run("q-list")
ok("Q1 [" not in out and "Q2 [" in out, "q-list no longer shows the superseded Q1")
rc, out, err = run("q-list", "--all")
ok("Q1 ANSWERED" in out and "superseded by Q6" in out, "Q1 is in Answered as superseded by the new number (Q6)")
rc, out, err = run("q-add", "--title", "Ghost", "--supersedes", "99", "Fine? (a) yes (b) no", "--default", "a")
ok(rc == 0 and "not an open question" in err, "--supersedes of a missing question: WARNING, question still added")
rc, out, err = run("q-add", "--title", "Bad", "--supersedes", "x", "Fine?")
ok(rc == 2 or rc == 1, "--supersedes with a non-number: usage error, nothing added")
# ---- e) context cap switch
json.dump({}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
rc, out, err = run("claim", "tester")
ok("CONTEXT CAP hook NOT installed" in out + err, "claim warns about the missing cap hook by default")
json.dump({"context_cap_hook": "on"}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
rc, out, err = run("claim", "tester")
ok("CONTEXT CAP hook NOT installed" in out + err, '"context_cap_hook": "on" keeps the warning')
json.dump({"context_cap_hook": "off"}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
rc, out, err = run("claim", "tester")
ok("CONTEXT CAP hook NOT installed" not in out + err, '"context_cap_hook": "off" silences the claim warning')
import importlib.util
_ps = importlib.util.spec_from_file_location("sm_providers", os.path.join(P, "session-master-kit", "providers", "__init__.py"))
_pm = importlib.util.module_from_spec(_ps)
_ps.loader.exec_module(_pm)
ex = _pm.json5_load(os.path.join(P, "session-master-config.json"))
ok(ex.get("context_cap_hook") == "on", "example config documents context_cap_hook")
# the hook itself does nothing when switched off
tr = os.path.join(T, "tr.jsonl")
with open(tr, "w") as f:
	f.write(json.dumps({"type": "assistant", "isSidechain": True, "agentId": "a1",
	                    "message": {"usage": {"input_tokens": 900000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}) + "\n")
hook = os.path.join(P, "session-master-kit", "context-cap-hook.py")
hin = json.dumps({"session_id": "s1", "transcript_path": tr}).encode()


def hook_out():
	"""Run the context-cap hook on the prepared input and return its stdout."""
	r = subprocess.run([sys.executable, "-I", hook], input=hin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=60)
	return r.stdout
json.dump({"context_cap_hook": "on"}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
ok(b"CONTEXT CAP" in hook_out(), 'context-cap-hook.py fires for a 900k-token agent with "context_cap_hook": "on" (control)')
shutil.rmtree(os.path.join(T, "state"), ignore_errors=True)
json.dump({"context_cap_hook": "off"}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
ok(b"CONTEXT CAP" not in hook_out(), 'context-cap-hook.py stays silent with "context_cap_hook": "off"')
# ---- a) proc-wait re-arm hint
if os.name != "nt":
	sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
	try:
		rc, out, err = run("proc-add", "--from", "tester", str(sleeper.pid), "sleeper")
		w = subprocess.Popen([sys.executable, "-I", M, "proc-wait", str(sleeper.pid)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                     env=ENV, cwd=P)
		time.sleep(3)
		w.send_signal(signal.SIGTERM)
		o, e = w.communicate(timeout=30)
		ok(w.returncode == 143 and b"re-arm: start proc-wait again" in o, "proc-wait stopped by SIGTERM: re-arm hint, exit 143")
	finally:
		sleeper.kill()
		sleeper.wait()
else:
	print("SKIP proc-wait SIGTERM (Windows)")
# ---- texts
ok("7200000" in text(M) and "7200000" in text(os.path.join(P, "INSTRUCTIONS.md")), "proc-wait usage and INSTRUCTIONS name timeout 7200000")
bt = text(os.path.join(P, "session-master-kit", "templates", "brief-template.md"))
ok("STOP POINT" in bt and "master.py lock-files" in bt and "held file or asset" in bt, "brief template has STOP POINT and the shared-artifact owner rule")
ins = text(os.path.join(P, "INSTRUCTIONS.md"))
ok("additionalDirectories" in ins and "Read(//<home>/Desktop/Screenshot*)" in ins, "INSTRUCTIONS names additionalDirectories and a Read allow rule for drop folders")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)

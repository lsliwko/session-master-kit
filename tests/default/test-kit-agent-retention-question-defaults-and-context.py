#!/usr/bin/env python3
"""Session-master kit 9.6.0 tests, any OS (Python 3.12+, stdlib only): keep-list, close-status + its hints in claim/status-all,
q-add --default / q-list "OK = ..." / q-note, code-agents + build-stale "WAIT for agent", build hint after agent-done,
context-cap: "NOT installed" line in claim and the hook's --check dry run.
Usage: python3 test-kit-agent-retention-question-defaults-and-context.py KIT_FOLDER
Testing a project's own copy of master.py: KIT_TEST_MASTER=<its master.py>, KIT_TEST_STATE=<its state dir> (point $HOME at a temp
folder first), KIT_TEST_STATUS_DIR / KIT_TEST_BRIEFS_DIR (its status/brief folders relative to the project) and
KIT_TEST_CACHE_DIR (its agent cache folder, absolute) when they differ from the kit's defaults."""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit96-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
COPY = bool(os.environ.get("KIT_TEST_MASTER"))
if COPY:
	shutil.copy(os.environ["KIT_TEST_MASTER"], os.path.join(P, "session-master-kit", "master.py"))
SDREL = os.environ.get("KIT_TEST_STATUS_DIR", "docs/agent-status")
BDREL = os.environ.get("KIT_TEST_BRIEFS_DIR", "session-master-kit/briefs")
SD = os.path.join(P, SDREL)
BD = os.path.join(P, BDREL)
for d in (SD, BD, os.path.join(P, ".claude")):
	os.makedirs(d, exist_ok=True)
CACHE = os.environ.get("KIT_TEST_CACHE_DIR") or os.path.join(T, "agents")
os.makedirs(CACHE, exist_ok=True)
ST = os.environ.get("KIT_TEST_STATE") or os.path.join(T, "state")
Q = os.path.join(T, "q.md")
TK = os.path.join(T, "t.md")
BASE = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
            MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=Q, MASTER_TASKS_FILE=TK, PYTHONIOENCODING="utf-8", MASTER_TEST_LOAD="1",
            MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]", SESSION_MASTER_PROVIDER="claude")
M = os.path.join(P, "session-master-kit", "master.py")
if not COPY:	# kit: project config for the cache folder
	json.dump({"tooling": {"agent_cache_dir": CACHE}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))


ok = tkit.ok


def run(*args, env=None, split=False, script=None):
	"""Run master.py (or SCRIPT) with ARGS; return (exit code, output) or (exit code, stdout, stderr) when SPLIT."""
	r = subprocess.run([sys.executable, "-I", script or M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or BASE,
	                   cwd=P, timeout=600)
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


# ---- group 2: q-add --default, q-list / q-asked "OK = ...", q-note ----
rc, out, err = run("q-add", "--title", "Keep rocks", "--default", "a", "Keep the rocks on Board_1? (a) keep as is (b) remove them", split=True)
ok(rc == 0 and "added Q1" in out, "q-add --default adds the question")
ok("- Default (OK =): (a) keep as is" in open(Q, encoding="utf-8").read(), "questions file stores '- Default (OK =): (a) keep as is'")
rc, out = run("q-list")
ok("OK = (a) keep as is" in out, "q-list shows 'OK = (a) keep as is'")
rc, out, err = run("q-add", "--title", "Spiders", "--default", "b", "Spiders at the web? (a) yes, add them; (b) no, keep that web empty.", split=True)
ok(rc == 0 and "- Default (OK =): (b) no, keep that web empty" in open(Q, encoding="utf-8").read(), "--default b picks option (b) with its text")
rc, out, err = run("q-add", "--title", "Strips", "Open the strips? (a) keep blocked (b) open them", split=True)
ok(rc == 0 and "WARNING" in err and "no --default" in err, "options without --default -> WARNING (still added)")
rc, out = run("q-list")
ok("OK = ? (options, no default" in out and "OK = (b) no, keep that web empty" in out, "q-list: option question without default says OK = ?")
rc, out = run("q-asked", "2")
ok(rc == 0 and "OK = (b)" in out, "q-asked prints what OK means")
rc, out = run("q-note", "1,2,3")
ok("Q1 (a)/(b); OK = (a) keep as is" in out and "Q2 (a)/(b); OK = (b)" in out and "Q3 (a)/(b): say the letter" in out, "q-note: turn-log text for demos")
rc, out = run("q-add", "--title", "T", "Plain question without default?")
ok(rc == 0, "q-add without --default and without options still works")

# ---- group 1: keep-list ----
os.makedirs(os.path.join(CACHE, "board-paint-x"))
os.makedirs(os.path.join(CACHE, "old-done-20261201"))
run("q-add", "--title", "Sewer gap", "Board_9 painted (not installed), review folder ~/reviews/board-paint-x-20261207/: (a) install (b) repaint")
status_file("draft-job-20261208", "- painted\n- result: NOT installed, review pair ready\nSTATUS: DONE\n")
status_file("old-done-20261201", "- installed\nSTATUS: DONE\n")
rc, out = run("keep-list")
ok("board-paint-x-20261207" in out and "open Q5" in out, "keep-list: job named (dated) in an OPEN question")
ok("cache: board-paint-x" in out, "keep-list shows the matching cache folder (undated name)")
ok("draft-job-20261208" in out and "NOT installed" in out, "keep-list: status file says NOT installed")
ok("old-done-20261201" not in out, "keep-list: finished, installed job not kept")
rc, out, err = run("keep-list", "--names", split=True)
ok(sorted(out.split()) == sorted(["board-paint-x-20261207", "draft-job-20261208"]), "keep-list --names = bare job names")
run("q-answer", "5", "repaint")
rc, out = run("keep-list", "--names")
ok("board-paint-x-20261207" not in out, "answered question no longer keeps its job")

# ---- group 6: close-status + hints ----
status_file("quiet-job-20261205", "Hard rules read\n- did the work, installed\n", age_s=30 * 3600)
stamp = int(time.time()) - 60
for path in (status_file("task-job-20261208", "- done step\n"), status_file("fresh-job-20261208", "- working\n")):
	os.utime(path, (stamp, stamp))
status_file("oldstyle-20261205", "- x\n## Status: DONE 2026-12-05\n", age_s=30 * 3600)
for _i in range(6):
	run("t-add", "--title", "filler", "x")
run("t-add", "--title", "thing", "--added", "2026-12-08", "t")	# T7 (the questions ledger already exists: tasks go through the commands)
run("t-done", "7", "task-job-20261208 finished", "--date", "2026-12-08")
rc, out = run("status-all", "--full")
ok("quiet-job-20261205 NO STATUS LINE (quiet 30 h)" in out and 'close-status quiet-job-20261205 "reason"' in out, "status-all: quiet > 24 h -> close-status command")
ok("task-job-20261208 NO STATUS LINE (T7 done)" in out, "status-all: T-task done names the job -> close-status command")
ok("fresh-job-20261208 NO STATUS LINE" not in out and "oldstyle-20261205 NO STATUS" not in out, "status-all: fresh file / old 'Status: DONE' file not offered")
rc, out = run("claim", "tester")
ok("NO STATUS LINE but over: 2 status file(s)" in out, "claim prints the close-status summary line")
ok("CONTEXT CAP hook NOT installed" in out, "claim: context-cap hook missing from .claude/settings.json -> NOT installed line")
json.dump({"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "python3 -I session-master-kit/context-cap-hook.py"}]}]}},
          open(os.path.join(P, ".claude", "settings.json"), "w"))
rc, out = run("claim", "tester")
ok("CONTEXT CAP hook NOT installed" not in out, "claim: no context-cap line once the hook is in settings.json")
rc, out = run("close-status", "quiet-job-20261205", "work installed, agent never wrote STATUS")
lines = open(os.path.join(SD, "quiet-job-20261205.md"), encoding="utf-8").read().splitlines()
ok(rc == 0 and lines[-1] == "STATUS: DONE" and "closed by the master (close-status): work installed" in lines[-2], "close-status appends a dated line + STATUS: DONE")
rc, out = run("close-status", "quiet-job-20261205", "again")
ok("already ends with a STATUS line" in out and open(os.path.join(SD, "quiet-job-20261205.md")).read().count("STATUS: DONE") == 1, "close-status twice: unchanged")
rc, out = run("close-status", "no-such-job", "x")
ok(rc != 0, "close-status of a missing status file -> error")
rc, out = run("close-status", "--list")
ok("task-job-20261208" in out and "quiet-job-20261205" not in out, "close-status --list lists the remaining ones")
status_file("quiet-two-20261205", "- installed\n", age_s=30 * 3600)
rc, out = run("close-status", "--all", "--dry", "bulk")
ok("would close quiet-two-20261205" in out and "task-job-20261208" not in out and "STATUS: DONE" not in open(os.path.join(SD, "quiet-two-20261205.md")).read(),
   "9.7.0 close-status --all --dry: lists rows quiet >= 24 h, writes nothing")
rc, out = run("close-status", "--all", "bulk close")
ok(rc == 0 and "closed 1 status file(s)" in out and open(os.path.join(SD, "quiet-two-20261205.md")).read().rstrip().endswith("STATUS: DONE"),
   "9.7.0 close-status --all closes the quiet rows")
rc, out = run("close-status", "--all", "--min-hours", "0", "--dry", "x")
ok("would close task-job-20261208" in out, "9.7.0 close-status --all --min-hours 0 includes fresh T-done rows")
rc, out = run("close-status", "--all")
ok(rc != 0, "9.7.0 close-status --all without a reason -> usage error")

# ---- group 4: code-agents, build-stale WAIT, build hint ----
src = os.path.join(T, "src")
out_dir = os.path.join(T, "out")
os.makedirs(src)
os.makedirs(out_dir)
open(os.path.join(out_dir, ".build-stamp"), "w").write("")
t0 = time.time() - 600
os.utime(os.path.join(out_dir, ".build-stamp"), (t0, t0))
open(os.path.join(src, "GameEngine.java"), "w").write("class GameEngine {}")
open(os.path.join(src, "Other.java"), "w").write("class Other {}")
os.utime(os.path.join(src, "Other.java"), (t0 - 60, t0 - 60))
status_file("coder-20261208", "- editing GameEngine.java (half done)\n")
open(os.path.join(BD, "coder-20261208.md"), "w").write("brief: fix GameEngine\n")
run("agent-add", "--from", "tester", "coder-20261208", "code job", "--status", SDREL + "/coder-20261208.md")
status_file("docs-20261208", "- writing docs only\n")
run("agent-add", "--from", "tester", "docs-20261208", "docs job", "--status", SDREL + "/docs-20261208.md")
rc, out = run("code-agents", os.path.join(src, "GameEngine.java"))
ok("coder-20261208 touch GameEngine" in out and "docs-20261208" not in out, "code-agents: RUNNING agent naming the newer file = touch")
BS = os.path.join(P, "session-master-kit", "build-stale.py")
rc, out = run("--src", src, "--out", out_dir, script=BS)
ok(rc == 1 and out.startswith("STALE 1 source file") and "WAIT for agent coder-20261208" in out, "build-stale: STALE + WAIT for agent coder-20261208")
rc, out = run("--src", src, "--out", out_dir, "--no-agents", script=BS)
ok(rc == 1 and "WAIT" not in out, "build-stale --no-agents: no agent lines")
if not COPY:	# the kit's config decides the build check; a project copy has its own in code
	cfg = os.path.join(P, ".claude", "session-master-config.json")
	json.dump({"tooling": {"agent_cache_dir": CACHE, "build_check": [sys.executable, "-I", BS, "--src", src, "--out", out_dir, "--no-agents"],
	                       "build_cmd": "make build"}}, open(cfg, "w"))
	env = dict(BASE, MASTER_NO_BUILD_CHECK="0")
	rc, out = run("agent-done", "docs-20261208", env=env)
	ok("code agent(s) still RUNNING: coder-20261208" in out and "BUILD STALE" not in out, "agent-done while a code agent runs: no compile hint, names it")
	rc, out = run("agent-done", "coder-20261208", env=env)
	ok("UNREGISTERED agent status file(s) updated in the last hour: fresh-job-20261208, task-job-20261208" in out and "BUILD STALE" not in out,
	   "9.7.0 build hint waits for a fresh UNREGISTERED status file (agent nobody registered)")
	run("close-status", "fresh-job-20261208", "test")
	run("close-status", "task-job-20261208", "test")
	rc, out = run("agent-done", "coder-20261208", env=env)
	ok("BUILD STALE and no code agent RUNNING -> compile the main build now (make build)" in out, "last code agent done + stale build -> 'compile now'")
	open(os.path.join(out_dir, ".build-stamp"), "w").write("")
	rc, out = run("agent-done", "coder-20261208", env=env)
	ok("BUILD STALE" not in out, "fresh build -> no hint")

# ---- group 5: context-cap hook --check dry run ----
HOOKP = os.path.join(P, "session-master-kit", "context-cap-hook.py")
def transcript(path, ctx, side=False):
	"""Write a transcript at PATH whose last usage is CTX tokens (sidechain when SIDE)."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(json.dumps({"type": "user", "isSidechain": side}) + "\n")
		f.write(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": ctx - 10}}}) + "\n")
	return path
a = transcript(os.path.join(T, "tr", "sess", "subagents", "agent-a1.jsonl"), 210000, True)
rc, out = run("--check", a, script=HOOKP)
ok(rc == 0 and "WOULD FIRE level 1" in out, "context-cap --check: sub-agent at 210k -> WOULD FIRE level 1")
a2 = transcript(os.path.join(T, "tr", "sess", "subagents", "agent-a2.jsonl"), 320000, True)
rc, out = run("--check", a2, script=HOOKP)
ok(rc == 0 and "level 2" in out, "context-cap --check: 320k (1.6x) -> level 2")
mtr = transcript(os.path.join(T, "tr", "sess.jsonl"), 300000)
rc, out = run("--check", mtr, script=HOOKP)
ok(rc == 1 and "main-session" in out and "would not fire" in out, "context-cap --check: main session never fires")
a3 = transcript(os.path.join(T, "tr", "sess", "subagents", "agent-a3.jsonl"), 90000, True)
rc, out = run("--check", a3, script=HOOKP)
ok(rc == 1 and "would not fire" in out, "context-cap --check: sub-agent under the cap -> would not fire")
r = subprocess.run([sys.executable, "-I", HOOKP], input=json.dumps({"session_id": "sess", "transcript_path": mtr, "agent_id": "a1",
                    "hook_event_name": "PostToolUse"}).encode(), stdout=subprocess.PIPE, env=dict(BASE, CLAUDE_MASTER_DIR=os.path.join(T, "cc")))
ok(b"CONTEXT CAP" in r.stdout, "hook input from inside a sub-agent (agent_id + main transcript_path) fires on the agent's own transcript")

# ---- group 7: main-session context hook (every user message) ----
MCH = os.path.join(P, "session-master-kit", "main-context-hook.py")
# Group 6 claims a provider. Its independent routing notice must not affect context-only assertions.
context_state = os.path.join(T, "main-context-state")
context_env = dict(BASE, SESSION_MASTER_DIR=context_state, CLAUDE_MASTER_DIR=context_state)
def mhook(tp, **extra):
	"""Run the main-session context hook for transcript TP; return its stdout."""
	d = dict({"session_id": "sess", "transcript_path": tp, "hook_event_name": "UserPromptSubmit"}, **extra)
	return subprocess.run([sys.executable, "-I", MCH], input=json.dumps(d).encode(), stdout=subprocess.PIPE, env=context_env, timeout=150, check=True).stdout.decode()
m1 = transcript(os.path.join(T, "tr", "m1.jsonl"), 100000)	# Claude default: hard 150k, no soft limit
ok(mhook(m1) == "", "main-context: 100k -> no output")
rc, out = run("--check", m1, script=MCH, env=context_env)
ok(rc == 0 and "100k" in out and "-> ok" in out, "main-context --check: 100k -> ok (exit 0)")
m2 = transcript(os.path.join(T, "tr", "m2.jsonl"), 120000)
ok(mhook(m2) == "", "main-context: 120k -> no output (no soft limit)")
m3 = transcript(os.path.join(T, "tr", "m3.jsonl"), 310000)
o = mhook(m3)
ok("TIME FOR NEW SESSION!" in o and json.loads(o)["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit", "main-context: 310k -> banner rule")
ok(mhook(m3, agent_id="a1") == "", "main-context: hook inside a sub-agent -> no output")
ok(mhook(a2) == "", "main-context: sub-agent transcript -> no output")
rc, out = run("--check", m3, script=MCH)
ok(rc == 2 and "HARD" in out, "main-context --check: 310k -> HARD (exit 2)")
for f in ("examples/hooks/claude.settings.hooks.example.json", "examples/hooks/claude.settings.hooks.windows.example.json"):
	ok("/hook.sh\\\" main-context" in json.dumps(json.load(open(os.path.join(P, f), encoding="utf-8"))["hooks"].get("UserPromptSubmit", [])), f + " has the UserPromptSubmit entry")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

#!/usr/bin/env python3
"""Pre-compaction guard: handover fresh -> allow; stale over the hard limit -> CRITICAL line, one Stop block, PreCompact block;
under the limit -> allow; stop_hook_active -> no second block; missing files -> fail open. Run: python3 -I tests/default/test-kit-precompact-guard.py [KIT_ROOT]"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="kitguard-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
os.makedirs(os.path.join(PROJ, "docs"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
KIT = os.path.join(PROJ, "session-master-kit")
STATE = os.path.join(TMP, "state")
os.makedirs(STATE)
with open(os.path.join(KIT, "session-master-config.json"), "w") as f:
	json.dump({"state_dir": STATE, "main_context": {"hard": 100000}, "precompact_guard": {"memory_dir": "mem"}, "handover_file": "docs/handover.md"}, f)
HANDOVER = os.path.join(PROJ, "docs", "handover.md")
MEM = os.path.join(PROJ, "mem")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8")
ENV.pop("PRECOMPACT_GUARD_OFF", None)
bad = 0


def transcript(ctx):
	"""Write a transcript whose last turn reads CTX cache tokens; return its path."""
	p =os.path.join(TMP, "t%d.jsonl" % ctx)
	with open(p, "w") as f:
		f.write(json.dumps({"type": "assistant", "message": {"model": "claude-x", "usage": {"input_tokens": 1, "cache_read_input_tokens": ctx, "cache_creation_input_tokens": 0}}}) + "\n")
	return p


def hook(cmd, payload):
	"""Run master.py CMD with PAYLOAD on stdin; return (exit code, stdout)."""
	r =subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), cmd], input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=PROJ, timeout=300)
	return r.returncode, r.stdout.decode()


def check(name, ok):
	"""Print PASS or FAIL for the check NAME and count a failure."""
	global bad
	bad += not ok
	print("PASS" if ok else "FAIL", name)


def reset(handover_age, mem_age=0):
	"""Remove the guard state; the handover/memory files get an mtime HANDOVER_AGE s ago."""
	for n in os.listdir(STATE):
		if n.startswith("precompact-guard"):
			os.remove(os.path.join(STATE, n))
	os.makedirs(MEM, exist_ok=True)
	for p in (HANDOVER, os.path.join(MEM, "m.md")):
		open(p, "w").write("x")
		os.utime(p, (time.time() - handover_age,) * 2)


def payload(ctx, event, **kw):
	"""Build a hook payload for EVENT with a transcript of CTX tokens, plus KW fields."""
	return dict({"session_id": "S1", "hook_event_name": event, "transcript_path": transcript(ctx)}, **kw)


def blocked(out):
	"""Return True when the hook output is a block decision."""
	try:
		return json.loads(out).get("decision") == "block"
	except ValueError:
		return False


# under the limit: nothing, state untouched
reset(500)
check("under the limit: prompt silent", "CRITICAL" not in hook("prompt-hook", payload(50000, "UserPromptSubmit"))[1])
check("under the limit: precompact allows", not blocked(hook("event-hook", payload(50000, "PreCompact", trigger="auto"))[1]))
# first crossing at 120k with an old handover: CRITICAL on the prompt, Stop blocks once, PreCompact blocks
reset(500)
rc, out = hook("prompt-hook", payload(120000, "UserPromptSubmit", prompt="hi"))
check("over the limit + stale: prompt CRITICAL line", rc == 0 and "CRITICAL: write handover, reference docs, memory BEFORE compaction" in out)
check("crossing stored", json.load(open(os.path.join(STATE, "precompact-guard.json")))["session_id"] == "S1")
check("over the limit + stale: stop blocks", blocked(hook("stop-hook", payload(120000, "Stop", stop_hook_active=False))[1]))
check("stop_hook_active: no second block", not blocked(hook("stop-hook", payload(120000, "Stop", stop_hook_active=True))[1]))
for trig in ("auto", "manual"):
	rc, out = hook("event-hook", payload(120000, "PreCompact", trigger=trig))
	check("precompact %s blocked" % trig, rc == 0 and blocked(out) and "CRITICAL" in json.loads(out)["reason"])
# handover rewritten but memory not: still blocked, names the memory
open(HANDOVER, "w").write("new")
out = hook("event-hook", payload(120000, "PreCompact", trigger="auto"))[1]
check("handover fresh, memory stale: blocked for memory", blocked(out) and "memory" in out and "handover docs" not in out)
# both fresh -> allow everywhere
open(os.path.join(MEM, "m.md"), "w").write("new")
check("fresh: precompact allows", not blocked(hook("event-hook", payload(120000, "PreCompact", trigger="auto"))[1]))
check("fresh: stop allows", not blocked(hook("stop-hook", payload(120000, "Stop", stop_hook_active=False))[1]))
check("fresh: prompt silent", "CRITICAL" not in hook("prompt-hook", payload(120000, "UserPromptSubmit"))[1])
# fail open: other session is master, sub-agent, missing transcript, missing handover, garbage state
reset(500)
json.dump({"session_id": "OTHER", "name": "x"}, open(os.path.join(STATE, "master.json"), "w"))
check("other session is master: allow", not blocked(hook("event-hook", payload(120000, "PreCompact", trigger="auto"))[1]))
os.remove(os.path.join(STATE, "master.json"))
check("sub-agent: allow", not blocked(hook("event-hook", payload(120000, "PreCompact", trigger="auto", agent_id="a1"))[1]))
check("missing transcript: allow", not blocked(hook("event-hook", {"session_id": "S1", "hook_event_name": "PreCompact", "transcript_path": "/nonexistent"})[1]))
open(os.path.join(STATE, "precompact-guard.json"), "w").write("{garbage")
check("garbage state file: still blocks stale (recrossing)", blocked(hook("event-hook", payload(120000, "PreCompact", trigger="auto"))[1]))
os.remove(HANDOVER)
check("missing handover file: allow", not blocked(hook("event-hook", payload(120000, "PreCompact", trigger="auto"))[1]))
reset(500)
ENV["PRECOMPACT_GUARD_OFF"] = "1"
check("PRECOMPACT_GUARD_OFF=1: allow", not blocked(hook("event-hook", payload(120000, "PreCompact", trigger="auto"))[1]))
del ENV["PRECOMPACT_GUARD_OFF"]
# context falls under the limit after a compaction: record cleared
reset(500)
hook("prompt-hook", payload(120000, "UserPromptSubmit"))
hook("prompt-hook", payload(20000, "UserPromptSubmit"))
check("under the limit again: crossing cleared", not os.path.exists(os.path.join(STATE, "precompact-guard.json")))
# files written after the request that passed the limit, but before the first hook call over it, are fresh
def turns(*rows, now=None):
	"""Write a transcript of (seconds ago, context) requests, oldest first; return the PreCompact payload for it."""
	now = time.time() if now is None else now
	p = os.path.join(TMP, "turns.jsonl")
	with open(p, "w") as f:
		for ago, ctx in rows:
			f.write(json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - ago)),
			                    "message": {"model": "claude-x", "usage": {"input_tokens": 1, "cache_read_input_tokens": ctx}}}) + "\n")
	return {"session_id": "S1", "hook_event_name": "PreCompact", "transcript_path": p, "trigger": "auto"}


reset(100)
crossing_clock = int(time.time())
check("written after the crossing request: allow", not blocked(hook("event-hook", turns((300, 90000), (200, 101000), (50, 120000), now=crossing_clock))[1]))
check("crossing time = first request over the limit", json.load(open(os.path.join(STATE, "precompact-guard.json")))["crossed_ts"] == crossing_clock - 200)
reset(250)
check("written before the crossing request: blocked", blocked(hook("event-hook", turns((300, 90000), (200, 101000), (50, 120000)))[1]))
reset(250)
check("an earlier run over the limit does not count", blocked(hook("event-hook", turns((400, 150000), (300, 30000), (200, 101000)))[1]))
# Generated state must be current even when the guard blocks the turn.
ENV.update(HOME=TMP, SESSION_MASTER_SESSION_ID="S1")
reset(500)
note = "Manual\n<!-- smk:live -->\nold\n<!-- /smk:live -->\n"
for command, event in (("claim", None), ("stop-hook", "Stop"), ("event-hook", "PreCompact")):
	with open(HANDOVER, "w") as f:
		f.write(note)
	os.utime(HANDOVER, (time.time() - 500,) * 2)
	if event:
		rc, out = hook(command, payload(120000, event))
		check(event + " still requires manual rewrite", blocked(out))
	else:
		rc = subprocess.call([sys.executable, "-I", tkit.kit_path("master", folder=KIT), "claim", "test"], env=ENV, cwd=PROJ)
	with open(HANDOVER) as f:
		current = f.read()
	check(command + " refreshed", rc == 0 and "Agents:" in current and "old" not in current)

shutil.rmtree(TMP, ignore_errors=True)
print("ALL OK" if not bad else "%d FAILED" % bad)
sys.exit(1 if bad else 0)

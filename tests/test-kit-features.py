#!/usr/bin/env python3
"""Session-master kit 9.1.0 feature tests, any OS (Python 3.8+, stdlib only): VERSION, stats, agent-done tokens from the ledger,
doc-search, context-cap hook (agent vs main transcripts), claude fixtures from test-kit-fixture.py.
Usage: python3 test-kit-features.py KIT_FOLDER_OR_ZIP"""
import json, os, shutil, subprocess, sys, tempfile, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = sys.argv[1]
T = tempfile.mkdtemp(prefix="kit91-")
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
if os.path.isdir(SRC):
	shutil.copytree(SRC, P, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
else:
	zipfile.ZipFile(SRC).extractall(P)
TR = os.path.join(T, "tr")
ST = os.path.join(T, "state")
BASE = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, CLAUDE_TRANSCRIPTS_DIR=TR, CLAUDE_SESSION_PID=str(os.getpid()),
            MASTER_NO_CAFFEINE="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"), PYTHONIOENCODING="utf-8")
for k in ("CONTEXT_CAP_TOKENS", "CONTEXT_CAP_OFF"):
	BASE.pop(k, None)
TOOLS = os.path.join(P, "tools", "session-master")
PY = sys.executable
fails = 0


def ok(cond, what):
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def run(script, *args, inp=None, env=None, cwd=None):
	r = subprocess.run([PY, "-I", os.path.join(TOOLS, script)] + list(args), input=inp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
	                   env=env or BASE, cwd=cwd or P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def fixture(ctx):
	shutil.rmtree(TR, ignore_errors=True)
	subprocess.run([PY, "-I", os.path.join(HERE, "test-kit-fixture.py"), TR, str(ctx)], check=True)


# ---- VERSION ----
v1 = open(os.path.join(P, "VERSION"), encoding="utf-8").read().strip()
v2 = open(os.path.join(TOOLS, "VERSION"), encoding="utf-8").read().strip()
import re as _re
ok(v1 == v2 and _re.fullmatch(r"\d+\.\d+\.\d+", v1) is not None, "VERSION files (kit root, tools/session-master) equal, MAJOR.MINOR.PATCH")
rc, out = run("master.py", "version")
ok(rc == 0 and out.strip() == v1, "master.py version prints the VERSION file")
ok(("## " + v1 + " ") in open(os.path.join(P, "CHANGELOG.md"), encoding="utf-8").read() and ("**Version " + v1 + "**") in open(os.path.join(P, "README.md"), encoding="utf-8").read(), "CHANGELOG + README name the VERSION")
ok("version" in run("master.py", "--help")[1] and "stats" in run("master.py", "--help")[1], "usage lists version + stats")

# ---- stats ----
fixture(160000)
rc, out = run("master.py", "stats")
ok(rc == 0 and "stats: session sess1 req=3" in out and "OVER 150k: 1" in out, "stats: record + summary lines (session + agent over 150k)")
ledger = os.path.join(ST, "session-stats.jsonl")
rows = [json.loads(l) for l in open(ledger, encoding="utf-8")]
ok(len(rows) == 2 and {r["kind"].split(":")[0] for r in rows} == {"session", "agent"}, "stats ledger has 1 session row + 1 agent row in the kit state dir")
ag = [r for r in rows if r["kind"] != "session"][0]
ok(ag["peak_context"] == 159900 and ag["requests"] == 3 and ag["tools"]["Read"]["calls"] == 3, "stats: agent peak context / requests / tool calls")
rc, out = run("master.py", "stats")
ok(len([l for l in open(ledger, encoding="utf-8")]) == 2, "stats rerun replaces rows (still 2)")
rc, out = run("master.py", "stats", "agent-tokens", "abc123")
ok(out.strip() == "1815 claude-test", "stats agent-tokens abc123 = input + cache_creation + output")
rc, out = run("master.py", "stats", "summary")
ok(rc == 0 and "transcripts 2" in out, "stats summary")
rc, out = run("master.py", "stats", "show")
ok(rc == 0 and "peak_ctx=160k" in out, "stats show")

# ---- claim runs stats; agent-done takes tokens from the ledger ----
env2 = dict(BASE, CLAUDE_MASTER_DIR=os.path.join(T, "state2"))
rc, out = run("master.py", "claim", "tester", env=env2)
ok(rc == 0 and "MASTER = tester" in out and "stats: session sess1" in out, "claim prints the stats summary")
ok(os.path.exists(os.path.join(T, "state2", "session-stats.jsonl")), "claim recorded the ledger")
open(os.path.join(P, "docs", "agent-status", "job-a.md"), "w").write("Hard rules read: docs/hard-rules.md\n- step\n")
hook = {"tool_name": "Agent", "tool_input": {"description": "job a", "prompt": "Read docs/hard-rules.md first. Status file: docs/agent-status/job-a.md"},
        "tool_response": {"status": "async_launched", "agentId": "abc123"}}
run("master.py", "agent-hook", inp=json.dumps(hook).encode(), env=env2)
rc, out = run("master.py", "agent-done", "job-a", env=env2)
ok(rc == 0 and "1,815 tokens from the stats ledger" in out and "claude-test" in out, "agent-done without --tokens uses the stats ledger")
rc, out = run("master.py", "tokens", env=env2)
ok("1,815" in out or "1815" in out, "tokens report shows the ledger line")
rc, out = run("master.py", "agent-done", "job-none", env=env2)
ok(rc == 0 and "marked done" in out and "tokens" not in out.split("marked done")[1].split("\n")[0], "agent-done of an unknown agent: no tokens, no failure")
rc, out = run("master.py", "agent-done", "job-a", "--tokens", "42", "--model", "m", "--kind", "k", env=env2)
ok("42 tokens, m, k" in out, "agent-done --tokens still wins")
env3 = dict(BASE, CLAUDE_MASTER_DIR=os.path.join(T, "state3"), CLAUDE_TRANSCRIPTS_DIR=os.path.join(T, "nothing"))
rc, out = run("master.py", "claim", "t3", env=env3)
ok(rc == 0 and "MASTER = t3" in out, "claim without any transcript still works (stats best effort)")
rc, out = run("master.py", "stats", env=env3)
ok(rc == 0, "stats without transcripts exits 0")

# ---- doc-search ----
os.makedirs(os.path.join(P, "docs", "topics"), exist_ok=True)
open(os.path.join(P, "AGENTS.md"), "w").write("# Rules\n\n## Deploy\nAlways run deploy-staging.sh before a release. The cat is orange.\n")
open(os.path.join(P, "docs", "topics", "db.md"), "w").write("# Database\n\n## Migrations\nRun `migrate --apply` once per release; never edit a migration after merging.\n\n## Backups\nNightly dump goes to the vault bucket.\n" + "filler line\n" * 200)
open(os.path.join(P, "docs", "agent-status", "x.md"), "w").write("# status\nxyzzyplugh only here\n")
rc, out = run("doc-search.py", "index")
ok(rc == 0 and "indexed" in out and "chunks" in out, "doc-search index")
rc, out = run("doc-search.py", "q", "how do I apply a migration", cwd=os.path.join(P, "docs"))
ok("migrate --apply" in out and "db.md" in out, "doc-search q finds the section (run from a sub folder)")
rc, out = run("doc-search.py", "q", "xyzzyplugh")
ok("no match" in out, "doc-search excludes docs/agent-status/")
rc, out = run("doc-search.py", "section", "db.md", "Backups")
ok("vault bucket" in out, "doc-search section")
rc, out = run("doc-search.py", "toc", "db.md")
ok("Migrations" in out and "Backups" in out, "doc-search toc")
rc, out = run("doc-search.py", "stats")
ok(os.path.join(ST, "rag") in out and "chunks" in out, "doc-search db is in the kit state dir")
open(os.path.join(P, "docs", "topics", "new.md"), "w").write("# New\n\nzebrafish handling rules\n")
rc, out = run("doc-search.py", "q", "zebrafish")
ok("zebrafish handling" in out, "doc-search q re-indexes changed files automatically")
json.dump({"doc_search": {"globs": ["AGENTS.md"], "exclude": []}}, open(os.path.join(P, ".claude", "session-master.json"), "w"))
rc, out = run("doc-search.py", "stats")
rc, out = run("doc-search.py", "index")
rc, out = run("doc-search.py", "q", "migration")
ok("no match" in out, "doc-search honours doc_search.globs in .claude/session-master.json")
os.remove(os.path.join(P, ".claude", "session-master.json"))

# ---- context-cap hook ----
hk = "context-cap-hook.py"
agent_tp = os.path.join(TR, "sess1", "subagents", "agent-abc123.jsonl")
main_tp = os.path.join(TR, "sess1.jsonl")


def cap(data, state, **env):
	e = dict(BASE, CLAUDE_MASTER_DIR=os.path.join(T, state))
	e.update(env)
	rc, out = run(hk, inp=(data if isinstance(data, bytes) else json.dumps(data).encode()), env=e)
	return rc, out.strip()


fixture(160000)
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1", "hook_event_name": "PostToolUse"}, "cap1")
msg = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
ok(rc == 0 and "CONTEXT CAP:" in msg and "160k" in msg and "status file" in msg, "cap hook: agent transcript 160k > 150k -> finish message")
ok(json.loads(out)["hookSpecificOutput"]["hookEventName"] == "PostToolUse", "cap hook: output names the hook event")
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap1")
ok(rc == 0 and out == "", "cap hook: warns only once at the cap")
fixture(240000)
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap1")
ok("CONTEXT CAP EXCEEDED" in out and "STOP NOW" in out, "cap hook: stronger message at 1.5x (240k)")
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap1")
ok(out == "", "cap hook: strong message only once")
rc, out = cap({"transcript_path": main_tp, "session_id": "sess1"}, "cap2")
ok(rc == 0 and out == "", "cap hook: MAIN session transcript (isSidechain false) is never capped")
rc, out = cap({"transcript_path": main_tp, "session_id": "sess1", "agent_id": "abc123"}, "cap3")
ok("CONTEXT CAP" in out, "cap hook: agent_id in the hook input -> the agent's own transcript is measured")
rc, out = cap({"transcript_path": main_tp, "session_id": "sess1", "agent_id": "nosuch"}, "cap4")
ok(rc == 0 and out == "", "cap hook: unknown agent_id -> silent (never measures the main file)")
shutil.copy(agent_tp, os.path.join(TR, "other.jsonl"))
rc, out = cap({"transcript_path": os.path.join(TR, "other.jsonl"), "session_id": "x"}, "cap5")
ok("CONTEXT CAP" in out, "cap hook: transcript outside subagents/ but isSidechain=true -> agent")
fixture(50000)
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap6")
ok(rc == 0 and out == "", "cap hook: agent under the cap -> silent")
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap7", CONTEXT_CAP_TOKENS="40000")
ok("CONTEXT CAP" in out and "cap 40k" in out, "cap hook: CONTEXT_CAP_TOKENS overrides the cap")
fixture(240000)
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap8", CONTEXT_CAP_OFF="1")
ok(rc == 0 and out == "", "cap hook: CONTEXT_CAP_OFF=1")
rc, out = cap(b"garbage", "cap9")
ok(rc == 0 and out == "", "cap hook: fails open on garbage input")
json.dump({"context_cap": {"tokens": 300000}}, open(os.path.join(P, ".claude", "session-master.json"), "w"))
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap10")
ok(rc == 0 and out == "", "cap hook: config context_cap.tokens (300k) -> 240k is below")
os.remove(os.path.join(P, ".claude", "session-master.json"))
for f in ("settings.hooks.example.json", "settings.hooks.windows.example.json", "settings.context-cap.example.json", "settings.context-cap.windows.example.json"):
	try:
		d = json.load(open(os.path.join(P, f), encoding="utf-8"))
		ok("context-cap-hook.py" in json.dumps(d) if "context-cap" in f else True, "valid JSON: " + f)
	except Exception as ex:
		ok(False, "valid JSON: %s (%s)" % (f, ex))

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "SOME FAILED (%d)" % fails)
sys.exit(1 if fails else 0)

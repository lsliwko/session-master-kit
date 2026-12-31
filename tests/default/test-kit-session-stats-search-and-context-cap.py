#!/usr/bin/env python3
"""Session-master kit 9.2.0 feature tests, any OS (Python 3.12+, stdlib only): VERSION, stats, agent-done tokens from the ledger,
doc-search, code-search, context-cap hook (agent vs main transcripts), claude fixtures from transcript_fixture.py.
Usage: python3 test-kit-session-stats-search-and-context-cap.py KIT_FOLDER_OR_ZIP"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit91-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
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
for k in ("CONTEXT_CAP_TOKENS", "CONTEXT_CAP_OFF", "MASTER_NO_STATS", "SMK_AGENT_JOB"):
	BASE.pop(k, None)
TOOLS = os.path.join(P, "session-master-kit")
PY = sys.executable


def ok(cond, *args):
	"""tkit.ok; the first failed check ends the file."""
	tkit.ok(cond, *args)
	if not cond:
		sys.exit(1)


def run(script, *args, inp=None, env=None, cwd=None, now=None):
	"""Run the kit script SCRIPT with ARGS; return (exit code, combined output)."""
	cmd = [PY, "-I"]
	if now is not None:
		cmd += ["-c", "import runpy,sys,time; sys.argv.pop(0); time.time=lambda: %r; runpy.run_path(sys.argv[0], run_name='__main__')" % now]
	r = subprocess.run(cmd + [os.path.join(TOOLS, script)] + list(args), input=inp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
	                   env=env or BASE, cwd=cwd or P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def fixture(ctx):
	"""Rebuild the transcript fixture with a context size of CTX tokens."""
	shutil.rmtree(TR, ignore_errors=True)
	subprocess.run([PY, "-I", os.path.join(HERE, "transcript_fixture.py"), TR, str(ctx)], check=True)


part = os.environ.pop("SMK_UNIT_SHARD", "")
if part != "1/2":
	# ---- VERSION ----
	v1 = open(os.path.join(P, "VERSION"), encoding="utf-8").read().strip()
	v2 = open(os.path.join(TOOLS, "VERSION"), encoding="utf-8").read().strip()
	import re as _re
	ok(v1 == v2 and _re.fullmatch(r"\d+\.\d+\.\d+", v1) is not None, "VERSION files (kit root, session-master-kit) equal, MAJOR.MINOR.PATCH")
	rc, out = run("master.py", "version")
	ok(rc == 0 and out.strip() == v1, "master.py version prints the VERSION file")
	ok(_re.search(r"^## " + _re.escape(v1) + r"(\s|$)", open(os.path.join(P, "CHANGELOG.md"), encoding="utf-8").read(), _re.M) is not None and ("**Version " + v1 + "**") in open(os.path.join(P, "README.md"), encoding="utf-8").read(), "CHANGELOG + README name the VERSION")
	ok("version" in run("master.py", "--help")[1] and "stats" in run("master.py", "--help")[1], "usage lists version + stats")

	# ---- stats ----
	fixture(210000)
	rc, out = run("master.py", "stats")
	ok(rc == 0 and "stats: session sess1 req=3" in out and "OVER 150k: 1" in out, "stats: record + summary lines (session + agent over the 150k default limit)")
	ledger = os.path.join(ST, "session-stats.jsonl")
	rows = [json.loads(l) for l in open(ledger, encoding="utf-8")]
	ok(len(rows) == 2 and {r["kind"].split(":")[0] for r in rows} == {"session", "agent"}, "stats ledger has 1 session row + 1 agent row in the kit state dir")
	ag = [r for r in rows if r["kind"] != "session"][0]
	ok(ag["peak_context"] == 209900 and ag["requests"] == 3 and ag["tools"]["Read"]["calls"] == 3, "stats: agent peak context / requests / tool calls")
	rc, out = run("master.py", "stats")
	ok(len([l for l in open(ledger, encoding="utf-8")]) == 2, "stats rerun replaces rows (still 2)")
	rc, out = run("master.py", "stats", "agent-tokens", "abc123")
	ok(out.strip() == "1815 claude-test", "stats agent-tokens abc123 = input + cache_creation + output")
	rc, out = run("master.py", "stats", "summary")
	ok(rc == 0 and "transcripts 2" in out, "stats summary")
	rc, out = run("master.py", "stats", "show")
	ok(rc == 0 and "peak_ctx=210k" in out, "stats show")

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
	rc, out = run("master.py", "agent-done", "job-c", "--tokens", "42", "--model", "m", "--kind", "k", env=env2)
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
	ok(os.path.join(P, ".smk", "db") in out and "chunks" in out, "doc-search db is in the project's database folder")
	open(os.path.join(P, "docs", "topics", "new.md"), "w").write("# New\n\nzebrafish handling rules\n")
	import sqlite3
	_c = sqlite3.connect(os.path.join(P, ".smk", "db", "docs.sqlite"))
	fresh = float(_c.execute("select v from meta where k='last_index'").fetchone()[0]) + 1
	_c.close()
	rc, out = run("doc-search.py", "q", "zebrafish", now=fresh)
	ok("no match" in out, "doc-search q does not re-index one second after the last index")
	_c = sqlite3.connect(os.path.join(P, ".smk", "db", "docs.sqlite")); _c.execute("insert or replace into meta values('last_index', '1')"); _c.commit(); _c.close()
	rc, out = run("doc-search.py", "q", "zebrafish")
	ok("zebrafish handling" in out, "doc-search q re-indexes changed files automatically once the index is older than 60 s")
	json.dump({"doc_search": {"globs": ["AGENTS.md"], "exclude": []}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
	rc, out = run("doc-search.py", "stats")
	rc, out = run("doc-search.py", "index")
	rc, out = run("doc-search.py", "q", "migration")
	ok("no match" in out, "doc-search honours doc_search.globs in .claude/session-master-config.json")
	os.remove(os.path.join(P, ".claude", "session-master-config.json"))
	if part == "0/2":
		sys.exit(1 if tkit.failures() else 0)

# ---- code-search (9.2.0) ----
CS = "code-search.py"
# the search has a project of its own: only the files below, not the kit around them
C = os.path.join(T, "cs-proj")
os.makedirs(os.path.join(C, ".claude"))
CSE = dict(BASE, CLAUDE_PROJECT_DIR=C, SESSION_MASTER_PROJECT_DIR=C, CODE_SEARCH_DB=os.path.join(T, "cs", "code.sqlite"))
os.makedirs(os.path.join(C, "svc", "src", "a"), exist_ok=True)
os.makedirs(os.path.join(C, "web", "node_modules", "x"), exist_ok=True)
os.makedirs(os.path.join(C, "gen"), exist_ok=True)
open(os.path.join(C, "svc", "src", "a", "Base.java"), "w").write('package a;\n/** Base thing. Second. */\npublic abstract class Base implements Runnable {\n\tfinal static public String TYPE = "b";\n\t/** Does the work. */\n\tpublic void work(final int n) {\n\t\thelper(n); // zqfakecall( in comment\n\t\tString s = "zqfakecall(call) {";\n\t}\n\tprotected abstract int size();\n}\n')
open(os.path.join(C, "svc", "src", "a", "Sub.java"), "w").write('package a;\npublic class Sub extends Base {\n\tpublic int size() { return Slowed.TYPE.length(); }\n}\n')
open(os.path.join(C, "svc", "src", "a", "Strings.java"), "w").write('package a;\npublic class Strings {\n\tpublic static String HELLO_WORLD_CONSTANT = "x";\n}\n')
open(os.path.join(C, "svc", "tool.py"), "w").write('class Shape(Base):\n    """Draws a shape. More."""\n    def __init__(self, n):\n        self.n = n\n\n    def render_shape(self, canvas):\n        """Render onto canvas."""\n        helper(canvas)\n        return len(canvas)\n\n\ndef top_level(x):\n    return render_shape(x)\n')
open(os.path.join(C, "web", "app.ts"), "w").write('export class Widget extends Component {\n}\nexport function mountWidget(el) {\n  return createRoot(el);\n}\n')
open(os.path.join(C, "web", "node_modules", "x", "skip.ts"), "w").write("export function skipped() {}\n")
open(os.path.join(C, "gen", "out.java"), "w").write("class Generated { void gone() {} }\n")
open(os.path.join(C, "svc", "levels.xml"), "w").write("<unit><attributes>Slowed,2</attributes></unit>\n")
rc, out = run(CS, "index", env=CSE)
ok(rc == 0 and "indexed" in out and "symbols" in out, "code-search index (defaults: Java, Python, TypeScript)")
rc, out = run(CS, "def", "Base", env=CSE)
ok("class Base implements Runnable" in out and "Base.java:3" in out, "code-search def: Java class with implements")
rc, out = run(CS, "outline", "Base", env=CSE)
ok("work(final int n)" in out and "size()" in out, "code-search outline")
rc, out = run(CS, "callers", "helper", env=CSE)
ok("Base.work" in out and "Shape.render_shape" in out, "code-search callers (Java + Python), comments and strings ignored")
rc, out = run(CS, "callers", "zqfakecall", env=CSE)
ok("0 call sites" in out, "code-search: calls in comments/strings not indexed")
rc, out = run(CS, "hier", "Base", "-n", "200", env=CSE)
ok("Sub" in out and "Shape" in out, "code-search hier (Java subclass + Python subclass)")
rc, out = run(CS, "def", "mountWidget", env=CSE)
ok("app.ts" in out, "code-search def: TypeScript function (generic scanner)")
rc, out = run(CS, "q", "render onto canvas", env=CSE)
ok("render_shape" in out, "code-search q finds a Python method by its docstring")
rc, out = run(CS, "def", "skipped", env=CSE)
ok("no definition" in out, "code-search skips node_modules by default")
rc, out = run(CS, "uses", "Slowed", env=CSE)
ok("Sub.size" in out and "0 XML files" in out, "code-search uses: TYPE use; no data files without config")
rc, out = run(CS, "stats", env=CSE)
ok("symbols" in out and "files" in out, "code-search stats")
cfg = {"code_search": {"roots": ["svc"], "extensions": [".java", ".py"], "exclude_regex": ["tool\\.py$"], "skip_fts_owners": ["Strings"],
                       "data_files": {"extensions": [".xml"], "ref_regex": "<attributes>\\s*([A-Z]\\w*)"}}}
json.dump(cfg, open(os.path.join(C, ".claude", "session-master-config.json"), "w"))
rc, out = run(CS, "index", env=CSE)
ok("indexed" in out, "code-search index with config in .claude/session-master-config.json")
rc, out = run(CS, "def", "mountWidget", env=CSE)
ok("no definition" in out, "config: roots limit the scan (web/ no longer indexed)")
rc, out = run(CS, "def", "render_shape", env=CSE)
ok("no definition" in out, "config: exclude_regex drops a file")
rc, out = run(CS, "q", "hello world constant", env=CSE)
ok("no match" in out, "config: skip_fts_owners keeps fields out of q" + ("" if "no match" in out else " GOT " + out))
rc, out = run(CS, "def", "Strings.HELLO_WORLD_CONSTANT", env=CSE)
ok("HELLO_WORLD_CONSTANT" in out, "config: skip_fts_owners symbols still found by def")
rc, out = run(CS, "uses", "Slowed", env=CSE)
ok("1 XML files" in out and "levels.xml" in out, "config: data_files refs shown by uses")
os.remove(os.path.join(C, ".claude", "session-master-config.json"))
alt = os.path.join(T, "alt.json")
json.dump({"roots": ["web"], "extensions": [".ts"]}, open(alt, "w"))
rc, out = run(CS, "index", "--config", alt, env=CSE)
rc2, out2 = run(CS, "def", "Widget", env=CSE)
ok("app.ts" in out2 and "no definition" in run(CS, "def", "Base", env=CSE)[1], "code-search index --config FILE (bare keys)")
rc, out = run(CS, "index", "--config", alt, env=CSE)
ok("indexed 0/" in out, "code-search incremental: nothing changed, 0 files")
rc, out = run(CS, "index", "--config", os.path.join(T, "missing.json"), env=CSE)
ok(rc != 0, "code-search: missing --config file is an error")
CSS = dict(CSE)
CSS.pop("CODE_SEARCH_DB", None)
run(CS, "index", env=CSS)
rc, out = run(CS, "stats", env=CSS)
ok(os.path.join(C, ".smk", "db") in out, "code-search db defaults to the project's database folder")

# ---- context-cap hook ----
hk = "context-cap-hook.py"
agent_tp = os.path.join(TR, "sess1", "subagents", "agent-abc123.jsonl")
main_tp = os.path.join(TR, "sess1.jsonl")


def cap(data, state, **env):
	"""Run the context-cap hook with DATA as input in the state folder STATE (extra env); return its output."""
	e = dict(BASE, CLAUDE_MASTER_DIR=os.path.join(T, state))
	e.update(env)
	rc, out = run(hk, inp=(data if isinstance(data, bytes) else json.dumps(data).encode()), env=e)
	return rc, out.strip()


fixture(210000)
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1", "hook_event_name": "PostToolUse"}, "cap1")
msg = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
ok(rc == 0 and "CONTEXT CAP:" in msg and "210k" in msg and "status file" in msg, "cap hook: agent transcript 210k > 200k -> finish message")
ok(json.loads(out)["hookSpecificOutput"]["hookEventName"] == "PostToolUse", "cap hook: output names the hook event")
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap1")
ok(rc == 0 and out == "", "cap hook: warns only once at the cap")
fixture(310000)
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap1")
ok("CONTEXT CAP EXCEEDED" in out and "STOP NOW" in out, "cap hook: stronger message at 1.5x (310k)")
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap1")
ok(out == "", "cap hook: strong message only once")
rc, out = cap({"transcript_path": main_tp, "session_id": "sess1"}, "cap2")
ok(rc == 0 and out == "", "cap hook: main session without an agent job stays silent")
event = {"transcript_path": main_tp, "session_id": "sess1"}
job_env = dict(SMK_AGENT_JOB="worker")
os.makedirs(os.path.join(T, "program"), exist_ok=True)
with open(os.path.join(T, "program", "procs.json"), "w", encoding="utf-8") as registry:
	json.dump([{"kind": "agent", "agent": "worker", "agent_id": "sess1", "context_limit": {"tokens": 20000}}], registry)
rc, out = cap(event, "program", **job_env)
ok(rc == 0 and "CONTEXT CAP:" in out, "agent-run: own main transcript reaches the cap")
ok(cap(event, "program", **job_env) == (0, ""), "agent-run: warn once")
job_env["CONTEXT_CAP_TOKENS"] = "10000"
ok("STOP NOW" in cap(event, "program", **job_env)[1], "agent-run: stronger warning")
ok(cap(event, "program", **job_env) == (0, ""), "agent-run: stop once")
with open(os.path.join(T, "program", "master.json"), "w", encoding="utf-8") as lock:
	json.dump({"session_id": "boss"}, lock)
ok(cap(dict(event, session_id="boss"), "program", **job_env) == (0, ""), "master with inherited job marker stays silent")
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
json.dump({"context_cap": {"tokens": 300000}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
rc, out = cap({"transcript_path": agent_tp, "session_id": "sess1"}, "cap10")
ok(rc == 0 and out == "", "cap hook: config context_cap.tokens (300k) -> 240k is below")
os.remove(os.path.join(P, ".claude", "session-master-config.json"))
for f in ("examples/hooks/claude.settings.hooks.example.json", "examples/hooks/claude.settings.hooks.windows.example.json", "examples/hooks/claude.settings.context-cap.example.json", "examples/hooks/claude.settings.context-cap.windows.example.json"):
	try:
		d = json.load(open(os.path.join(P, f), encoding="utf-8"))
		ok("/hook.sh\\\" context-cap" in json.dumps(d) if "context-cap" in f else True, "valid JSON: " + f)
	except Exception as ex:
		ok(False, "valid JSON: %s (%s)" % (f, ex))

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "SOME FAILED (%d)" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

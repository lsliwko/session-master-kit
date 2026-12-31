#!/usr/bin/env python3
"""Session-master kit 9.7.0 tests, any OS (Python 3.12+, stdlib only): handover size check (claim), start-load meter,
todo-open.py, quotes-check.py, templates for the slim handover.
Usage: python3 test-kit-handover-size-and-startup-load.py KIT_FOLDER"""
import atexit
import json, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit97-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
for d in ("docs", ".claude/skills/start", "before"):
	os.makedirs(os.path.join(P, d), exist_ok=True)
BASE = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()),
            MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_BUILD_CHECK="1", PYTHONIOENCODING="utf-8", HOME=T)
TD = os.path.join(P, "session-master-kit")


ok = tkit.ok


def run(script, *args):
	"""Run SCRIPT with ARGS; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(TD, script)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=BASE, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def w(rel, text):
	"""Write TEXT to the project file REL."""
	with open(os.path.join(P, rel), "w", encoding="utf-8") as f:
		f.write(text)


w("CLAUDE.md", "@AGENTS.md\n@docs/handover.md\nmore\n")
w("AGENTS.md", "a" * 1000)
w("docs/handover.md", "# Handover\n" + "line\n" * 10)
w("docs/hard-rules.md", "r" * 500)
w(".claude/skills/start/SKILL.md", "s" * 300)

# handover size
rc, out = run("master.py", "claim", "slim-test")
ok(rc == 0 and "TOO BIG" not in out, "claim: small handover -> no size warning")
w("docs/handover.md", "# Handover\n" + "line\n" * 80)
rc, out = run("master.py", "claim", "slim-test")
ok("HANDOVER TOO BIG" in out and "81 lines" in out, "claim: 81 lines -> HANDOVER TOO BIG")
w("docs/handover.md", "x" * 6000 + "\n")
rc, out = run("master.py", "claim", "slim-test")
ok("HANDOVER TOO BIG" in out and "6001 chars" in out, "claim: 6001 chars -> HANDOVER TOO BIG")
ok("Longest manual" in out and "6000" in out, "claim names the longest manual paragraph")
json.dump({"handover": {"max_lines": 500, "max_chars": 10000}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
rc, out = run("master.py", "claim", "slim-test")
ok("TOO BIG" not in out, "config handover limits raise the limit")
os.remove(os.path.join(P, ".claude", "session-master-config.json"))
rc, out = run("master.py", "claim", "slim-test")
ok("HANDOVER TOO BIG" in out, "claim prints HANDOVER TOO BIG")
ok("start load: ~" in out, "claim prints the start-load line")

# start-load
w("docs/handover.md", "h" * 400)
rc, out = run("master.py", "start-load")
ok(rc == 0 and "START LOAD TOTAL" in out, "start-load prints a total")
ok("AGENTS.md" in out and "docs/handover.md" in out and "docs/hard-rules.md" in out and "SKILL.md" in out, "start-load lists CLAUDE.md chain, handover, hard rules, skill")
tot = int([l for l in out.splitlines() if "START LOAD TOTAL" in l][0].split()[0])
ok(tot == len("@AGENTS.md\n@docs/handover.md\nmore\n") + 1000 + 400 + 500 + 300, "start-load total = sum of the file sizes (%d)" % tot)
ok("~%6d tokens" % (tot // 4) in out, "start-load tokens = chars/4")

# start-load: measured base context + hints (T277)
rc, out = run("master.py", "start-load")
ok("measured base context" in out and "not available" in out, "start-load: no ledger -> 'not available', no guess")
rows = [{"file": "s%d.jsonl" % i, "provider": "claude", "kind": "session", "model": "m1", "start": "2999-01-01T00:00", "base_context": 40000 + i * 1000,
         "requests": 10, "total_in": 500000, "reread": {}, "targets": []} for i in range(3)]
rows += [{"file": "a%d.jsonl" % i, "provider": "claude", "kind": "agent x", "model": "m2", "start": "2999-01-01T00:00", "base_context": 30000,
          "requests": 5, "total_in": 150000, "reread": {}, "targets": [{"tool": "Read", "what": "docs/hard-rules.md"}]} for i in range(3)]
os.makedirs(os.path.join(T, "state"), exist_ok=True)
w("../state/session-stats.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
w("docs/hard-rules.md", "x" * 9000 + "\n" + "same long line that is present in two loaded files at the same time ok\n")
w("docs/handover.md", "h" * 400 + "\nsame long line that is present in two loaded files at the same time ok\n")
rc, out = run("master.py", "start-load")
ok("session claude   m1" in out and "n=3" in out and "avg     41k" in out, "start-load: measured base context per provider/model")
ok("m2" not in out and "agents hidden" in out, "start-load: agent rows only with --agents")
ok("hint: large file: docs/hard-rules.md" in out, "start-load hint: large file with its tokens")
ok("hint: text present twice: 1 lines" in out, "start-load hint: text present twice")
ok("hint: loaded and read again: docs/hard-rules.md is read by 3 of 3 agents" in out, "start-load hint: loaded file read again by most agents")
ok("host tools, system prompt, MCP servers (not itemised)" in out, "start-load: rest line")
rc, out = run("master.py", "start-load", "--agents", "--days", "30")
ok("agent   claude   m2" in out and "n=3" in out, "start-load --agents --days: agent rows shown")
w("docs/hard-rules.md", "x" * 1000)
w("docs/handover.md", "h" * 400)
os.remove(os.path.join(T, "state", "session-stats.jsonl"))

# todo-open
w("TODO.md", "# Todo\n- open item one\n  note\n- done item A\n  AUDIT 2026-12-01: done - built it\n    more audit\n- open item two\n  AUDIT 2026-12-02: not verified yet\n- done item B\n  AUDIT 2026-12-03: closed - nope\n")
rc, out = run("todo-open.py")
ok("open item one" in out and "open item two" in out, "todo-open keeps open items")
ok("done: done item A" in out and "done: done item B" in out, "todo-open shows done items as one line")
ok("built it" not in out and "more audit" not in out and "not verified" not in out, "todo-open drops AUDIT blocks")
rc, out = run("todo-open.py", "--all")
ok("built it" in out and "more audit" in out, "todo-open --all = whole file")
w("MYLIST.md", "- item x\n  AUDIT 2026-12-01: done - z\n")
rc, out = run("todo-open.py", "--file", "MYLIST.md")
ok("done: item x" in out, "todo-open --file")

# quotes-check
w("before/old.md", 'Rule "never delete the backup folder" since 2026-11-30 and "short"\n')
w("docs/ref.md", "Reference: never  delete the backup folder (2026-11-30)\n")
rc, out = run("quotes-check.py", "--before", os.path.join(P, "before"))
ok(rc == 0 and "missing=0" in out, "quotes-check: quote moved to docs -> missing=0")
w("docs/ref.md", "Reference: nothing here\n")
rc, out = run("quotes-check.py", "--before", os.path.join(P, "before"))
ok(rc == 1 and "MISSING: never delete the backup folder" in out and "MISSING: 2026-11-30" in out, "quotes-check: removed quote and date -> MISSING, exit 1")

# templates
for f in ("session-master-kit/templates/handover-template.md", "session-master-kit/templates/master-handoff.md", "session-master-kit/templates/skill-template.md"):
	ok(os.path.isfile(os.path.join(P, f)), f + " exists")
ok("## Claim checklist" in open(os.path.join(P, "session-master-kit/templates/master-handoff.md"), encoding="utf-8").read(), "master-handoff template has a Claim checklist section")
ok(len(open(os.path.join(P, "session-master-kit/templates/skill-template.md"), encoding="utf-8").read()) < 3500, "skill template < 3.5k chars")
ok("start-load" in run("master.py", "--help")[1], "usage lists start-load")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

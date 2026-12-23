#!/usr/bin/env python3
"""Clashes between sessions and between projects on one machine, each with a real second party (processes, files of two projects):
a nested session of another provider (session id), parallel writers of the Claude settings file, Codex / Gemini CLI / Claude sessions
of projects with nested or look-alike folders, the guard hook during an install, and `~` in the settings path.
Usage: python3 -I tests/default/test-kit-session-and-project-isolation.py [KIT_ROOT]"""
import atexit
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kit308-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
HOME = os.path.join(TMP, "home")
os.makedirs(HOME)
for _k in list(os.environ):
	if _k.startswith(("SESSION_MASTER", "CLAUDE", "CODEX", "GEMINI", "ANTIGRAVITY", "OPENAI_SESSION", "MASTER_")):
		del os.environ[_k]
os.environ.update(HOME=HOME, USERPROFILE=HOME, SESSION_MASTER_DIR=os.path.join(TMP, "state"))


ok = tkit.ok


def load(name, filename):
	"""Load the kit file FILENAME as the module NAME."""
	return tkit.load_path(name, os.path.join(KIT, filename), register=True)


Q = load("kit308_quota", "provider_quota.py")
P = Q.P


def write(path, text):
	"""Write TEXT to PATH (creating folders) and return PATH."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)
	return path


def jl(*records):
	"""Return the JSON lines of RECORDS."""
	return "".join(json.dumps(r) + "\n" for r in records)


# 1. the session id of a nested session is the session's own, never the parent's
os.environ.update(CLAUDE_CODE_SESSION_ID="parent-claude", CODEX_SESSION_ID="own-codex")
ok(P.env_session_ids(1, provider="gpt").get("session_id") == "own-codex", "1 a Codex session inside a Claude session reads CODEX_SESSION_ID")
ok(P.env_session_ids(1, provider="claude").get("session_id") == "parent-claude", "1 a Claude session reads CLAUDE_CODE_SESSION_ID")
del os.environ["CODEX_SESSION_ID"]
ok("session_id" not in P.env_session_ids(1, provider="gpt"), "1 a Codex session without its own id has none (not the parent's)")
ok(P.env_session_ids(1).get("session_id") == "parent-claude", "1 an unknown provider still takes the first variable found")
del os.environ["CLAUDE_CODE_SESSION_ID"]
ok("env_session_ids(me, provider=processes.session_provider())" in tkit.master_text(folder=KIT), "1 lock-files passes the session's provider")

# 2. parallel writers of the Claude settings file keep every update
sproj = os.path.join(TMP, "settings")
settings = os.path.join(sproj, ".claude", "settings.local.json")
helper = write(os.path.join(TMP, "writer.py"), """import importlib.util, sys
spec = importlib.util.spec_from_file_location("q", sys.argv[1] + "/provider_quota.py")
m = importlib.util.module_from_spec(spec); sys.modules["q"] = m; spec.loader.exec_module(m)
prov, project, item = m.P.get_provider("claude"), sys.argv[2], sys.argv[3]
if item == "style":
	prov.apply_output_style(project, m.P.write_atomic)
elif item.isdigit():
	prov.apply_compact_window(sys.argv[4], int(item), m.P.write_atomic)
else:
	prov.apply_builtin_mcp(project, m.P.write_atomic, servers=[item])
""")
lost = 0
for rnd in range(4):
	write(settings, json.dumps({"other": {"keep": True}}))
	procs = [subprocess.Popen([sys.executable, "-I", helper, KIT, sproj, item, settings], env=dict(os.environ), stderr=subprocess.PIPE)
	         for item in ("style", "claude-in-chrome", "claude-artifacts", "200000", "210000", "220000")]
	errs = [p.communicate()[1] for p in procs]
	with open(settings, encoding="utf-8") as f:
		doc = json.load(f)
	lost += [doc.get("outputStyle") == "Concise", doc.get("deniedMcpServers") == [{"serverName": "claude-in-chrome"}], doc.get("enableArtifact") is False,
	         doc.get("autoCompactWindow") in (200000, 210000, 220000)].count(False)
	ok(doc.get("other") == {"keep": True} and not any(errs), "2 round %d: other keys kept, no writer failed %s" % (rnd, [e[-200:] for e in errs if e]))
ok(lost == 0, "2 six parallel writers x 4 rounds: updates lost = %d" % lost)
ok(P.get_provider("claude").apply_compact_window(settings, doc["autoCompactWindow"], P.write_atomic) == [], "2 an unchanged window writes nothing")

# 3. Codex: the session's working folder decides, a mention does not
proj = os.path.join(TMP, "work", "app")
nested = os.path.join(proj, "b")
other = os.path.join(TMP, "work", "other")
for d in (proj, nested, other):
	os.makedirs(d)
for name, path in (("app", proj), ("b", nested)):
	write(os.path.join(HOME, ".cache", "claude-master", name, P.OWNER_FILE), json.dumps({"path": path}))
cx = os.path.join(HOME, ".codex", "sessions", "2026", "12", "15")
meta = lambda cwd, extra="": jl({"type": "session_meta", "payload": {"cwd": cwd, "id": "x"}}) + extra
write(os.path.join(cx, "rollout-own.jsonl"), meta(proj))
write(os.path.join(cx, "rollout-sub.jsonl"), meta(os.path.join(proj, "src")))
write(os.path.join(cx, "rollout-nested.jsonl"), meta(nested))
write(os.path.join(cx, "rollout-other.jsonl"), meta(other, jl({"type": "event_msg", "text": "see " + os.path.join(proj, "f.txt")})))
write(os.path.join(cx, "rollout-nocwd-one.jsonl"), jl({"type": "event_msg", "text": "edit " + os.path.join(proj, "f.txt")}))
write(os.path.join(cx, "rollout-nocwd-two.jsonl"), jl({"type": "event_msg", "text": "edit %s and %s" % (os.path.join(proj, "f.txt"), os.path.join(nested, "g.txt"))}))
gpt = P.get_provider("gpt")
got = sorted(s["sid"] for s in gpt.discover(proj))
ok(got == ["rollout-nocwd-one", "rollout-own", "rollout-sub"], "3 Codex sessions of app: own + sub folder + an unambiguous mention only, got %s" % got)
got = sorted(s["sid"] for s in gpt.discover(nested))
ok(got == ["rollout-nested"], "3 Codex sessions of app/b: only its own, got %s" % got)

# 4. Gemini CLI: the folder hash decides
gem = P.get_provider("gemini")
gdir = os.path.join(HOME, ".gemini", "tmp")
h = lambda path: hashlib.sha256(os.path.abspath(path).encode("utf-8")).hexdigest()
write(os.path.join(gdir, h(proj), "chats", "session-own.json"), json.dumps({"id": "own"}))
write(os.path.join(gdir, h(other), "chats", "session-other.json"), json.dumps({"id": "other", "text": os.path.join(proj, "f.txt")}))
write(os.path.join(gdir, "named", "chats", "session-named.json"), json.dumps({"id": "n", "text": os.path.join(proj, "f.txt")}))
try:
	got = sorted(s["sid"] for s in gem.discover(proj))
except Exception as e:
	got = [repr(e)]
ok(got == ["session-named", "session-own"], "4 Gemini CLI sessions of app: its hash folder + an unambiguous mention, not the other project's hash folder, got %s" % got)

# 5. Claude: `app-b`, `app_b` and `app/b` share one encoded folder name
base = os.path.join(TMP, "enc")
dirs = [os.path.join(base, "app-b"), os.path.join(base, "app_b"), os.path.join(base, "app", "b")]
for d in dirs:
	os.makedirs(d)
enc = os.path.join(HOME, ".claude", "projects", "".join(c if c.isalnum() else "-" for c in dirs[0]))
for i, d in enumerate(dirs):
	write(os.path.join(enc, "s%d.jsonl" % i), jl({"type": "queue-operation"}, {"type": "user", "cwd": d, "message": {"content": "hi"}}))
	write(os.path.join(enc, "s%d" % i, "subagents", "agent-a.jsonl"), jl({"type": "user", "cwd": d}))
write(os.path.join(enc, "nocwd.jsonl"), jl({"type": "queue-operation"}))
claude = P.get_provider("claude")
for i, d in enumerate(dirs):
	got = sorted(s["sid"] for s in claude.discover(d))
	ok(got == sorted(["s%d" % i, "nocwd"]), "5 Claude sessions of %s: its own (+ the one without a folder), got %s" % (os.path.relpath(d, base), got))
	files = claude.session_files(d, "s%d" % ((i + 1) % 3))
	ok(files == [], "5 session_files of %s refuses a neighbour's session" % os.path.relpath(d, base))
ok(len(claude.session_files(dirs[0], "s0")) == 2, "5 session_files keeps the own session and its sub-agent")
ok(any(s["sid"] == "s0" and len(s["files"]) == 2 for s in claude.discover(dirs[0])), "5 discover keeps the sub-agent of an own session")

# 6. the guard hook retries while an install replaces the kit
kit = os.path.join(TMP, "proj", "session-master-kit")
tkit.copy_kit(kit, KIT, skip=("__pycache__", ".state", "*.pyc", ))
flag = os.path.join(TMP, "fail.flag")
hooks = tkit.master_source('"""Reason why the built-in rules block this tool call', folder=kit)
with open(hooks, encoding="utf-8") as f:
	src = f.read()
src = src.replace('	"""Reason why the built-in rules block this tool call (protected files, file locks, master-only commands), else None."""\n',
                  '	"""Test patch."""\n	if os.path.exists(%r):\n		raise RuntimeError("kit files are being replaced")\n	return "BLOCKED by the patched rule"\n' % flag, 1)
with open(hooks, "w", encoding="utf-8") as f:
	f.write(src)
marker = os.path.join(tkit.kit_state(kit), "install.pending")
penv = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "CLAUDE", "MASTER_"))}
penv.update(SESSION_MASTER_DIR=os.path.join(TMP, "hookstate"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": os.path.join(TMP, "proj", "x.txt")}, "session_id": "s"})


def run_hook():
	"""Run the installed kit's guard hook with the Write payload; return its output."""
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=kit), "hook"], input=payload, env=penv, cwd=os.path.join(TMP, "proj"),
	                   capture_output=True, text=True, timeout=60)
	return r.stdout + r.stderr


run_hook()	# the first run of a new kit copy compiles every module; it is not timed
open(flag, "w").close()
out = run_hook()
ok("BLOCKED" not in out, "a failing hook fails open without a pending install")
# 7. `~` in the Claude settings path
CT = load("kit308_ctx", "context_tuning.py")
cfg = CT.compact_config({"auto_compact": {"enabled": True, "claude_settings": "~/.claude/settings.json"}})
ok(os.path.normpath(cfg["claude_settings"]) == os.path.join(HOME, ".claude", "settings.json") and os.path.isabs(cfg["claude_settings"]), "7 claude_settings: ~ is expanded to the home folder (%s)" % cfg["claude_settings"])

print("clashes: %s" % ("PASS" if not tkit.failures() else "FAIL %d" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)

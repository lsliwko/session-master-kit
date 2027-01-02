#!/usr/bin/env python3
"""Session-master kit 10.0.0 tests, any OS (Python 3.12+, stdlib only), temp folders and a temp HOME:
install into <project>/session-master-kit/ (fresh, dry run, upgrade keeps project files), project found from the script location,
config in the kit folder (+ older .claude/ location, precedence), config state_dir, messages, tooling.brief_write, helper scripts
(todo-open, agent-brief-hook) with the kit-folder config, migrate from tools/session-master/ (plugins, briefs, config, forwarders,
same output through old and new paths, import through a forwarder, settings hint and --update-settings, idempotent), migrate a fork.
Usage: python3 test-kit-install-migration-and-config.py KIT_FOLDER_OR_ZIP"""
import atexit
import hashlib, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kit10-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
KIT = os.path.join(T, "kit")
if os.path.isdir(SRC):
	shutil.copytree(SRC, KIT, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "briefs", "plugins", "session-master-config.json"))
	shutil.copytree(os.path.join(SRC, "session-master-kit", "tools", "plugins"), os.path.join(KIT, "session-master-kit", "tools", "plugins"),
	                ignore=shutil.ignore_patterns("__pycache__"))	# kit files, not a project's plugins
else:
	zipfile.ZipFile(SRC).extractall(KIT)
KM = os.path.join(KIT, "session-master-kit", "master.py")
HOME = os.path.join(T, "home")
os.makedirs(HOME)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "MASTER_"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
           MASTER_NO_PLUGINS="0", PYTHONIOENCODING="utf-8")


ok = tkit.ok


def run(script, *args, stdin=None, cwd=None, env=None):
	"""Run SCRIPT with ARGS; return (exit code, stdout, stderr)."""
	r = fixture_cli.run([sys.executable, "-I", script] + list(args), input=stdin.encode() if stdin else None, stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=env or ENV, cwd=cwd or T, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace").replace("\r\n", "\n"), r.stderr.decode("utf-8", "replace")


def project(name):
	"""Create a temp project folder NAME with git, .claude and agent-status folders and return its path."""
	p = os.path.join(T, name)
	for d in (".git", ".claude", os.path.join("docs", "agent-status")):
		os.makedirs(os.path.join(p, d), exist_ok=True)
	return p


def tree_hash(root):
	"""Return a SHA-256 over the file names and contents below ROOT, without the kit's compiled-code cache (.state/pycache)."""
	h = hashlib.sha256()
	for r, ds, fs in sorted(os.walk(root)):
		if r.endswith(os.path.join(".state", "pycache")):
			continue
		ds.sort()
		for f in sorted(fs):
			p = os.path.join(r, f)
			h.update(os.path.relpath(p, root).encode())
			with open(p, "rb") as fh:
				h.update(fh.read())
	return h.hexdigest()


def wjson(p, d):
	"""Write D as JSON to P, creating the folder."""
	os.makedirs(os.path.dirname(p), exist_ok=True)
	with open(p, "w", encoding="utf-8") as f:
		json.dump(d, f, indent=1)


def read(p):
	"""Return the text of the file P."""
	with open(p, encoding="utf-8") as f:
		return f.read()


# ---- 1. install
PROVIDER_SKILL_PATHS = (
	".claude/skills/handover-session-master/SKILL.md",
	".agents/skills/handover-session-master/SKILL.md",
	".opencode/skills/handover-session-master/SKILL.md",
	".aider/handover-session-master.md",
	".github/skills/handover-session-master/SKILL.md",
	".kiro/skills/handover-session-master/SKILL.md",
    ".kimi-code/skills/handover-session-master/SKILL.md",
)
R = project("repo")
settings_path = os.path.join(HOME, ".cache", "claude-master", "repo", "general-settings.json")
rc, out, err = run(KM, "install", R, "--dry-run")
ok("would enable claude, gpt, ollama" in out and not os.path.exists(settings_path), "preview shows provider choices without saving")
ok(rc == 0 and "would copy session-master-kit/master.py" in out and len(re.findall(r"would create (?!docs/|tools/)", out)) == 2 * len(PROVIDER_SKILL_PATHS) + 3	# and the self-compaction files
   and not os.path.exists(os.path.join(R, "session-master-kit")) and not any(os.path.exists(os.path.join(R, p)) for p in PROVIDER_SKILL_PATHS),
   "install --dry-run lists 14 skill files for 12 providers and the self-compaction files, writes nothing")
rc, codex_hint, err = run(KM, "install", R, "--dry-run", env=dict(ENV, SESSION_MASTER_PROVIDER="gpt"))
ok(rc == 0 and "templates/hooks.codex.example.json" in codex_hint and ".codex/hooks.json" in codex_hint and "/hooks" in codex_hint,
   "Codex install guidance points to its native hook file and trust review")
rc, out, err = run(KM, "install", R)
print("install exit", rc, *err.splitlines()[-10:], sep="\n", flush=True)
M = os.path.join(R, "session-master-kit", "master.py")
ok(rc == 0 and all(os.path.isfile(os.path.join(R, p)) for p in PROVIDER_SKILL_PATHS)
   and all("<!-- Generated by session-master-kit " in read(os.path.join(R, p)) for p in PROVIDER_SKILL_PATHS),
   "install creates marked takeover instructions for all 12 providers")
ok(rc == 0 and os.path.isfile(M) and os.path.isfile(os.path.join(R, "session-master-kit", "VERSION"))
   and os.path.isfile(os.path.join(R, "session-master-kit", "templates", "brief-template.md"))
   and os.path.isfile(os.path.join(R, "session-master-kit", "templates", "hooks.codex.example.json"))
   and os.path.isfile(os.path.join(R, "session-master-kit", "templates", "hooks.claude.example.json"))
   and all(os.path.isfile(os.path.join(R, "session-master-kit", "templates", name)) for name in
           ("hooks.antigravity.example.json", "hooks.cursor.example.json", "hooks.windsurf.example.json", "hooks.copilot.example.json"))
   and os.path.isfile(os.path.join(R, "session-master-kit", "session-procs.py")), "install puts scripts, VERSION, provider hook templates/ into <project>/session-master-kit/")
SEEDED = os.path.join(R, "session-master-kit", "session-master-config.json")
ok(sorted(n for n in os.listdir(os.path.join(R, "session-master-kit", "plugins")) if n != "__pycache__") == ["master_orchestrate.py", "project_checks.py"] and not os.path.exists(os.path.join(R, "session-master-kit", "briefs"))
   and json.loads(read(SEEDED))["tooling"] == {"questions_file": "docs/tasks/open-questions.md", "tasks_file": "docs/tasks/open-tasks.md"},
   "install creates no briefs/ and switches on master_orchestrate and project_checks only; the configuration of a new project places the lists")
os.remove(SEEDED)	# the checks below are about a project without these settings
settings = json.loads(read(settings_path))
rules = settings["provider_rules"]
ok(settings["enabled_providers"] == ["claude", "gpt", "ollama"] and settings["follow_master_only"] is False
   and set(rules) == {"claude", "gpt", "gemini", "opencode", "copilot"}
   and [rules["gpt"].get(key) for key in ("master_context", "master_soft", "agent_context")] == [272000, None, 120000]
   and settings["quota_thresholds"] == {"warn_below_pct": 5, "block_below_pct": 2, "skip_exhausted": True}
   and settings["ollama_embed_model"] == "qwen3-embedding:4b-q8_0", "fresh install seeds provider rules, limits, quota and embeddings")
ok(set(settings["model_tiers"]) == {"gpt", "gemini", "opencode", "copilot"}
   and all(set(row) == {"top", "mid", "light", "deep"} for row in settings["model_tiers"].values())
   and settings["model_tiers"]["gpt"]["mid"] == "gpt-6.2-sol", "new projects get four model tiers independent of the installer's local model")
ok(sorted(os.listdir(os.path.join(R, "tools"))) == ["README.md", "jobs"] and not os.path.exists(os.path.join(R, "templates")),
   "install writes only the starter files below tools/ and no root templates/ directory")
rc, out, err = run(M, "install", R)
ok(rc == 2 and "kit folder itself" in err, "install into the kit folder it runs from is refused (exit 2)")
rc, out, err = run(KM, "install", os.path.join(T, "nope"))
ok(rc == 2, "install into a missing folder: exit 2")
rc, out, err = run(M, "version")
ok(rc == 0 and out.strip() == read(os.path.join(KIT, "VERSION")).strip(), "installed master.py prints the kit VERSION")

# ---- 2. project from the script location (cwd elsewhere, CLAUDE_PROJECT_DIR elsewhere)
other = project("elsewhere")
env2 = dict(ENV, CLAUDE_PROJECT_DIR=other)
rc, out, err = run(M, "q-add", "--title", "loc", "where am I?", cwd=other, env=env2)
ok(rc == 0 and os.path.isfile(os.path.join(R, "docs", "open-questions.md")) and not os.path.exists(os.path.join(other, "docs", "open-questions.md")),
   "project = the folder above session-master-kit/, whatever the cwd or $CLAUDE_PROJECT_DIR")
STATE0 = os.path.join(HOME, ".cache", "claude-master", "repo")
rc, out, err = run(M, "agent-add", "--from", "me", "job-a", "x", "--status", "docs/agent-status/job-a.md")
ok(rc == 0 and os.path.isfile(os.path.join(STATE0, "procs.json")), "default state dir ~/.cache/claude-master/<project folder name>")

# ---- 3. config in the kit folder, older .claude/ location, precedence, state_dir
KCFG = os.path.join(R, "session-master-kit", "session-master-config.json")
LCFG = os.path.join(R, ".claude", "session-master-config.json")
wjson(LCFG, {"state_dir": os.path.join(T, "st-legacy")})
run(M, "agent-add", "--from", "me", "job-b", "x", "--status", "docs/agent-status/job-b.md")
ok(os.path.isfile(os.path.join(T, "st-legacy", "procs.json")), "older .claude/session-master-config.json is still read (state_dir)")
wjson(KCFG, {"state_dir": os.path.join(T, "st-kit")})
run(M, "agent-add", "--from", "me", "job-c", "x", "--status", "docs/agent-status/job-c.md")
ok(os.path.isfile(os.path.join(T, "st-kit", "procs.json")) and '"job-c"' not in read(os.path.join(T, "st-legacy", "procs.json")),
   "session-master-kit/session-master-config.json wins over .claude/session-master-config.json per key")
os.remove(LCFG)
wjson(KCFG, {"state_dir": "state-rel"})
run(M, "agent-add", "--from", "me", "job-d", "x", "--status", "docs/agent-status/job-d.md")
ok(os.path.isfile(os.path.join(R, "state-rel", "procs.json")), "a relative state_dir is relative to the project")
rc, out, err = run(M, "agent-add", "--from", "me", "job-e", "x", "--status", "docs/agent-status/job-e.md",
                   env=dict(ENV, CLAUDE_MASTER_DIR=os.path.join(T, "st-env")))
ok(os.path.isfile(os.path.join(T, "st-env", "procs.json")), "$CLAUDE_MASTER_DIR still wins over config state_dir")

# ---- 4. messages, brief_write, templates and briefs defaults
wjson(KCFG, {"messages": {"inbox_act": "ACT ON {n} NOW", "stop_hook": "ASK WITH A NUMBER", "elected": "{kit}/master.py claim ME"}})
run(M, "post", "--from", "x", "hello")
rc, out, err = run(M, "inbox")
ok("ACT ON 1 NOW" in out, "config messages.inbox_act replaces the inbox line ({n} filled)")
tr = os.path.join(T, "tr.jsonl")
with open(tr, "w", encoding="utf-8") as f:
	f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done.\nShould I ship it?"}]}}) + "\n")
rc, out, err = run(M, "stop-hook", stdin=json.dumps({"transcript_path": tr}))
ok("ASK WITH A NUMBER" in out, "config messages.stop_hook replaces the Stop-hook reminder")
wjson(KCFG, {"messages": {"inbox_act": "BROKEN {nosuchfield}"}})
rc, out, err = run(M, "inbox")
ok(rc == 0 and "then: master.py ack 1" in out, "a message template with an unknown field falls back to the default text")
wjson(KCFG, {})
rc, out, err = run(M, "brief", "job-w", "--no-register")
ok(os.path.isfile(os.path.join(R, "session-master-kit", "briefs", "job-w.md")) and "session-master-kit/briefs/job-w.md" in out,
   "brief writes to session-master-kit/briefs/ by default (template from session-master-kit/templates/)")
wjson(KCFG, {"tooling": {"brief_write": False}})
rc, out, err = run(M, "brief", "job-p", "--no-register")
ok(rc == 0 and "STATUS: DONE" in out and not os.path.exists(os.path.join(R, "session-master-kit", "briefs", "job-p.md")),
   "tooling.brief_write false prints the skeleton and writes no file")
with open(os.path.join(R, "TODO.md"), "w", encoding="utf-8") as f:
	f.write("- open item\n- done item\n  AUDIT 2026-01-01: done - x\n")
rc, out, err = run(os.path.join(R, "session-master-kit", "todo-open.py"), cwd=T, env=dict(ENV, CLAUDE_PROJECT_DIR=other))
ok(rc == 0 and "- open item" in out and "done: done item" in out, "todo-open.py finds the project's TODO.md from the script location")
AB = os.path.join(R, "session-master-kit", "agent-brief-hook.py")
wjson(KCFG, {"hard_rules_file": "docs/RULES.md"})
rc, out, err = run(AB, stdin=json.dumps({"tool_name": "Agent", "tool_input": {"prompt": "Read docs/hard-rules.md first"}}))
ok(rc == 2 and "docs/RULES.md" in err and "session-master-kit/templates/brief-template.md" in err,
   "agent-brief-hook.py reads hard_rules_file from the kit-folder config; block text names the kit template")
rc, out, err = run(AB, stdin=json.dumps({"tool_name": "Agent", "tool_input": {"prompt": "Read docs/RULES.md first\nSTOP AFTER: targeted checks."}}))
ok(rc == 0, "agent-brief-hook.py allows a brief with the configured rules file")
wjson(KCFG, {"hard_rules_file": "docs/RULES.md", "messages": {"brief_hook_blocked": "NEED {rules}"}})
rc, out, err = run(AB, stdin=json.dumps({"tool_name": "Agent", "tool_input": {"prompt": "x"}}))
ok(rc == 2 and err.strip() == "NEED docs/RULES.md", "messages.brief_hook_blocked replaces the block text")
os.remove(KCFG)

# ---- 5. upgrade keeps project-owned files
os.makedirs(os.path.join(R, "session-master-kit", "plugins"), exist_ok=True)
with open(os.path.join(R, "session-master-kit", "plugins", "mine.py"), "w") as f:
	f.write('def register(api):\n\tapi.command("mine", lambda a: print("MINE"))\n')
wjson(KCFG, {"x": 1})
wjson(settings_path, {"follow_master_only": True, "enabled_providers": [], "provider_rules": {"gpt": {"instructions": "Custom"}}})
owned = {p: read(p) for p in (KCFG, settings_path, os.path.join(R, "session-master-kit", "plugins", "mine.py"), os.path.join(R, "session-master-kit", "briefs", "job-w.md"))}
gpt_skill = os.path.join(R, ".agents/skills/handover-session-master/SKILL.md")
gpt_original = read(gpt_skill).replace("docs/tasks/open-tasks.md", "docs/open-tasks.md")	# written while the first install's setting was there
claude_skill = os.path.join(R, ".claude/skills/handover-session-master/SKILL.md")
with open(claude_skill, "w", encoding="utf-8") as f:
	f.write("project-authored skill\n")
empty_skill = os.path.join(R, ".opencode/skills/handover-session-master/SKILL.md")
open(empty_skill, "w").close()
with open(gpt_skill, "w", encoding="utf-8") as f:
	f.write("<!-- Generated by session-master-kit; edits may be replaced on kit upgrade. -->\nlocal generated edit\n")
with open(M, "a", encoding="utf-8") as f:
	f.write("\n# local edit\n")
rc, out, err = run(KM, "install", R)
ok(rc == 0 and "1 updated" in out and "# local edit" not in read(M) and all(read(p) == t for p, t in owned.items())
   and read(gpt_skill) == gpt_original and read(claude_skill) == "project-authored skill\n" and os.path.getsize(empty_skill) == 0
   and "kept    .claude/skills/handover-session-master/SKILL.md" in out and "kept    .opencode/skills/handover-session-master/SKILL.md" in out,
   "upgrade refreshes generated skills and preserves user-authored and empty provider files")
rc, out, err = run(M, "mine")
ok(rc == 0 and out.strip() == "MINE", "a project plugin in session-master-kit/plugins/ loads after the upgrade")

# ---- 6. migrate an older install (tools/session-master/)
R2 = project("old")
OLD = os.path.join(R2, "tools", "session-master")
shutil.copytree(os.path.join(KIT, "session-master-kit"), OLD, ignore=shutil.ignore_patterns("templates"))
os.makedirs(os.path.join(OLD, "plugins"))
with open(os.path.join(OLD, "plugins", "oldplug.py"), "w") as f:
	f.write('"""old plugin"""\ndef register(api):\n\tapi.command("oldcmd", lambda a: print("OLD " + " ".join(a)))\n')
os.makedirs(os.path.join(OLD, "briefs"))
with open(os.path.join(OLD, "briefs", "old-job.md"), "w") as f:
	f.write("brief\n")
with open(os.path.join(OLD, "my-tool.py"), "w") as f:
	f.write("print('project tool')\n")
wjson(os.path.join(R2, ".claude", "session-master-config.json"), {"plugins": {"dirs": ["tools/session-master/plugins"]}, "todo_file": "TODO.md"})
hooks = {"hooks": {"PreToolUse": [{"matcher": "Edit|Write|Bash", "hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/master.py\" hook"}]}],
                   "Stop": [{"hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/master.py\" stop-hook"},
                                       {"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/my-tool.py\""}]}]}}
wjson(os.path.join(R2, ".claude", "settings.json"), hooks)
OM = os.path.join(OLD, "master.py")
rc, out_old, err = run(OM, "plugins", cwd=R2)	# the old layout takes its project from the cwd; the temp folder may lie inside a repository
ok(rc == 0 and "oldplug" in out_old, "old install works before the migration (plugins from tools/session-master/plugins)")
rc, out, err = run(KM, "install", R2, "--no-self-test")
ok(rc == 0 and "OLDER INSTALL found: tools/session-master/" in out, "install names the older install and the migrate command")
ok(not os.path.exists(os.path.join(HOME, ".cache", "claude-master", "old", "general-settings.json")),
   "install before legacy migration preserves the existing default of following the master")
M2 = os.path.join(R2, "session-master-kit", "master.py")
h0 = tree_hash(R2)
rc, out, err = run(M2, "migrate", "--dry-run")
ok(rc == 0 and "forward" in out and "tools/session-master/master.py -> session-master-kit/master.py" in out and tree_hash(R2) == h0,
   "migrate --dry-run lists the moves and changes nothing")
rc, out, err = run(M2, "migrate")
NEWCFG = os.path.join(R2, "session-master-kit", "session-master-config.json")
ok(rc == 0 and os.path.isfile(os.path.join(R2, "session-master-kit", "plugins", "oldplug.py")) and not os.path.exists(os.path.join(OLD, "plugins", "oldplug.py")),
   "migrate moves plugins/ into session-master-kit/plugins/")
ok(os.path.isfile(os.path.join(R2, "session-master-kit", "briefs", "old-job.md")), "migrate moves briefs/ into session-master-kit/briefs/")
cfg = json.loads(read(NEWCFG)) if os.path.isfile(NEWCFG) else {}
ok(cfg.get("plugins", {}).get("dirs") == ["session-master-kit/plugins"] and cfg.get("todo_file") == "TODO.md"
   and not os.path.exists(os.path.join(R2, ".claude", "session-master-config.json")),
   "migrate moves .claude/session-master-config.json into session-master-kit/session-master-config.json, paths into the old folder rewritten")
ok("SESSION-MASTER-KIT FORWARDER" in read(OM) and read(os.path.join(OLD, "my-tool.py")) == "print('project tool')\n"
   and not os.path.exists(os.path.join(OLD, "VERSION")), "kit scripts at the old path are forwarders; project files stay; old VERSION removed")
ok("hint" in out and "--update-settings" in out and "tools/session-master/master.py" in read(os.path.join(R2, ".claude", "settings.json")),
   "without --update-settings the hook paths stay (forwarders keep them working) and a hint is printed")
bk = os.path.join(HOME, ".cache", "claude-master", "old", "migrate-backup")
ok(os.path.isdir(bk) and any("master.py" in fs for _, _, fs in os.walk(bk)), "every replaced file is backed up under <state>/migrate-backup/")
rc_o, o_old, e_old = run(OM, "oldcmd", "a", "b")
rc_n, o_new, e_new = run(M2, "oldcmd", "a", "b")
ok(rc_o == rc_n == 0 and o_old == o_new == "OLD a b\n", "old path (forwarder) and new path give the same output and exit code")
rc_o, o_old, _ = run(OM, "brief-check", "nosuchjob")
rc_n, o_new, _ = run(M2, "brief-check", "nosuchjob")
ok(rc_o == rc_n != 0, "forwarder passes the exit code through (brief-check of a missing brief)")
rc_o, o_old, _ = run(OM, "hook", stdin=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": os.path.join(R2, "x.txt")}}))
ok(rc_o == 0 and o_old == "", "forwarder passes stdin through (hook mode)")
rc_o, o_old, _ = run(OM, "q-add", "--title", "fw", "via forwarder?", cwd=T)
ok(rc_o == 0 and os.path.isfile(os.path.join(R2, "docs", "open-questions.md")), "forwarder: the project is still the one of the new kit folder")
try:
	mod = tkit.load_path("old_master", OM)
	imp_ok = mod.kit_version() == read(os.path.join(KIT, "VERSION")).strip() and os.path.normcase(mod.PROJECT) == os.path.normcase(R2)
except Exception as ex:
	imp_ok = False
	print("import error:", ex)
ok(imp_ok, "importing the old path loads the kit's names (kit_version, PROJECT)")
rc, out, err = run(M2, "migrate", "--update-settings")
st = read(os.path.join(R2, ".claude", "settings.json"))
ok(rc == 0 and "already a forwarder" in out and "session-master-kit/master.py\\\" hook" in st and "tools/session-master/my-tool.py" in st,
   "migrate again: idempotent; --update-settings rewrites kit script paths only")
json.loads(st)
# ---- 7. migrate a forked folder (--from)
R3 = project("fork")
FK = os.path.join(R3, "tools", "master")
os.makedirs(FK)
shutil.copy(os.path.join(KIT, "session-master-kit", "master.py"), os.path.join(FK, "master.py"))
with open(os.path.join(FK, "master.py"), "a") as f:
	f.write("\n# fork edit\n")
with open(os.path.join(FK, "install.py"), "w") as f:
	f.write("print('fork tool')\n")
run(KM, "install", R3, "--no-self-test")
M3 = os.path.join(R3, "session-master-kit", "master.py")
rc, out, err = run(M3, "migrate")
ok(rc == 0 and "nothing to migrate" not in out and "no older install" in out, "migrate without --from ignores a fork folder")
rc, out, err = run(M3, "migrate", "--from", "tools/master")
ok(rc == 0 and "SESSION-MASTER-KIT FORWARDER" in read(os.path.join(FK, "master.py")) and read(os.path.join(FK, "install.py")) == "print('fork tool')\n",
   "migrate --from tools/master: the forked master.py becomes a forwarder, the fork's own tools stay")
rc, out, err = run(os.path.join(FK, "master.py"), "version")
ok(rc == 0 and out.strip() == read(os.path.join(KIT, "VERSION")).strip(), "the fork path now runs the kit master.py")
rc, out, err = run(M3, "migrate", "--from", "nosuch")
ok(rc == 2, "migrate --from a missing folder: exit 2")
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

"""Check the hook warnings of the Context window panel in a disposable project: missing, not trusted and silent hooks."""
import json
import os
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

case = tkit.temp_project("hook-warnings-")
root = Path(case.proj).resolve()
state = Path(case.state).resolve()
state.mkdir()
kit = tkit.copy_kit(root / "session-master-kit")
ok = tkit.ok
os.environ["CODEX_HOME"] = str(root / "codex-home")
os.environ["CLAUDE_CONFIG_DIR"] = str(root / "claude-home")
sys.path.insert(0, str(kit))
_KL = type(sys)("smk_kit_loader")	# as the kit's entry scripts set it up, for the modules of the actions
_KL.__file__ = str(kit / "kit_loader.py")
exec(compile((kit / "kit_loader.py").read_bytes(), _KL.__file__, "exec"), _KL.__dict__)
sys.modules["smk_kit_loader"] = _KL
_KL.install()
from smk.base import flat
flat.KL, flat.KIT = _KL, str(kit)
flat.MASTER = types.SimpleNamespace()	# the dashboard modules load other layers through it
from smk.dashboard import hook_notice, shared
from smk.install import installer, master_hooks

lock = dict(provider="claude", session_id="s1", name="m")
silent = [None]
config = {}
shared.M = types.SimpleNamespace(CONFIG=config, STATE=str(state), PROJECT=str(root), KIT_DIR=str(kit), read_lock=lambda: lock,
                                 hook_beat_path=lambda sid: str(state / "beat"), _submod=lambda name: types.SimpleNamespace(hook_warning=lambda: silent[0]))
shared.P = types.SimpleNamespace(get_provider=installer._PM.provider, iter_providers=installer._PM.providers)


def panel(provider="claude", now=None):
	"""The warnings for a live master of PROVIDER."""
	lock["provider"] = provider
	return hook_notice.warnings(dict(alive=True, provider=provider), now)


def write(rel, data):
	"""Write the JSON DATA to the project file REL."""
	path = root / rel
	path.parent.mkdir(exist_ok=True)
	path.write_text(json.dumps(data), encoding="utf-8")


def template(host):
	"""The hook template of HOST."""
	return json.loads((kit / "templates" / ("hooks.%s.example.json" % host)).read_bytes())


claude, codex = ".claude/settings.json", ".codex/hooks.json"
ok(hook_notice.warnings(dict(alive=False, provider="claude")) == [], "no live master, no warning")
rows = panel()
ok(len(rows) == 1 and "No Claude Code hooks" in rows[0]["title"], "no hook file for the master host", rows)

write(claude, template("claude"))
ok(panel() == [], "complete hooks: nothing is shown", panel())

data = template("claude")
data["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "private-command"}]}]
data["hooks"]["PreToolUse"][0]["hooks"].pop(1)
write(claude, data)
rows = panel()
ok(len(rows) == 1 and "end of a turn" in rows[0]["text"] and "without the master lock" in rows[0]["text"]
   and rows[0]["command"] == "python3 -I session-master-kit/installer.py setup . --provider claude", "missing hooks named with the command", rows)
config["hook_warnings"] = {"ignore": ["stop-hook", "feedback-stop", "claude:write-gate"]}
ok(panel() == [], "hooks left out on purpose are silent", panel())
config["hook_warnings"] = False
ok(panel() == [], "warnings off")
del config["hook_warnings"]

# The command repairs the file and keeps what the project added.
rc, out, err = case.run(kit / "installer.py", "setup", str(root), "--provider", "claude", "--yes")
repaired = (root / claude).read_text(encoding="utf-8")
ok(rc == 0 and "private-command" in repaired and panel() == [], "the setup command repairs and keeps own entries", out + err)

# Older command form, a split matcher and the context cap in place of post-hook.
data = template("claude")
pre = data["hooks"]["PreToolUse"][0]
data["hooks"]["PreToolUse"][0:1] = [dict(pre, matcher="Bash"), dict(pre, matcher="Edit|Write|MultiEdit")]
data["hooks"]["PostToolUse"] = [data["hooks"]["PostToolUse"][0], {"hooks": [{"type": "command",
                                "command": 'python3 -I "$CLAUDE_PROJECT_DIR/session-master-kit/context-cap-hook.py"'}]}]
data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = 'python3 -I "$CLAUDE_PROJECT_DIR/session-master-kit/master.py" session-hook'
write(claude, data)
ok(panel() == [], "equivalent entries count as installed", panel())

# A wider matcher of another host; an incomplete file of a host that is not the master's gets one small line.
data = template("codex")
for event in ("PreToolUse", "PostToolUse"):
	for group in data["hooks"][event]:
		if group["matcher"] == "^spawn_agent$":
			group["matcher"] = "^(collaboration)?spawn_agent$"
write(codex, data)
ok(panel() == [], "a wider matcher covers the kit's one", panel())
ok(installer._merge_hooks(json.loads((root / codex).read_bytes()), template("codex")) == data, "the merge adds no second spawn hook")
data["hooks"]["PostToolUse"] = data["hooks"]["PostToolUse"][:1]
write(codex, data)
rows = panel()
ok(len(rows) == 1 and rows[0]["minor"] and "post-hook" in rows[0]["title"], "other host: a smaller line", rows)

# Codex trust: unknown without a config file, then untrusted, then trusted.
write(codex, template("codex"))
ok(panel("gpt") == [], "no Codex config: trust unknown, nothing shown", panel("gpt"))
(root / "codex-home").mkdir()
config_file = root / "codex-home/config.toml"
config_file.write_text('model = "x"\n', encoding="utf-8")
rows = panel("gpt")
ok(len(rows) == 1 and rows[0]["kind"] == "untrusted" and rows[0]["command"] == "/hooks", "no trust records", rows)
(state / "beat").write_bytes(b"")
ok(panel("gpt") == [], "hooks ran and no record of the file is known: no guess", panel("gpt"))
(state / "beat").unlink()
snake = {"PreToolUse": "pre_tool_use", "PostToolUse": "post_tool_use", "SessionStart": "session_start", "PreCompact": "pre_compact",
         "PostCompact": "post_compact", "UserPromptSubmit": "user_prompt_submit", "Stop": "stop"}
records = ["[hooks.state.%s]\ntrusted_hash = \"sha256:0\"\n" % json.dumps("%s:%s:%d:%d" % (root / codex, snake[event], g, h))
           for event, groups in template("codex")["hooks"].items() for g, group in enumerate(groups) for h in range(len(group["hooks"]))]
config_file.write_text("".join(records), encoding="utf-8")
ok(panel("gpt") == [], "all trusted", panel("gpt"))
config_file.write_text("".join(records[1:]), encoding="utf-8")
rows = panel("gpt")
ok(len(rows) == 1 and "trust 1 hook" in rows[0]["title"] and "hook." in rows[0]["text"], "one hook not trusted", rows)

# Silent hooks: from the maintenance check; files are not read again while nothing changed.
write(claude, template("claude"))
(root / codex).unlink()
folder = Path(installer._PM.provider("claude").transcript_dir(str(root)))
folder.mkdir(parents=True)
(folder / "s1.jsonl").write_bytes(b"{}\n")
calls = []
shared.M._submod = lambda name: types.SimpleNamespace(hook_warning=lambda: calls.append(1) or silent[0])
ok(panel(now=1e10) == [] and len(calls) == 1, "working hooks: nothing", calls)
silent[0] = "hooks of the master session do not run"
(folder / "s1.jsonl").write_bytes(b"{}\n{}\n")
rows = panel(now=1e10 + 100)
ok(len(rows) == 1 and rows[0]["kind"] == "silent" and "Restart" in rows[0]["text"] and len(calls) == 2, "silent hooks", rows)
reads = []
real = master_hooks.hook_status
master_hooks.hook_status = lambda *a, **k: reads.append(1) or real(*a, **k)
for _ in range(3):
	panel(now=1e10 + 101)
ok(reads == [] and len(calls) == 2, "unchanged files are not read again", (reads, calls))
write(claude, template("claude"))
panel(now=1e10 + 102)
ok(reads, "a changed file is read again")

from smk.dashboard import api_panels
api_panels._session_optimization = lambda *a: (None, None)
ok(api_panels._panel_context(dict(master=dict(alive=True, provider="claude")), None)["context"]["hook_warnings"][0]["kind"] == "silent",
   "the Context window panel carries the warnings")
ignore = rows[0].get("ignore", [])
config["hook_warnings"] = {"ignore": ignore}
ok(ignore == ["claude:prompt-hook", "claude:post-hook"] and panel(now=1e10 + 100) == [], "silent hooks can be ignored", rows)
del config["hook_warnings"]
# The Apply button: preview, then apply; only a host name and the preview token come from the page.
from smk.dashboard import api_actions, api_core

(folder / "s1.jsonl").unlink()
silent[0] = None
hook_notice._cache.clear()
api_core._live_snapshot = lambda: dict(master=dict(alive=True, provider=lock["provider"]))
lock["provider"] = "claude"
context = dict(server_id="S1")
page = types.SimpleNamespace(headers={"Host": "127.0.0.1:1", "Origin": "http://127.0.0.1:1"})


def send(fn, handler=page, **body):
	"""(status, data or error text) of the action FN."""
	try:
		return fn(context, dict({"server_id": "S1"}, **body), handler=handler)
	except api_core.ApiError as ex:
		return ex.status, ex.message


preview, apply = api_actions.post_hooks_preview, api_actions.post_hooks_apply
data = template("claude")
data["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "private-command"}]}]
data["hooks"]["PreToolUse"][0]["hooks"].pop(1)
write(claude, data)
before = (root / claude).read_bytes()
config["hook_warnings"] = {"ignore": ["feedback-stop"]}
row = panel()[0]
ok(row["host"] == "claude" and row["apply"] is True, "a missing item can be applied", row)
rc, plan = send(preview, host="claude")
ok(rc == 200 and plan["file"] == claude and sorted((r["event"], r["hooks"]) for r in plan["add"])
   == [("PreToolUse", ["write-gate"]), ("Stop", ["stop-hook"])], "preview by event, the ignored hook left out", plan)
ok((root / claude).read_bytes() == before, "the preview writes nothing")
foreign = types.SimpleNamespace(headers={"Host": "127.0.0.1:1", "Origin": "http://evil.example"})
ok(send(apply, foreign, host="claude", token=plan["token"])[0] == 403, "another origin is refused")
ok(send(apply, types.SimpleNamespace(headers={"Host": "127.0.0.1:1"}), host="claude", token=plan["token"])[0] == 403, "no origin is refused")
ok(send(apply, host="claude", token=plan["token"], server_id="old")[0] == 409, "a page of an earlier server is refused")
ok(send(preview, host="claude", command="rm -rf x")[0] == 400, "no further field from the page")
ok(send(preview, host=["claude"])[0] == 400, "the host is a text")
ok(send(preview, host="claude; rm -rf x")[0] == 409 and send(preview, host="../x")[0] == 409, "only hosts of the fixed list")
ok(send(preview, host="codex")[0] == 409, "a host without a warning is refused")
data["extra"] = 1
write(claude, data)
rc, text = send(apply, host="claude", token=plan["token"])
ok(rc == 409 and "preview again" in text and b"write-gate" not in (root / claude).read_bytes(), "a file changed since the preview", text)
rc, plan = send(preview, host="claude")
before = (root / claude).read_bytes()
rc, done = send(apply, host="claude", token=plan["token"])
after = (root / claude).read_text(encoding="utf-8")
ok(rc == 200 and done["backup"] and (root / done["backup"]).read_bytes() == before and done["backup"] in done["message"], "applied, backup named", done)
ok("private-command" in after and "write-gate" in after and "stop-hook" in after and "feedback-stop" not in after,
   "own entry kept, ignored hook not added", after)
ok(panel() == [], "the warning is gone", panel())
ok(send(apply, host="claude", token=plan["token"])[0] == 409 and (root / claude).read_text(encoding="utf-8") == after, "the second press writes nothing")
del config["hook_warnings"]

# A file the installer cannot merge: its text reaches the page. A new file: no backup. An outside view of the kit: no button.
write(claude, template("claude"))
(root / claude).unlink()
rc, plan = send(preview, host="claude")
ok(rc == 200 and plan["new_file"], "a missing file is previewed as new", plan)
rc, done = send(apply, host="claude", token=plan["token"])
ok(rc == 200 and done["backup"] is None and panel() == [], "a new file is written", done)

# Codex: the trust line follows in the answer; an untrusted-only state has no button.
lock["provider"] = "gpt"
data = template("codex")
data["hooks"]["PostToolUse"] = data["hooks"]["PostToolUse"][:1]
write(codex, data)
rc, plan = send(preview, host="codex")
rc, done = send(apply, host="codex", token=plan["token"])
ok(rc == 200 and "/hooks" in done["message"], "Codex: the answer says /hooks", done)
rows = panel("gpt")
ok(rows and all(not r.get("apply") for r in rows) and rows[0]["kind"] == "untrusted", "not trusted: text only", rows)
ok(send(preview, host="codex")[0] == 409, "not trusted: nothing to apply")
# Apply with further settings files: a missing main file counts as {}; only hooks that no effective file has are offered.
lock["provider"] = "claude"
os.environ["HOME"] = os.environ["USERPROFILE"] = str(root / "user-home")
local = ".claude/settings.local.json"
(root / claude).unlink()
hook_notice._cache.clear()
rc, plan = send(preview, host="claude")
ok(rc == 200 and plan["new_file"], "nothing anywhere: a new file is offered", plan)
write(local, template("claude"))
rc, text = send(apply, host="claude", token=plan["token"])
ok(rc == 409 and not (root / claude).exists(), "an old plan after the local file got the hooks is refused", (rc, text))
ok(panel() == [] and send(preview, host="claude")[0] == 409, "local settings complete: no warning, nothing offered", panel())
data = template("claude")
data["hooks"]["Stop"] = []
write(local, data)
rows = panel()
ok(len(rows) == 1 and "Hooks missing" in rows[0]["title"], "partly in the local file", rows)
rc, plan = send(preview, host="claude")
ok(rc == 200 and plan["new_file"] and [r["event"] for r in plan["add"]] == ["Stop"], "only the uncovered hooks", plan)
rc, done = send(apply, host="claude", token=plan["token"])
ok(rc == 200 and list(json.loads((root / claude).read_bytes())["hooks"]) == ["Stop"] and panel() == [], "only they are written", done)
(root / local).unlink()

# Valid settings without a hooks key.
status = {"type": "command", "command": "my-status"}
write(claude, {"statusLine": status})
rc, plan = send(preview, host="claude")
ok(rc == 200 and "PreToolUse" in [r["event"] for r in plan["add"]], "settings without hooks are previewed", plan)
rc, done = send(apply, host="claude", token=plan["token"])
ok(rc == 200 and json.loads((root / claude).read_bytes())["statusLine"] == status and panel() == [], "the settings of the user stay", done)

# A refused token creates no folder.
import shutil
shutil.rmtree(root / ".claude")
rc, text = send(apply, host="claude", token="stale")
ok(rc == 409 and not (root / ".claude").exists(), "an invalid token creates nothing", (rc, text))

# CLAUDE_CONFIG_DIR: the user settings of the configured folder count, those of the default home do not.
(root / claude).unlink(missing_ok=True)
default_home = root / "user-home/.claude/settings.json"
default_home.parent.mkdir(parents=True, exist_ok=True)
default_home.write_text(json.dumps(template("claude")), encoding="utf-8")
hook_notice._cache.clear()
ok(panel() != [], "full settings in the default home do not count when another folder is configured", panel())
rc, plan = send(preview, host="claude")
ok(rc == 200, "preview with a configured folder", plan)
configured = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
configured.parent.mkdir(parents=True, exist_ok=True)
configured.write_text(json.dumps(template("claude")), encoding="utf-8")
rc, text = send(apply, host="claude", token=plan.get("token", ""))
ok(rc == 409 and not (root / claude).exists(), "an old plan after the configured folder got the hooks is refused", (rc, text))
ok(panel() == [] and send(preview, host="claude")[0] == 409, "configured folder complete: no warning, nothing offered", panel())
sys.exit(bool(tkit.failures()))

"""A master claim refreshes all registered project hook formats and posts a fenced receipt."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

case = tkit.temp_project("claim-hooks-")
root = Path(case.proj).resolve()
kit = tkit.copy_kit(root / "session-master-kit")
master = kit / "master.py"
box = Path(case.state) / "master-inbox.jsonl"
case.env.update(SESSION_MASTER_PROVIDER="gpt", SESSION_MASTER_PROJECT_DIR=str(root), SESSION_MASTER_NO_TASK_LOOP="1")
case.env.pop("MASTER_NO_INBOX_HINT", None)
ok = tkit.ok


def claim(name):
	"""Run a real claim with project plugins disabled and return its receipt."""
	rc, out, err = case.run(master, "claim", name)
	ok(rc == 0 and "Master hook refresh or inbox delivery failed" not in err, "claim " + name, out + err)
	rows = [json.loads(line) for line in box.read_bytes().splitlines()]
	notice = rows[-1]
	ok(notice["from"] == "master-hooks" and notice["to"] == name and notice["fence"] == len(rows),
	   "one addressed hook report per fence")
	if name == "one":
		ok("INBOX: 1 unread post(s) -> master.py inbox" in out.splitlines(),
		   "first claim counts its own hook receipt without attributing it to an older session", out)
	return notice["text"]


first = claim("one")
ok("master.py hook-status" in first, "native receipt points to the read-only diagnostic")
codex = root / ".codex/hooks.json"
ok("installed" in first and "Stop" in first and "UserPromptSubmit" in first, "first claim installs all Codex hooks")
original = json.loads(codex.read_bytes())
stale = json.loads(codex.read_bytes())
del stale["hooks"]["Stop"]
guard = stale["hooks"]["PreToolUse"][0]["hooks"][0]
guard.update(command="python session-master-kit/master.py hook", timeout=77)
stale["hooks"]["UserPromptSubmit"].append({"hooks": [{"command": "keep-local"}]})
stale["extra"] = "local"
before = json.dumps(stale).encode()
codex.write_bytes(before)
bad = root / ".claude/settings.json"
bad.write_bytes(b'{"hooks": {}, "hooks": []}')
second = claim("two")
updated = json.loads(codex.read_bytes())
ok("refreshed" in second and "FAILED" in second and "duplicate JSON key" in second and
   bad.read_bytes() == b'{"hooks": {}, "hooks": []}', "a broken host is reported and left intact without blocking another", second)
ok(updated["hooks"].get("Stop") == original["hooks"]["Stop"] and updated["extra"] == "local" and
   updated["hooks"]["UserPromptSubmit"][-1]["hooks"][0]["command"] == "keep-local" and
   updated["hooks"]["PreToolUse"][0]["hooks"][0] == dict(original["hooks"]["PreToolUse"][0]["hooks"][0], timeout=77),
   "missing and stale commands repaired, custom settings and options preserved")
ok([open(p, "rb").read() for p in tkit.kept(codex, "old", case.env)] == [before], "backup contains exact original bytes")
snapshot = codex.read_bytes()
third = claim("three")
ok("unchanged" in third and snapshot == codex.read_bytes() and len(tkit.kept(codex, "old", case.env)) == 1 and not list(codex.parent.glob("*.bak*")),
   "repeat claims cause no rewrite or duplicate backup")
case.env["SESSION_MASTER_FENCE_TOKEN"] = "1"
rc, out, err = case.run(master, "claim", "stale")
ok(rc != 0 and len(box.read_bytes().splitlines()) == 3, "rejected claim adds no receipt")

installer = tkit.load_path("claim_installer", kit / "installer.py")
from smk.install.master_hooks import hook_status, merge_file
for host, name in installer._HOOK_HOSTS.items():
	provider = installer._PM.provider(name)
	fresh = root / "new" / host
	result = merge_file(fresh, kit, host, provider)
	ok(result.startswith("installed") and merge_file(fresh, kit, host, provider).startswith("unchanged"),
	   "install and recheck " + host)
	if host == "claude":
		path = fresh / provider.hook_file(host)
		settings = json.loads(path.read_bytes())
		group = settings["hooks"]["PreToolUse"][0]
		group["matcher"] += "|NotebookEdit"
		group["hooks"].pop()
		path.write_text(json.dumps(settings), encoding="utf-8")
		merge_file(fresh, kit, host, provider)
		groups = json.loads(path.read_bytes())["hooks"]["PreToolUse"]
		commands = [h["command"] for g in groups for h in g["hooks"]]
		ok(sum(cmd.endswith(" hook") for cmd in commands) == 1 and
		   sum(cmd.endswith(" write-gate") for cmd in commands) == 1, "a broader matcher keeps one write gate")
		ok(merge_file(fresh, kit, host, provider).startswith("unchanged"), "broader matcher stays stable")
	if host == "copilot":
		path = fresh / provider.hook_file(host)
		settings = json.loads(path.read_bytes())
		for event in ("userPromptSubmitted", "agentStop", "preCompact", "subagentStart", "subagentStop"):
			del settings["hooks"][event]
		if os.name == "nt":
			for hook in settings["hooks"]["preToolUse"]:
				hook["bash"] = "sh session-master-kit/hook.sh " + hook.pop("args")[-1]
				del hook["exec"]
		settings["hooks"]["sessionStart"].append({"type": "command", "bash": "keep-local"})
		path.write_text(json.dumps(settings), encoding="utf-8")
		ok(merge_file(fresh, kit, host, provider).startswith("refreshed"), "upgrade old Copilot hooks")
		upgraded = json.loads(path.read_bytes())["hooks"]
		managed = [h for group in upgraded.values() for h in group if h.get("bash") != "keep-local"]
		ok(len(managed) == 11 and all((h.get("exec") == "cmd.exe" and h["args"][:-1] == ["/d", "/c", r"session-master-kit\hook.cmd"]
		   and "powershell" not in h and "bash" not in h) if os.name == "nt" else "bash" in h for h in managed), "native Copilot launchers")
		ok(upgraded["sessionStart"] == settings["hooks"]["sessionStart"] and len(upgraded) == 8,
		   "upgrade preserves startup hooks and adds each missing event once")
	report = hook_status(fresh, kit, Path(case.state), host)
	ok(report["hosts"][0]["configured"] == "yes" and not report["warnings"], "diagnose " + host)
sys.exit(bool(tkit.failures()))

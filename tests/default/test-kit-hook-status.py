"""Check project hook evidence in a disposable project with no live host."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

case = tkit.temp_project("hook-status-")
root = Path(case.proj).resolve()
state = Path(case.state).resolve()
state.mkdir()
kit = tkit.copy_kit(root / "session-master-kit")
master = kit / "master.py"
ok = tkit.ok
path = root / ".codex/hooks.json"
path.parent.mkdir()
settings = json.loads((kit / "templates/hooks.codex.example.json").read_bytes())
settings["hooks"]["Stop"].append({"hooks": [{"command": "private-command"}]})
path.write_text(json.dumps(settings), encoding="utf-8")
bad = root / ".claude/settings.json"
bad.write_bytes(b'{"hooks": {}, "hooks": {}}')
(state / "master-inbox.jsonl.pending").write_bytes(b"pending")
case.env.pop("MASTER_NO_PLUGINS", None)
(kit / "plugins").mkdir(exist_ok=True)
(kit / "plugins/probe.py").write_text("from pathlib import Path\nPath(__file__).with_suffix('.ran').touch()\n", encoding="utf-8")


def snapshot():
	"""Capture all fixture paths and file metadata, including the initially cold kit cache."""
	return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.parent.rglob("*") if p.is_file()}


before = snapshot()
rc, out, err = case.run(master, "hook-status", "--json")
ok(rc == 0 and "private-command" not in out + err, "read settings without exposing commands", out + err)
hosts = {h["host"]: h for h in json.loads(out)["hosts"]}
ok(hosts["claude"]["configured"] == "unknown" and hosts["codex"]["configured"] == "yes",
   "invalid settings do not hide valid peers")
rows = hosts["codex"]["hooks"]
ok(len(rows) == 10 and all(r["trusted"] == r["enabled"] == r["observed"] == "unknown" for r in rows),
   "installation alone proves neither trust nor execution")
rc, out, err = case.run(master, "hook-status", "--help")
ok(rc == 0 and "--host-report" in out, "focused diagnostic help", out + err)
ok(before == snapshot(), "no plugin, cache, backup, settings, state or inbox changes")

group = settings["hooks"]["PreToolUse"][0]
shell = dict(sourcePath=str(path), eventName="preToolUse", matcher=group["matcher"], command=group["hooks"][0]["command"],
             enabled=True, trustStatus="untrusted")
gate = dict(shell, command=group["hooks"][1]["command"], enabled=False, trustStatus="trusted")
evidence = root / "host.json"
evidence.write_text(json.dumps({"result": {"data": [{"hooks": [shell, gate]}]}}), encoding="utf-8")
rc, out, err = case.run(master, "hook-status", "--host", "codex", "--host-report", str(evidence))
ok(rc == 0 and "trusted=no enabled=yes observed=unknown" in out and "trusted=yes enabled=no observed=unknown" in out
   and "claude" not in out, "host trust and enablement are independent per command", out + err)

tkit.load_path("status_installer", kit / "installer.py")
from smk.install.master_hooks import hook_status


def check():
	"""Inspect the saved snapshot and audit at a fixed UTC instant."""
	return hook_status(root, kit, state, "codex", evidence, now=1704067200)["hosts"][0]["hooks"]


audit = state / "command-audit.jsonl"
start = dict(protocol="codex", event="start", shape="simple", ts="2023-12-31T23:00:00Z")
events = [start, dict(start, ts="2023-12-31T21:00:00Z"), dict(start, ts="2025-01-01T00:00:00Z"),
          dict(start, event="prompt", ts="2024-01-01T00:00:00Z"), dict(start, protocol="claude", ts="2024-01-01T00:00:00Z")]
audit.write_bytes(b"invalid\n" + b"\n".join(json.dumps(row).encode() for row in events))
rows = check()
ok(rows[0]["last_observed"] == start["ts"] and rows[0]["observed"] == "yes" and rows[0]["trusted"] == "no" and rows[0]["source"] == "command-audit"
   and all(r["observed"] == "unknown" for r in rows[1:]), "only the matching shell handler has audit evidence")
audit.write_bytes(json.dumps(dict(start, event="finish")).encode())
evidence.write_text(json.dumps({"hooks": [None, dict(gate, lastObservedAt=start["ts"])]}), encoding="utf-8")
rows = check()
ok(rows[0]["observed"] == "unknown" and rows[1]["source"] == "host-report" and rows[1]["observed"] == "yes",
   "host observations are independent of ambiguous shell completions")
audit.write_bytes(b"")
old = dict(gate, lastObservedAt="2023-12-01T00:00:00Z")
for changed in (dict(sourcePath=str(root / "elsewhere")), dict(matcher="other"), dict(eventName="Stop"),
                dict(command="other"), {}):
	evidence.write_text(json.dumps({"hooks": [old, dict(shell, **changed)] + ([] if changed else [shell])}), encoding="utf-8")
	rows = check()
	ok(rows[0]["trusted"] == "unknown" and rows[1]["observed"] == "stale" and rows[1]["last_observed"] == old["lastObservedAt"],
	   "reject unrelated or duplicate trust and retain stale timestamps " + str(list(changed)))
del settings["hooks"]["Stop"]
path.write_text(json.dumps(settings), encoding="utf-8")
evidence.write_bytes(b"invalid")
report = hook_status(root, kit, state, "codex", evidence)
ok(report["warnings"] and report["hosts"][0]["configured"] == "partial" and check()[-1]["configured"] == "no",
   "a broken snapshot still permits detection of a missing command")
ok(hook_status(root, kit, state, "cursor")["hosts"][0]["configured"] == "no", "absent host file")
linked = root / ".cursor/hooks.json"
linked.parent.mkdir()
try:
	linked.symlink_to(path)
except (OSError, NotImplementedError):
	print("SKIP symbolic links unavailable")
else:
	ok(hook_status(root, kit, state, "cursor")["hosts"][0]["configured"] == "unknown", "reject linked settings")
sys.exit(bool(tkit.failures()))

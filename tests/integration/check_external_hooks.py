"""Exercise a project whose hook scripts live in a separate kit folder."""
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import itlib


def check_external_hooks():
	"""Check claim, repeated refresh, diagnosis and actual gate decisions from an unrelated directory."""
	base = Path(itlib.TMP).resolve()
	root = base / "owner's proj łódź"
	kit = itlib.tkit.copy_kit(base / "tools & user's kit", itlib.KIT)
	other = base / "other"
	other.mkdir()
	config = root / ".claude/session-master-config.json"
	config.parent.mkdir(parents=True)
	flag = base / "active"
	flag.touch()
	config.write_text(json.dumps({"gate_dirs": ["gated/"], "gate_flag": str(flag)}), encoding="utf-8")
	env = itlib.env_for(str(root), SESSION_MASTER_PID=str(os.getpid()), SESSION_MASTER_PROVIDER="gpt",
	                    MASTER_NO_PLUGINS="1", SESSION_MASTER_NO_TASK_LOOP="1", SESSION_MASTER_DIR=str(base / "external-state"))
	env.pop("WRITE_GATE_FLAG", None)
	env.pop("SESSION_MASTER_FENCE_TOKEN", None)

	def master(*args):
		"""Call the standalone kit in its own isolated project."""
		rc, out, err = itlib.tkit.run_script(str(kit / "master.py"), *args, env=env, cwd=str(root))
		assert rc == 0, out + err
		return out

	master("claim", "outside")
	path = root / ".codex/hooks.json"
	settings = json.loads(path.read_bytes())
	group = settings["hooks"]["PreToolUse"][0]["hooks"]
	gate = group[1]["command"]
	group[1].update(command="python session-master-kit/write-gate-hook.py", timeout=77)
	group.append({"type": "command", "command": "echo " + gate})
	path.write_text(json.dumps(settings), encoding="utf-8")
	master("claim", "again")
	group[1]["command"] = gate
	assert json.loads(path.read_bytes()) == settings, "refresh changed a custom command, duplicated a hook or lost its timeout"
	before = path.read_bytes()
	master("claim", "repeat")
	assert before == path.read_bytes(), "repeat changed hooks"
	report = json.loads(master("hook-status", "--json", "--host", "codex"))
	assert not report["warnings"] and report["hosts"][0]["configured"] == "yes", report
	foreign = dict(env, SESSION_MASTER_PROJECT_DIR=str(other), CLAUDE_PROJECT_DIR=str(other))
	for folder, rc in (("gated", 2), ("ordinary", 0)):
		payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": folder + "/test.txt"}}).encode()
		proc = subprocess.run(gate, shell=True, input=payload, capture_output=True, env=foreign, cwd=other, timeout=150)
		assert proc.returncode == rc, (proc.returncode, proc.stdout, proc.stderr)
		if rc:
			assert b"Blocked by the install gate" in proc.stderr + proc.stdout
	from smk.install import installer, master_hooks
	for host, owner in installer._HOOK_HOSTS.items():
		provider = installer._PM.provider(owner)
		fresh = base / "hosts" / host
		template = kit / "templates" / ("hooks." + provider.hook_template(host) + ".example.json")
		definitions = json.loads(template.read_bytes())
		standalone = not ({"session-master", "hooks"} & definitions.keys())
		expected = [(event, key) for event, key, _ in installer._hook_lines(definitions, standalone)]
		assert master_hooks.merge_file(fresh, kit, host, provider).startswith("installed"), host
		assert master_hooks.merge_file(fresh, kit, host, provider).startswith("unchanged"), host
		actual = json.loads((fresh / provider.hook_file(host)).read_bytes())
		assert [(event, key) for event, key, _ in installer._hook_lines(actual, standalone)] == expected, host
		report = master_hooks.hook_status(fresh, kit, base / "external-state", host)
		assert not report["warnings"] and report["hosts"][0]["configured"] == "yes", report
	claude = installer._PM.provider(installer._HOOK_HOSTS["claude"])
	windows = SimpleNamespace(hook_file=claude.hook_file, hook_template=lambda host: "claude.windows")
	fresh = base / "hosts" / "claude.windows"
	path_win = fresh / windows.hook_file("claude")
	path_win.parent.mkdir(parents=True)
	original = json.loads((kit / "templates/hooks.claude.windows.example.json").read_bytes())
	path_win.write_text(json.dumps({"statusLine": original["statusLine"]}), encoding="utf-8")
	assert master_hooks.merge_file(fresh, kit, "claude", windows).startswith("refreshed")
	assert master_hooks.merge_file(fresh, kit, "claude", windows).startswith("unchanged")
	actual = json.loads(path_win.read_bytes())
	assert actual["statusLine"] == original["statusLine"], "refresh must not edit Claude's separate status line"
	assert [(e, k) for e, k, _ in installer._hook_lines(actual)] == [(e, k) for e, k, _ in installer._hook_lines(original)]
	template = kit / "templates/hooks.codex.example.json"
	broken = json.loads(template.read_bytes())
	broken["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "python3 -I other.py"
	template.write_text(json.dumps(broken), encoding="utf-8")
	master("claim", "invalid")
	receipt = json.loads((base / "external-state/master-inbox.jsonl").read_bytes().splitlines()[-1])
	assert "FAILED (unsupported external hook command)" in receipt["text"] and before == path.read_bytes(), receipt
	return "standalone hooks preserved project identity, options and all host commands, rejected invalid template"


CHECKS = [("external_hooks", itlib.wrap(check_external_hooks))]

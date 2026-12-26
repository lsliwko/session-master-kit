"""Command log: every shell command of every session and agent becomes one JSON line in <folder>/YYYY-MM-DD.jsonl; it never decides.
Read it with tools/cmd-log.py. Load it with the setting "plugins": {"files": [...]} (see tools/README.md); the folder is
"plugins": {"cmd_log": {"folder": "..."}} (relative to the project), default <state folder>/plugins/cmd_log."""
import datetime
import json
import os

version = "1.0.0"
requires = ">=9.10"

# this file lies in <project>/session-master-kit/tools/plugins/
PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def register(api):
	"""Log each shell call before it runs."""
	from smk.providers import registry
	own = api.config().get("folder")
	host = registry.get_provider("claude")

	def hook(tool, tool_input, data):
		"""Append the call; a failure never stops it."""
		if tool != "Bash":
			return None
		try:
			folder = os.path.join(PROJECT, os.path.expanduser(str(own))) if own else os.path.dirname(api.state_path("log"))
			rec = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "tool": tool}
			rec.update({key: data.get(key, "") for key in ("session_id", "agent_id", "agent_type", "cwd")})
			rec.update({"id": host.hook_call_id(data), "command": tool_input.get("command", ""),
			            "description": tool_input.get("description", ""), "background": bool(tool_input.get("run_in_background"))})
			os.makedirs(folder, exist_ok=True)
			with open(os.path.join(folder, datetime.date.today().isoformat() + ".jsonl"), "a", encoding="utf-8") as f:
				f.write(json.dumps(rec, ensure_ascii=False) + "\n")
		except Exception:
			pass
		return None

	api.hook_check(hook)

"""Copilot CLI command hooks in the private home of a managed agent."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

KIT = Path(sys.argv[0]).resolve().parents[2]
GUARDS = (("master.py", "hook"), ("agent-brief-hook.py",), ("write-gate-hook.py",))
DEADLINE = time.monotonic() + 40


def invoke(command, payload, env, root):
	"""Run the kit entry point directly, also on Windows. Keep the host timeout outside the guard deadline."""
	result = subprocess.run([sys.executable, "-I", str(KIT / command[0]), *command[1:]], cwd=root, env=env,
	                        input=json.dumps(payload).encode(), capture_output=True, timeout=min(6, DEADLINE - time.monotonic()), check=True)
	return json.loads(result.stdout or b"{}")


def check(payload, env, root):
	"""Require an affirmative reply from every guard. A patch needs an install check for every target."""
	tool = payload["toolName"]
	args = payload["toolArgs"]
	if tool == "apply_patch" and isinstance(args, str) and args.startswith("*** Begin Patch"):
		args = {"input": args}
		payload = dict(payload, toolArgs=args)
	elif isinstance(args, str):
		args = json.loads(args)
	if not isinstance(args, dict) or tool not in ("view", "glob", "grep", "rg", "bash", "powershell", "create", "edit", "apply_patch"):
		raise ValueError("unknown Copilot tool or arguments")
	if tool == "powershell":
		payload = dict(payload, toolName="bash")
	if tool in ("bash", "powershell") and not args.get("command"):
		raise ValueError("missing command")
	if tool in ("create", "edit") and not args.get("path"):
		raise ValueError("missing edit path")
	calls = [payload]
	if tool == "apply_patch":
		from smk.hooks import edit_paths
		patch = args.get("input") or args.get("patch")
		operations = edit_paths._operations(patch) if isinstance(patch, str) else []
		if not operations:
			raise ValueError("unrecognized patch")
		calls = [dict(payload, toolName="edit", toolArgs={"path": path, "old_str": old, "new_str": new})
		         for _, path, old, new in operations]
	for command in GUARDS:
		for call in calls if command == GUARDS[-1] else [payload]:
			answer = invoke(command, call, env, root)
			PROVIDER._require_approval(answer, command[-1])


def main(event, root, proof, prompt, status, previous):
	"""Only the session start hook supplies the assignment, including on resume."""
	if event == "probe":
		check(dict(cwd=root, toolName="view", toolArgs={"path": prompt}), os.environ, root)
		print("ready")
		return
	data = json.load(sys.stdin.buffer)
	sid = str(uuid.UUID(data["sessionId"]))
	if sid != data["sessionId"] or previous != "-" and sid != previous or not os.path.samefile(root, data["cwd"]):
		raise ValueError("wrong Copilot session or working directory")
	env = os.environ
	work = Path(env["SMK_AGENT_WORK"])
	if not env.get("SMK_AGENT_RUN") or not work.samefile(env["SESSION_MASTER_WORK"]) or status not in env["SESSION_MASTER_MAY_WRITE"].split(os.pathsep):
		raise ValueError("missing job write restrictions")
	marker = Path(proof) / sid
	if event == "sessionStart":
		check(dict(sessionId=sid, cwd=root, toolName="view", toolArgs={"path": prompt}), env, root)
		text = Path(prompt).read_text(encoding="utf-8-sig")
		def relative(path):
			try:
				return os.path.relpath(path, root)
			except ValueError:	# a different Windows volume
				return str(path)
		text += ("\n\nAll relative paths start at the current project root. Use them exactly as written.\n"
		         "Job folder for scratch files and faults.md: %s\nStatus file: %s\nAppend a new final line STATUS: DONE, BLOCKED, FAILED or HANDOFF "
		         "to the status file. Give your report in your final message." % (relative(work), relative(status)))
		marker.mkdir()
		print(json.dumps({"additionalContext": "Verified kit assignment " + marker.parent.name.rsplit("-", 1)[-1] + "\n" + text}))
		return
	if not marker.is_dir():
		raise ValueError("no verified session start hook")
	if event == "preToolUse":
		check(data, env, root)
		PROVIDER.emit_pre_tool("copilot")
	else:
		from smk.agents import mailbox
		if data.get("toolName") == "apply_patch" and isinstance(data.get("toolArgs"), str):
			data["toolArgs"] = {"input": data["toolArgs"]}
		note = invoke(("master.py", "post-hook"), data, env, root).get("additionalContext", "")
		def send(text):
			print(json.dumps({"additionalContext": "\n".join(filter(None, (note, text)))}))
		box = mailbox.box_of(work)
		if any((box / "new").iterdir()):
			mailbox.take(box, send, "postToolUse")
		elif note:
			send("")


if __name__ == "__main__":
	sys.path.insert(0, str(KIT))
	from smk.providers.copilot import PROVIDER
	try:
		main(*sys.argv[1:])
	except Exception as exc:
		reason = str(exc).replace(sys.argv[2], ".") if len(sys.argv) > 2 else "invalid hook invocation"
		PROVIDER.emit_pre_tool("copilot", denied_reason="Kit guard refused: " + reason)

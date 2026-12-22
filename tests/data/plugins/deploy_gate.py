"""Deploy gate: blocks writes into configured folders unless the gate is open (`master.py deploy-gate open|close|status`).

Install: copy this file to session-master-kit/plugins/deploy_gate.py. Config in session-master-kit/session-master-config.json:
  "plugins": {"deploy_gate": {"folders": ["dist", "release"]}}
The PreToolUse hook (`master.py hook`) then denies Edit/Write/MultiEdit/NotebookEdit of files under those folders, and Bash commands
that name such a folder together with a write hint (>, cp, mv, rm, tee, sed -i, rsync), while the gate is closed.
"""
import os
import re
import sys

version = "1.0.0"
requires = ">=9.10"

_WRITE = re.compile(r">|\b(cp|mv|rm|tee|rsync|install)\b|sed\s+-i")
_FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def register(api):
	"""Register the deploy gate: blocks writes into the guarded folders until it is opened."""
	cfg = api.config()
	folders = [f.strip("/\\") for f in cfg.get("folders", []) if f and f.strip("/\\")]
	flag = api.state_path("open")

	def is_open():
		"""Return True while the gate flag file exists."""
		return os.path.exists(flag)

	def under(path):	# realpath: symlinked temp/home folders (macOS /var -> /private/var) compare equal
		"""Return True when PATH lies below one of the guarded folders."""
		p = os.path.normcase(os.path.realpath(path if os.path.isabs(path) else os.path.join(api.project_dir, path)))
		for f in folders:
			root = os.path.normcase(os.path.realpath(os.path.join(api.project_dir, f)))
			if p == root or p.startswith(root + os.sep):
				return f
		return None

	def check(tool, tool_input, data):
		"""Block writes to guarded folders while the gate is closed."""
		if not folders or is_open():
			return None
		if tool in _FILE_TOOLS:
			f = under(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
			if f:
				return ("deny", "deploy gate closed: writes under %s/ need `master.py deploy-gate open`" % f)
		elif tool == "Bash":
			cmd = tool_input.get("command", "") or ""
			norm = cmd.replace("\\", "/")
			for f in folders:
				if re.search(r"(^|[\s'\"/=])" + re.escape(f.replace("\\", "/")) + r"(/|\s|$|['\"])", norm) and _WRITE.search(cmd):
					return ("deny", "deploy gate closed: this command writes under %s/; `master.py deploy-gate open` first" % f)
		return None

	def command(args):
		"""Open, close or show the gate."""
		a = args[0] if args else "status"
		if a == "open":
			with open(flag, "w") as fh:
				fh.write("open\n")
			api.log("opened")
		elif a == "close":
			if is_open():
				os.remove(flag)
			api.log("closed")
		elif a != "status":
			sys.stderr.write("usage: master.py deploy-gate [open|close|status]\n")
			return 2
		print("deploy gate %s (folders: %s)" % ("OPEN" if is_open() else "closed", ", ".join(folders) or "none configured"))
		return 0

	def claim_line():
		"""Return the claim line that tells whether the gate is open."""
		if folders and is_open():
			return "deploy gate is OPEN: writes under %s allowed; `master.py deploy-gate close` when done" % ", ".join(folders)
		return None

	def pitfall(job, model, board):
		"""Return the brief line that names the guarded folders."""
		if folders:
			return "Writes under %s are blocked while the deploy gate is closed; ask the master (it runs `master.py deploy-gate open`)." % ", ".join(folders)
		return None

	api.hook_check(check)
	api.command("deploy-gate", command, help="open, close or show the deploy gate", args="[open|close|status]")
	api.on_claim(claim_line)
	api.on_status(claim_line)
	api.brief_pitfalls(pitfall)

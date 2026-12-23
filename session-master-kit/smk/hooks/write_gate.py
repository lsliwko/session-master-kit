"""Code of write-gate-hook.py: the script is a thin entry point that loads this module."""
import json, os, re, sys


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
from smk import project as _project  # noqa: E402
_REC = _project.build(KIT_DIR)
PROJECT, CONFIG = _REC.path, _REC.config
_dirs = CONFIG.get("gate_dirs", [])
DIRS = [str(d) for d in (_dirs if isinstance(_dirs, (list, tuple)) else []) if d]
INSTALL = str(CONFIG.get("gate_install_command") or "tools/install.py")
_STATE = _REC.state
FLAG = os.path.expanduser(os.environ.get("WRITE_GATE_FLAG") or CONFIG.get("gate_flag") or os.path.join(_STATE, "install-gate.on"))
WRITE_RE = re.compile(r"(^|[;&|\s])(cp|mv|rsync|tee|ln|install|dd)\s|>>?|open\([^)]*['\"][wa]")


def main():
	"""Run the hook on the payload on stdin; return the provider decision code."""
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	if not DIRS or not os.path.exists(FLAG):
		return P.emit_pre_tool_result(proto)
	tool = data.get("tool_name")
	inp = data.get("tool_input") or {}

	def hits(text, cmd=False):
		"""Return the gated folders that TEXT (a path or a shell command) mentions; backslashes count as `/` (Windows paths).
		CMD: a `cd`/`pushd` into the folder counts too, because later paths are then relative to it."""
		text = (text or "").replace("\\", "/")
		return [d for d in DIRS if d in text or (cmd and re.search(r"\b(cd|pushd)\s+\S*" + re.escape(d.rstrip("/")), text))]


	def runs_install(cmd):
		"""True when the command itself runs the install script (one of its first words, before any shell separator), not when it only mentions it."""
		inst = INSTALL.replace("\\", "/")
		for w in cmd.replace("\\", "/").split()[:8]:
			if w.endswith(inst):
				return True
			if re.search(r"[;&|<>`]", w):
				return False
		return False


	blocked = []
	if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
		blocked = hits(inp.get("file_path") or inp.get("notebook_path"))
	elif tool == "Bash":
		cmd = inp.get("command") or ""
		if not runs_install(cmd) and WRITE_RE.search(cmd):
			blocked = hits(cmd, cmd=True)
	if blocked:
		reason = ("Blocked by the install gate: writes into %s go only through %s (it checks backup, verification and provenance). "
		          "Gate flag: %s" % (", ".join(blocked), INSTALL, FLAG))
		try:
			registry = _REC.registry
			if registry:
				path = inp.get("file_path") or inp.get("notebook_path") or ""
				cwd = inp.get("cwd") or data.get("cwd") or os.getcwd()
				data["project_id"] = registry.on_disk(os.path.join(cwd, path)) or "home"
			_KL.load("session_master_run_history", os.path.join(KIT_DIR, "run_history.py")).record_refusal(P, _STATE, data, "Install gate")
		except Exception:
			pass
		return P.emit_pre_tool_result(proto, denied_reason=reason)
	return P.emit_pre_tool_result(proto)

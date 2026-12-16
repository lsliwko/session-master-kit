#!/usr/bin/env python3
"""Optional PreToolUse hook (session-master kit v2): an INSTALL GATE for important output folders.

Blocks direct writes (Edit/Write/MultiEdit paths, or write-looking Bash commands: cp, mv, rsync, tee, >, >>, ln, install, python -c
with open(..,'w')) into configured folders, unless the Bash command runs the project's install script (which does the checks:
backup, nothing open/running, verification, provenance...). OFF unless the flag file exists, so running agents are not cut off
mid-job: switch on with `touch <flag>` when nobody is installing the old way.

Config in session-master-kit/session-master-config.json (or the older .claude/session-master-config.json):
  "gate_dirs": ["assets/images/", "data/boards/"]         (path fragments, relative to the project)
  "gate_install_command": "tools/install.py"              (the only command allowed to write there)
  "gate_flag": "<state dir>/install-gate.on"              (default; state dir = config "state_dir" or ~/.cache/claude-master/<project>;
                                                           env WRITE_GATE_FLAG overrides, for tests)
Fails open on bad input. Exit 2 = blocked.
"""
import json, os, re, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
P = _KL.load("session_master_providers", os.path.join(KIT_DIR, "providers", "__init__.py"))

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = P.project_dir(KIT_DIR)
CONFIG = P.load_config(PROJECT, KIT_DIR)
_dirs = CONFIG.get("gate_dirs", [])
DIRS = [str(d) for d in (_dirs if isinstance(_dirs, (list, tuple)) else []) if d]
INSTALL = str(CONFIG.get("gate_install_command") or "tools/install.py")
_STATE = P.state_dir(PROJECT, CONFIG)
FLAG = os.path.expanduser(os.environ.get("WRITE_GATE_FLAG") or CONFIG.get("gate_flag") or os.path.join(_STATE, "install-gate.on"))
WRITE_RE = re.compile(r"(^|[;&|\s])(cp|mv|rsync|tee|ln|install|dd)\s|>>?|open\([^)]*['\"][wa]")

try:
	sys.stdin.reconfigure(encoding="utf-8")
except Exception:
	pass
try:
	raw = json.load(sys.stdin)
except Exception:
	sys.exit(0)
proto, data = P.normalize_hook_payload(raw)
if not DIRS or not os.path.exists(FLAG):
	sys.exit(P.emit_pre_tool_result(proto))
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
		registry = P.project_registry(KIT_DIR, CONFIG, _STATE)
		if registry:
			path = inp.get("file_path") or inp.get("notebook_path") or ""
			cwd = inp.get("cwd") or data.get("cwd") or os.getcwd()
			data["project_id"] = registry.of(os.path.join(cwd, path)) or "home"
		_KL.load("session_master_run_history", os.path.join(KIT_DIR, "run_history.py")).record_refusal(P, _STATE, data, "Install gate")
	except Exception:
		pass
	sys.exit(P.emit_pre_tool_result(proto, denied_reason=reason))
sys.exit(P.emit_pre_tool_result(proto))

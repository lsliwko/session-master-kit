#!/usr/bin/env python3
"""Optional PreToolUse hook (session-master kit v2): an INSTALL GATE for important output folders.

Blocks direct writes (Edit/Write/MultiEdit paths, or write-looking Bash commands: cp, mv, rsync, tee, >, >>, ln, install, python -c
with open(..,'w')) into configured folders, unless the Bash command runs the project's install script (which does the checks:
backup, nothing open/running, verification, provenance...). OFF unless the flag file exists, so running agents are not cut off
mid-job: switch on with `touch <flag>` when nobody is installing the old way.

Config in session-master-kit/session-master.json (or the older .claude/session-master.json):
  "gate_dirs": ["assets/images/", "data/boards/"]         (path fragments, relative to the project)
  "gate_install_command": "tools/install.py"              (the only command allowed to write there)
  "gate_flag": "<state dir>/install-gate.on"              (default; state dir = config "state_dir" or ~/.cache/claude-master/<project>;
                                                           env WRITE_GATE_FLAG overrides, for tests)
Fails open on bad input. Exit 2 = blocked.
"""
import importlib.util, json, os, re, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_prev_bc = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)
sys.dont_write_bytecode = _prev_bc

# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
CONFIG = {}
for _p in (os.path.join(PROJECT, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		with open(_p, encoding="utf-8") as f:
			CONFIG.update(json.load(f))
	except Exception:
		pass
DIRS = [d for d in CONFIG.get("gate_dirs", []) if d]
INSTALL = CONFIG.get("gate_install_command", "tools/install.py")
_STATE = P.env_state_dir() or (os.path.join(PROJECT, os.path.expanduser(CONFIG["state_dir"])) if CONFIG.get("state_dir") else
                               os.path.join("~/.cache/claude-master", os.path.basename(PROJECT.rstrip("/\\"))))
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

def hits(text):
	return [d for d in DIRS if d in (text or "")]

blocked = []
if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
	blocked = hits(inp.get("file_path") or inp.get("notebook_path"))
elif tool == "Bash":
	cmd = inp.get("command") or ""
	if INSTALL not in cmd and WRITE_RE.search(cmd):
		blocked = hits(cmd)
if blocked:
	reason = ("Blocked by the install gate: writes into %s go only through %s (it checks backup, verification and provenance). "
	          "Gate flag: %s" % (", ".join(blocked), INSTALL, FLAG))
	sys.exit(P.emit_pre_tool_result(proto, denied_reason=reason))
sys.exit(P.emit_pre_tool_result(proto))

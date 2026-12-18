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
import os
import sys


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


try:
	_KL = _kit_loader()
	_KL.install()
	_KIT = os.path.dirname(os.path.abspath(__file__))
	_M = _KL.load("smk_hook_write_gate:" + _KIT, os.path.join(_KIT, "smk", "hooks", "write_gate.py"), attrs={"KIT_DIR": _KIT})
except Exception:
	if __name__ not in ("__main__", "<run_path>"):
		raise
	sys.exit(0)


def __getattr__(name):
	"""A name of the hook code that this script does not hold itself."""
	return getattr(_M, name)


def attach_facade(module):
	"""Called by the test loaders with the module object: names read, assigned or deleted on the script reach its code in smk/hooks."""
	from smk.hooks.entry import adopt
	adopt(module, _M)


sys.exit(_M.main())

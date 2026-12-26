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
import time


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


def _pending():
	"""True while an install is changing the kit files; also when that cannot be read."""
	try:
		kit = os.path.dirname(os.path.abspath(__file__))
		return os.path.getsize(os.path.join(_kit_loader().kit_state(kit), "install.pending")) > 0
	except FileNotFoundError:
		return False
	except Exception:
		return True


def _load():
	"""(loader, hook code). While an install is pending a failed load is tried again, as pre_tool_hook of before_tool.py does."""
	for attempt in range(10):
		before = set(sys.modules)
		try:
			loader = _kit_loader()
			loader.install()
			kit = os.path.dirname(os.path.abspath(__file__))
			return loader, loader.load("smk_hook_write_gate:" + kit, os.path.join(kit, "smk", "hooks", "write_gate.py"), attrs={"KIT_DIR": kit})
		except Exception:
			if attempt == 9 or not _pending():
				raise
			for name in set(sys.modules) - before:	# half-loaded kit parts are read again
				if name.startswith("smk"):
					sys.modules.pop(name, None)
			time.sleep(0.3)


try:
	_KL, _M = _load()
except Exception as ex:
	if __name__ not in ("__main__", "<run_path>"):
		raise
	# A safety check that cannot load refuses (INSTRUCTIONS.md, "When a safety check cannot run").
	print("BLOCKED: the safety check 'write-gate' cannot load (%s). If the kit is broken, the user runs in a terminal outside the session: "
	      "python3 -I <kit checkout>/session-master-kit/master.py install <project>" % type(ex).__name__, file=sys.stderr)
	sys.exit(2)


def __getattr__(name):
	"""A name of the hook code that this script does not hold itself."""
	return getattr(_M, name)


def attach_facade(module):
	"""Called by the test loaders with the module object: names read, assigned or deleted on the script reach its code in smk/hooks."""
	from smk.hooks.entry import adopt
	adopt(module, _M)


sys.exit(_M.main())

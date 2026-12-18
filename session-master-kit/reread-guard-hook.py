#!/usr/bin/env python3
"""Duplicate-read guard hook (opt-in). PostToolUse hook on Read / read_file.

Tracks (file_path, mtime) reads per session in <state_dir>/reread-guard.json. When the same unchanged file is read
>= threshold times (default 3), emits a 1-line nudge suggesting `code-search.py` or `doc-search.py` instead of re-reading
the whole file into context. Always fails open (exit 0).

Config (optional) in session-master-kit/session-master-config.json:
  "reread_guard": {"enabled": true, "threshold": 3}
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
	_M = _KL.load("smk_hook_reread_guard:" + _KIT, os.path.join(_KIT, "smk", "hooks", "reread_guard.py"), attrs={"KIT_DIR": _KIT})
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


if __name__ == "__main__":
	from smk.hooks.entry import run
	sys.exit(run(_M.main))

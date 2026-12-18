#!/usr/bin/env python3
"""Claude Code status-line command: prints one short usage line and saves the plan windows for the dashboard.

Claude Code sends a JSON document on stdin (model, session_id, rate_limits.five_hour / seven_day with used_percentage and
resets_at as epoch seconds). The line is e.g. `Opus · 5h 12% · week 13%`. When `rate_limits` is present the windows are written
atomically to <state dir>/claude-statusline.json, which provider_quota.py reads as the Claude allowance. No network, fails open.
Hook entry: {"statusLine": {"type": "command", "command": "python3 -I session-master-kit/statusline.py"}}"""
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
	_M = _KL.load("smk_hook_statusline:" + _KIT, os.path.join(_KIT, "smk", "hooks", "statusline.py"), attrs={"KIT_DIR": _KIT})
except Exception:
	if __name__ not in ("__main__", "<run_path>"):
		raise
	print("Claude")
	sys.exit(0)


def __getattr__(name):
	"""A name of the hook code that this script does not hold itself."""
	return getattr(_M, name)


def attach_facade(module):
	"""Called by the test loaders with the module object: names read, assigned or deleted on the script reach its code in smk/hooks."""
	from smk.hooks.entry import adopt
	adopt(module, _M)


if __name__ == "__main__":
	sys.exit(_M.main())

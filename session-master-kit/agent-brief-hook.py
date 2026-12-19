#!/usr/bin/env python3
"""PreToolUse hook for Claude Code's Agent tool (session-master kit v2).

Blocks starting a sub-agent whose brief (prompt) does not mention the project's hard-rules file (the text of `hard_rules_file`)
or the command `master.py rules --kind K` that prints the rules for the job.
Code, test and full-rules briefs also require a nonempty `STOP AFTER:` line by default.
Config (optional) in session-master-kit/session-master-config.json (or the older .claude/session-master-config.json):
  "hard_rules_file": "docs/hard-rules.md"                 (text that must appear in every brief)
  "brief_hook_exempt_types": ["web-fetch", "claude-code-guide", "statusline-setup", "Explore"]   (read-only agent types)
  "brief_hook": {"require_stop_after": true}             (set false to disable the STOP AFTER check)
  "messages": {"brief_hook_blocked": "..."}                (10.0.0: own block text; {rules} = hard_rules_file, {template} = brief template)
Fails open on bad input. Exit 2 = blocked (stderr goes back to the model).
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
	_M = _KL.load("smk_hook_agent_brief:" + _KIT, os.path.join(_KIT, "smk", "hooks", "agent_brief.py"), attrs={"KIT_DIR": _KIT})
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

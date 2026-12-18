#!/usr/bin/env python3
"""Main-session context hook (opt-in). UserPromptSubmit hook, no matcher.

The master session itself grows expensive too. On EVERY user message this hook reads the last request's context of the MAIN
session (input + cache_read + cache_creation tokens) and, once it is over the soft limit, adds a line to the session's context:
  soft (default 200k): suggest a new session at the next natural break (nothing running).
  hard (default 300k): end EVERY output with the banner line (default `TIME FOR NEW SESSION!`) and hand over now.
Runs on every user message (UserPromptSubmit), not only at tool calls.
Sub-agents are skipped (agent_id in the hook input or a sidechain/subagents transcript): context-cap-hook.py handles them.
Per-model limits: a limit applied to the model of the transcript's last request (dashboard Apply button, `master.py context-tune
--apply MODEL`) replaces the configured one. The tuning (opt-in "context_tuning"; `master.py context-tune` or this hook, once the
cached result is older than context_tuning.max_age_hours) only recommends (context_tuning.py, formula there).
Compaction (opt-in "auto_compact"): at the hard limit the session is told to rewrite the handover and ask the user for the provider's
compaction command instead of a new session, but only once the master is idle and ready (`master.py compact-ready`: no running
agents or processes, no unread inbox, handover not stale, no merge in progress, no activity for idle_seconds; until then one
`compaction deferred: <reasons>` line per prompt, nothing is blocked); after a compaction without a SessionStart(compact) hook the saved master state is
added back on the next prompt.

Config (optional) session-master-kit/session-master-config.json (or the older .claude/session-master-config.json):
  "main_context": {"soft": 200000, "hard": 300000, "banner": "TIME FOR NEW SESSION!", "enabled": true,
                   "auto_compact": {"enabled": true, "claude_settings": PATH, "require_idle": true, "idle_seconds": 30}},
  "context_tuning": {"enabled": true, "min_hard_limit": {"top": 200000, ...}, "window_days": 7, "change_threshold": 0.1, ...}
Env: MAIN_CONTEXT_SOFT / MAIN_CONTEXT_HARD override, MAIN_CONTEXT_OFF=1 disables. Fails open: any error -> exit 0, no output.
Manual: main-context-hook.py --check TRANSCRIPT  -> "context Nk soft/hard -> ok|SOFT|HARD" (exit 0 = under soft, 1 = soft, 2 = hard).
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
	_M = _KL.load("smk_hook_main_context:" + _KIT, os.path.join(_KIT, "smk", "hooks", "main_context.py"), attrs={"KIT_DIR": _KIT})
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
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(_M.check(sys.argv[2]))
	from smk.hooks.entry import run
	sys.exit(run(_M.main))

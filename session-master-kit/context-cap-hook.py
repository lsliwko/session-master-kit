#!/usr/bin/env python3
"""Context-cap hook for SUB-AGENTS (opt-in). PostToolUse hook, no matcher.

A sub-agent whose history grows past the cap re-reads all of it from cache on every request, so its cost grows with every step.
When the LAST request's context (input + cache_read + cache_creation tokens) is above the cap,
the hook adds a message to the agent's context: finish when only a few steps are left, else write the status file with the last line
`STATUS: HANDOFF`; a fresh agent continues (`master.py brief JOB --continue`). Once at the cap, a stronger message once at 1.5x the cap.
The master's session is never capped by this hook.

How an agent is told from the main session (checked in this order):
  1. transcript_path lies in a ".../subagents/..." folder (agents' own transcripts live there)      [verified on real transcripts]
  2. the hook input has agent_id (Claude Code adds it, with agent_type, for hooks fired inside a sub-agent) -> the agent's transcript is
     <dir of transcript_path>/<session_id>/subagents/agent-<agent_id>.jsonl, used when it exists
  3. agent-run sets SMK_AGENT_JOB and the master lock does not name this session
  4. first record of transcript_path has "isSidechain": true
Nothing matches (main session, unknown layout) -> no output. Fails open: any error -> exit 0, no output.

Config (optional) session-master-kit/session-master-config.json (or .claude/session-master-config.json): "context_cap": {"tokens": 150000, "enabled": true, "strong_factor": 1.5}  (or `"context_cap": false` = off)
The cap: the limit of the job, else the sub-agent limit of the provider for every model (providers.agent_limits()), at most the model window - 34000.
Env: CONTEXT_CAP_TOKENS overrides the cap, CONTEXT_CAP_OFF=1 disables. State (what was warned): <state dir>/context-cap.json.
State dir = $CLAUDE_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name>.
Dry run (9.6.0): context-cap-hook.py --check TRANSCRIPT  -> last context + "WOULD FIRE level N" / "would not fire" (exit 0 / 1).
Not firing? (9.6.0) The hook is OPT-IN: it fires only when a PostToolUse entry for it is in .claude/settings.json.
`master.py claim` prints "CONTEXT CAP hook NOT installed" until it is.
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
	_M = _KL.load("smk_hook_context_cap:" + _KIT, os.path.join(_KIT, "smk", "hooks", "context_cap.py"), attrs={"KIT_DIR": _KIT})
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

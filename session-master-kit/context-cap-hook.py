#!/usr/bin/env python3
"""Context-cap hook for SUB-AGENTS (session-master kit 9.1.0, opt-in). PostToolUse hook, no matcher.

A sub-agent whose history grows past the cap re-reads all of it from cache on every request: the longest agents were ~84 % of all
agent input in the measured project. When the LAST request's context (input + cache_read + cache_creation tokens) is above the cap,
the hook adds a message to the agent's context: write the status file, finish, a fresh agent continues. Once at the cap, a stronger
message once at 1.5x the cap. The main session is never touched.

How an agent is told from the main session (checked in this order):
  1. transcript_path lies in a ".../subagents/..." folder (agents' own transcripts live there)      [verified on real transcripts]
  2. the hook input has agent_id (Claude Code adds it for hooks fired inside a sub-agent) -> the agent's transcript is
     <dir of transcript_path>/<session_id>/subagents/agent-<agent_id>.jsonl, used when it exists    [agent_id ASSUMED from the hooks docs]
  3. first record of transcript_path has "isSidechain": true                                         [verified on real transcripts]
Nothing matches (main session, unknown layout) -> no output. Fails open: any error -> exit 0, no output.

Config (optional) session-master-kit/session-master.json (or .claude/session-master.json): "context_cap": {"tokens": 150000, "enabled": true, "strong_factor": 1.5}  (or `"context_cap": false` = off)
Env: CONTEXT_CAP_TOKENS overrides the cap, CONTEXT_CAP_OFF=1 disables. State (what was warned): <state dir>/context-cap.json.
State dir = $CLAUDE_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name>.
Dry run (9.6.0): context-cap-hook.py --check TRANSCRIPT  -> last context + "WOULD FIRE level N" / "would not fire" (exit 0 / 1).
Not firing? (9.6.0) The hook is OPT-IN: it fires only when a
PostToolUse entry for it is in .claude/settings.json. `master.py claim` prints
"CONTEXT CAP hook NOT installed" until it is. Hooks inside a sub-agent receive agent_id + agent_type (verified 2026-12-08 in a
PreToolUse log); the agent's own transcript is <projects dir>/<session_id>/subagents/agent-<agent_id>.jsonl (verified).
"""
import importlib.util, json, os, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_prev_bc = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)
sys.dont_write_bytecode = _prev_bc

# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
_cfg = {}
for _p in (os.path.join(PROJECT, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		with open(_p, encoding="utf-8") as _f:
			_cfg.update(json.load(_f))
	except Exception:
		pass
STATE = P.env_state_dir() or (os.path.join(PROJECT, os.path.expanduser(_cfg["state_dir"])) if _cfg.get("state_dir") else
                              os.path.expanduser("~/.cache/claude-master/" + os.path.basename(os.path.abspath(PROJECT))))
try:
	CFG = _cfg.get("context_cap", {})
	if str(_cfg.get("context_cap_hook", "")).strip().lower() in ("off", "false", "no", "disabled"):	# 9.9.0
		CFG = False
except Exception:
	CFG = {}
if CFG is False:	# "context_cap": false = cap switched off on purpose
	CFG = {"enabled": False}
elif not isinstance(CFG, dict):
	CFG = {}
CAP = int(os.environ.get("CONTEXT_CAP_TOKENS") or CFG.get("tokens", 150000))
FACTOR = float(CFG.get("strong_factor", 1.5))


def is_agent_transcript(data):
	"""-> (agent transcript path or None, key). Never returns the main session's file."""
	tp = os.path.expanduser(data.get("transcript_path") or "")
	if not tp or not os.path.exists(tp):
		return None, None
	parts = tp.replace("\\", "/").split("/")
	if "subagents" in parts[:-1]:
		return tp, os.path.basename(tp)
	aid = data.get("agent_id")
	if aid:
		aid = str(aid)
		name = aid if aid.startswith("agent-") else "agent-" + aid
		cand = os.path.join(os.path.dirname(tp), data.get("session_id") or os.path.splitext(os.path.basename(tp))[0], "subagents", name + ".jsonl")
		if os.path.exists(cand):
			return cand, name + ".jsonl"
		return None, None
	try:
		with open(tp, encoding="utf-8", errors="replace") as f:
			first = json.loads(f.readline())
		if first.get("isSidechain") is True:
			return tp, os.path.basename(tp)
	except Exception:
		pass
	return None, None


def last_context(path, nbytes=262144):
	return P.last_context_tokens(path, main_only=False, nbytes=nbytes)


def cap_for(path=None):
	lim = P.resolve_provider_limits(CFG, path=path, defaults={"tokens": CAP, "strong_factor": FACTOR})
	prov = P.provider_of_transcript(path) if path else (P.env_provider_hint() or "claude")
	limits = P.context_limits(prov, _cfg, P.saved_settings(STATE, _cfg))
	cap = int(os.environ.get("CONTEXT_CAP_TOKENS") or limits["agent_context"])
	factor = float(lim.get("strong_factor", FACTOR))
	return cap, factor


def check(path):
	"""9.6.0 dry run (no state written): --check TRANSCRIPT prints its last context and whether the hook would fire for it.
	Exit 0 = would fire, 1 = would not (main-session transcript or under the cap), 2 = unreadable."""
	try:
		ctx = last_context(path)
		with open(path, encoding="utf-8", errors="replace") as f:
			first = json.loads(f.readline() or "{}")
	except Exception as ex:
		print("cannot read %s: %s" % (path, ex))
		return 2
	cap, factor = cap_for(path)
	agent = "subagents" in os.path.abspath(path).replace("\\", "/").split("/")[:-1] or first.get("isSidechain") is True
	level = 0 if ctx < cap else (2 if ctx >= cap * factor else 1)
	fire = agent and level > 0
	print("%s: %s transcript, last context %dk tokens, cap %dk -> %s" % (os.path.basename(path), "sub-agent" if agent else "main-session",
	      ctx // 1000, cap // 1000, ("WOULD FIRE level %d (%s)" % (level, "finish now" if level == 1 else "STOP NOW")) if fire else "would not fire"))
	return 0 if fire else 1


def main():
	"""Hook entry point: when a sub-agent transcript exceeds its context cap, inject a finish-now (or stop-now) message once per level.

	`--check TRANSCRIPT` runs the dry run instead. The level reached per session is stored in context-cap.json so each
	message is sent once. Disabled by CONTEXT_CAP_OFF=1 or the `enabled` setting. Other transcripts get a no-op reply.
	"""
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(check(sys.argv[2]))
	if os.environ.get("CONTEXT_CAP_OFF") == "1" or CFG.get("enabled") is False:
		return
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	path, key = is_agent_transcript(data)
	if not path:
		P.emit_post_tool_noop(proto)
		return
	ctx = last_context(path)
	cap, factor = cap_for(path)
	if ctx < cap:
		P.emit_post_tool_noop(proto)
		return
	level = 2 if ctx >= cap * factor else 1
	sf = os.path.join(STATE, "context-cap.json")
	try:
		with open(sf, encoding="utf-8") as f:
			st = json.load(f)
	except Exception:
		st = {}
	key = (data.get("session_id") or "") + "/" + key
	if st.get(key, 0) >= level:
		P.emit_post_tool_noop(proto)
		return
	st[key] = level
	P.write_atomic(sf, json.dumps(st), fsync=False)	# 10.8.1: per-process tmp name (parallel agents shared "<sf>.tmp") + replace_retry
	k = int(round(ctx / 1000.0))
	if level == 1:
		msg = ("CONTEXT CAP: your context is %dk tokens (cap %dk). Every further request re-reads all of it. Finish the step you are in, "
		       "write what is done and what is left to your status file, end it with `STATUS: DONE` (or `STATUS: PARTIAL <what is left>`), "
		       "and give your report now. A fresh agent continues from the status file." % (k, cap // 1000))
	else:
		msg = ("CONTEXT CAP EXCEEDED (%dk tokens, %.1fx the cap of %dk): STOP NOW. Do not start another step. Write the status file "
		       "(done / left / next command), the last line `STATUS: PARTIAL <what is left>`, and report in the brief's format." % (k, ctx / cap, cap // 1000))
	if proto == "antigravity":
		print("{}")
	else:
		P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", msg)
		P.record_guard_event(STATE, "context", data, over_cap=ctx - cap)


if __name__ == "__main__":
	try:
		main()
	except Exception:
		pass
	sys.exit(0)

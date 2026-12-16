#!/usr/bin/env python3
"""Context-cap hook for SUB-AGENTS (opt-in). PostToolUse hook, no matcher.

A sub-agent whose history grows past the cap re-reads all of it from cache on every request, so its cost grows with every step.
When the LAST request's context (input + cache_read + cache_creation tokens) is above the cap,
the hook adds a message to the agent's context: finish when only a few steps are left, else write the status file with the last line
`STATUS: HANDOFF`; a fresh agent continues (`master.py brief JOB --continue`). Once at the cap, a stronger message once at 1.5x the cap.
The main session is never touched.

How an agent is told from the main session (checked in this order):
  1. transcript_path lies in a ".../subagents/..." folder (agents' own transcripts live there)      [verified on real transcripts]
  2. the hook input has agent_id (Claude Code adds it, with agent_type, for hooks fired inside a sub-agent) -> the agent's transcript is
     <dir of transcript_path>/<session_id>/subagents/agent-<agent_id>.jsonl, used when it exists
  3. first record of transcript_path has "isSidechain": true
Nothing matches (main session, unknown layout) -> no output. Fails open: any error -> exit 0, no output.

Config (optional) session-master-kit/session-master-config.json (or .claude/session-master-config.json): "context_cap": {"tokens": 200000, "enabled": true, "strong_factor": 1.5, "by_model": {"sonnet": {"tokens": 180000}}}  (or `"context_cap": false` = off)
Per model and provider: providers.agent_limits(). A general limit stays 50000 below a known smaller context window (a 200k model: 150000).
Env: CONTEXT_CAP_TOKENS overrides the cap, CONTEXT_CAP_OFF=1 disables. State (what was warned): <state dir>/context-cap.json.
State dir = $CLAUDE_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name>.
Dry run (9.6.0): context-cap-hook.py --check TRANSCRIPT  -> last context + "WOULD FIRE level N" / "would not fire" (exit 0 / 1).
Not firing? (9.6.0) The hook is OPT-IN: it fires only when a PostToolUse entry for it is in .claude/settings.json.
`master.py claim` prints "CONTEXT CAP hook NOT installed" until it is.
"""
import json, os, sys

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
_cfg = P.load_config(PROJECT, KIT_DIR)
STATE = P.state_dir(PROJECT, _cfg)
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
HANDOFF_TEXT = ("To hand over, write these points to your status file: Done (finished steps and their checks); Changed files (full paths); "
                "Open steps (in order, with the next command); Running processes (pid and command, or none); and as the last line exactly "
                "`STATUS: HANDOFF`. Then give a short report and stop. A fresh agent continues from the status file and does not redo the "
                "finished steps. Without a status file in your brief, put the same points into your final report.")


def is_agent_transcript(data):
	"""-> (agent transcript path or None, key). Never returns the main session's file."""
	tp = os.path.expanduser(data.get("transcript_path") or "")
	if not tp or not os.path.exists(tp):
		return None, None
	if P.is_agent_transcript(tp):
		return tp, os.path.basename(tp)
	aid = data.get("agent_id")
	if aid:
		cand = P.agent_transcript_path(tp, data.get("session_id"), str(aid))
		return (cand, os.path.basename(cand)) if cand else (None, None)
	try:
		with open(tp, encoding="utf-8", errors="replace") as f:
			first = json.loads(f.readline())
		if P.is_agent_transcript(tp, first):
			return tp, os.path.basename(tp)
	except Exception:
		pass
	return None, None


def last_context(path, nbytes=262144):
	"""Return the total context tokens of the last request in the transcript PATH (any provider)."""
	return P.last_context_tokens(path, main_only=False, nbytes=nbytes)


def _assigned_cap(path, agent_id):
	"""Read the registered cap, or the initial brief before a native Agent call has returned its ID."""
	ids = {str(a) for a in (agent_id, P.transcript_agent_id(path)) if a}
	ids |= {P.transcript_agent_id(a + ".jsonl") for a in ids} - {""}
	for row in reversed(P.agent_context_rows(STATE)):
		name = str(row.get("agent_id") or "")
		if name in ids or P.transcript_agent_id(name + ".jsonl") in ids:
			return row["context_limit"].get("tokens")
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			remaining = 1024 * 1024
			while remaining:
				line = f.readline(remaining)
				if not line:
					break
				remaining -= len(line)
				try:
					record = json.loads(line)
				except ValueError:
					continue
				if isinstance(record, dict):
					items = P.record_items(record) or ()
					text = "\n".join(value for kind, role, value in items if kind == "text" and role == "user" and isinstance(value, str))
					if text:
						return P.brief_context_limit(text).get("tokens")
	except OSError:
		pass
	return None


def cap_for(path=None, agent_id=None):
	"""Return the effective cap and strong factor shared with the brief and dashboard."""
	prov = P.provider_of_transcript(path) if path else (P.env_provider_hint() or P.DEFAULT_PROVIDER)
	model = P.last_model(path, main_only=False) if path else ""
	assigned = _assigned_cap(path, agent_id) if path else None
	return P.agent_limits(_cfg, prov, model, P.saved_settings(STATE, _cfg), assigned)


def _cap_text(cap):
	"""Show exact cap tokens while preserving the compact label for whole thousands."""
	return f"{cap // 1000}k" if cap % 1000 == 0 else f"{cap:,} tokens"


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
	if not ctx:
		print("%s: context not available (no request with token counts in the transcript) -> would not fire" % os.path.basename(path))
		return 1
	cap, factor = cap_for(path)
	agent = P.is_agent_transcript(os.path.abspath(path), first)
	level = 0 if ctx < cap else (2 if ctx >= cap * factor else 1)
	fire = agent and level > 0
	print("%s: %s transcript, last context %dk tokens, cap %s -> %s" % (os.path.basename(path), "sub-agent" if agent else "main-session",
	      ctx // 1000, _cap_text(cap), ("WOULD FIRE level %d (%s)" % (level, "finish now" if level == 1 else "STOP NOW")) if fire else "would not fire"))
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
	cap, factor = cap_for(path, data.get("agent_id"))
	if ctx < cap:
		P.emit_post_tool_noop(proto)
		return
	level = 2 if ctx >= cap * factor else 1
	sf = os.path.join(STATE, "context-cap.json")
	key = (data.get("session_id") or "") + "/" + key
	fresh = []

	def mark(st):
		"""Record LEVEL for this agent unless an equal or higher level was already recorded (parallel agents share the file)."""
		if not isinstance(st, dict):
			st = {}
		if st.get(key, 0) < level:
			st[key] = level
			fresh.append(True)
		return st
	P.locked_json_update(sf, mark)	# read-modify-write under a file lock: parallel agents neither repeat a message nor lose each other's levels
	if not fresh:
		P.emit_post_tool_noop(proto)
		return
	k = int(round(ctx / 1000.0))
	if level == 1:
		msg = ("CONTEXT CAP: your context is %dk tokens (cap %s). Every further request re-reads all of it. If only a few more steps are left, "
		       "finish them and end your status file with `STATUS: DONE`. Otherwise finish the step you are in and hand over. " % (k, _cap_text(cap)))
	else:
		msg = ("CONTEXT CAP EXCEEDED (%dk tokens, %.1fx the cap of %s): STOP NOW. Do not start another step. Hand over "
		       "(a finished job: `STATUS: DONE` as the last line). " % (k, ctx / cap, _cap_text(cap)))
	msg += HANDOFF_TEXT
	if P.protocol_has(proto, "queued_nudges"):	# a host that cannot inject text after a tool call: a no-op reply
		P.emit_post_tool_noop(proto)
	else:
		P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", msg)
		P.record_guard_event(STATE, "context", data, over_cap=ctx - cap)


if __name__ == "__main__":
	try:
		main()
	except Exception:
		pass
	sys.exit(0)

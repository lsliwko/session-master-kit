#!/usr/bin/env python3
"""Main-session context hook (session-master kit 9.6.0, opt-in). UserPromptSubmit hook, no matcher.

The master session itself grows expensive too. On EVERY user message this hook reads the last request's context of the MAIN
session (input + cache_read + cache_creation tokens) and, once it is over the soft limit, adds a line to the session's context:
  soft (default 200k): suggest a new session at the next natural break (nothing running).
  hard (default 300k): end EVERY output with the banner line (default `TIME FOR NEW SESSION!`) and hand over now.
Runs on every user message (UserPromptSubmit), not only at tool calls.
Sub-agents are skipped (agent_id in the hook input or a sidechain/subagents transcript): context-cap-hook.py handles them.

Config (optional) session-master-kit/session-master.json (or the older .claude/session-master.json):
  "main_context": {"soft": 200000, "hard": 300000, "banner": "TIME FOR NEW SESSION!", "enabled": true}
Env: MAIN_CONTEXT_SOFT / MAIN_CONTEXT_HARD override, MAIN_CONTEXT_OFF=1 disables. Fails open: any error -> exit 0, no output.
Manual: main-context-hook.py --check TRANSCRIPT  -> "context Nk soft/hard -> ok|SOFT|HARD" (exit 0 = under soft, 1 = soft, 2 = hard).
"""
import importlib.util, json, os, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)

# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
CFG = {}
for _p in (os.path.join(PROJECT, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		with open(_p, encoding="utf-8") as _f:
			_v = json.load(_f).get("main_context")
		if _v is not None:
			CFG = _v
	except Exception:
		pass
if not isinstance(CFG, dict):
	CFG = {}
SOFT = int(os.environ.get("MAIN_CONTEXT_SOFT") or CFG.get("soft", 200000))
HARD = int(os.environ.get("MAIN_CONTEXT_HARD") or CFG.get("hard", 300000))
BANNER = CFG.get("banner", "TIME FOR NEW SESSION!")


def last_context(path, nbytes=524288):
	"""Last main-session (non-sidechain) usage near the end of the transcript (Claude, Antigravity/Gemini, Codex/GPT)."""
	return P.last_context_tokens(path, main_only=True, nbytes=nbytes)


def level_of(ctx):
	return 2 if ctx >= HARD else (1 if ctx >= SOFT else 0)


def message(ctx):
	lvl = level_of(ctx)
	if lvl == 2:
		return ("CONTEXT %dk >= %dk (main-context-hook): end EVERY output with the line `%s` and hand over now "
		        "(nothing running, rules written down, handover rewritten)." % (ctx // 1000, HARD // 1000, BANNER))
	if lvl == 1:
		return "CONTEXT %dk (soft %dk, hard %dk): suggest a new session at the next natural break." % (ctx // 1000, SOFT // 1000, HARD // 1000)
	return None


def check(path):
	try:
		ctx = last_context(path)
	except Exception as ex:
		print("cannot read %s: %s" % (path, ex))
		return 3
	lvl = level_of(ctx)
	print("%s: context %dk, soft %dk, hard %dk -> %s" % (os.path.basename(path), ctx // 1000, SOFT // 1000, HARD // 1000, ("ok", "SOFT", "HARD")[lvl]))
	return lvl


def main():
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(check(sys.argv[2]))
	if os.environ.get("MAIN_CONTEXT_OFF") == "1" or CFG.get("enabled") is False:
		return
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	# Antigravity PreInvocation fires before every model call in a turn; only evaluate once per user turn (invocationNum == 0)
	if proto == "antigravity" and int(raw.get("invocationNum") or 0) != 0:
		P.emit_context_injection(proto, "PreInvocation", None)
		return
	if data.get("agent_id"):
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", None)
		return
	tp = os.path.expanduser(data.get("transcript_path") or "")
	if not tp or not os.path.isfile(tp) or "subagents" in tp.replace("\\", "/").split("/")[:-1]:
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", None)
		return
	msg = message(last_context(tp))
	P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", msg)


if __name__ == "__main__":
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(check(sys.argv[2]))
	try:
		main()
	except Exception:
		pass
	sys.exit(0)

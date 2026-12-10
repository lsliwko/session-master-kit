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
import json, os, sys

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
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
	"""Last main-session (non-sidechain) assistant usage near the end of the transcript."""
	with open(path, "rb") as f:
		f.seek(0, 2)
		size = f.tell()
		f.seek(max(0, size - nbytes))
		lines = f.read().decode("utf-8", "replace").splitlines()
	for line in reversed(lines):
		try:
			r = json.loads(line)
		except Exception:
			continue
		if not isinstance(r, dict) or r.get("type") != "assistant" or r.get("isSidechain"):
			continue
		u = (r.get("message") or {}).get("usage")
		if u:
			return (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
	return 0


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
	data = json.load(sys.stdin)
	if data.get("agent_id"):
		return
	tp = os.path.expanduser(data.get("transcript_path") or "")
	if not tp or not os.path.isfile(tp) or "subagents" in tp.replace("\\", "/").split("/")[:-1]:
		return
	msg = message(last_context(tp))
	if msg:
		print(json.dumps({"hookSpecificOutput": {"hookEventName": data.get("hook_event_name") or "UserPromptSubmit", "additionalContext": msg}}))


if __name__ == "__main__":
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(check(sys.argv[2]))
	try:
		main()
	except Exception:
		pass
	sys.exit(0)

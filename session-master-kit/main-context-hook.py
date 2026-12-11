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
import importlib.util, json, os, sys, time

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_prev_bc = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)
sys.dont_write_bytecode = _prev_bc

# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else (P.env_project_dir() or os.getcwd())
_FULL_CFG = {}
CFG = {}
for _p in (os.path.join(PROJECT, ".claude", "session-master.json"), os.path.join(KIT_DIR, "session-master.json")):
	try:
		with open(_p, encoding="utf-8") as _f:
			_doc = json.load(_f)
		if isinstance(_doc, dict):
			_FULL_CFG.update(_doc)
			_v = _doc.get("main_context")
			if _v is not None:
				CFG = _v
	except Exception:
		pass
if not isinstance(CFG, dict):
	CFG = {}
STATE = P.env_state_dir() or (os.path.normpath(os.path.join(PROJECT, os.path.expanduser(_FULL_CFG["state_dir"])))
                              if _FULL_CFG.get("state_dir") else
                              os.path.expanduser("~/.cache/claude-master/" + os.path.basename(os.path.abspath(PROJECT))))
SOFT = int(os.environ.get("MAIN_CONTEXT_SOFT") or CFG.get("soft", 200000))
HARD = int(os.environ.get("MAIN_CONTEXT_HARD") or CFG.get("hard", 300000))
BANNER = CFG.get("banner", "TIME FOR NEW SESSION!")
IDLE_CFG = CFG.get("idle_cold_cache") if isinstance(CFG.get("idle_cold_cache"), dict) else {}
IDLE_ENABLED = IDLE_CFG.get("enabled", True) is not False
IDLE_MIN_CTX = int(IDLE_CFG.get("min_context", 120000))
IDLE_MINUTES = float(IDLE_CFG.get("idle_minutes", 10))


def last_context(path, nbytes=524288):
	"""Last main-session (non-sidechain) usage near the end of the transcript (Claude, Antigravity/Gemini, Codex/GPT)."""
	return P.last_context_tokens(path, main_only=True, nbytes=nbytes)


def limits_for(path=None):
	lim = P.resolve_provider_limits(CFG, path=path, defaults={"soft": 200000, "hard": 300000, "banner": BANNER})
	soft = int(os.environ.get("MAIN_CONTEXT_SOFT") or lim.get("soft", SOFT))
	hard = int(os.environ.get("MAIN_CONTEXT_HARD") or lim.get("hard", HARD))
	banner = lim.get("banner", BANNER)
	return soft, hard, banner


def level_of(ctx, soft=None, hard=None):
	soft = SOFT if soft is None else soft
	hard = HARD if hard is None else hard
	return 2 if ctx >= hard else (1 if ctx >= soft else 0)


def idle_cold_cache_message(ctx, path=None, now=None):
	"""Warn when resuming a large session after the prompt cache has expired (idle >= IDLE_MINUTES)."""
	if not IDLE_ENABLED or not path or ctx < IDLE_MIN_CTX:
		return None
	last_ts = P.last_request_timestamp(path, main_only=True)
	if not last_ts:
		return None
	now_ts = time.time() if now is None else float(now)
	idle_min = (now_ts - last_ts) / 60.0
	if idle_min >= IDLE_MINUTES:
		return ("COLD CACHE WARNING (main-context-hook): session is at %dk context after %.0f min idle "
		        "(prompt cache expired). Continuing burns ~%dk fresh input tokens; prefer starting a fresh handover session (~16k)."
		        % (ctx // 1000, idle_min, ctx // 1000))
	return None


def message(ctx, path=None, now=None):
	soft, hard, banner = limits_for(path)
	lvl = level_of(ctx, soft, hard)
	parts = []
	if lvl == 2:
		parts.append("CONTEXT %dk >= %dk (main-context-hook): end EVERY output with the line `%s` and hand over now "
		             "(nothing running, rules written down, handover rewritten)." % (ctx // 1000, hard // 1000, banner))
	elif lvl == 1:
		parts.append("CONTEXT %dk (soft %dk, hard %dk): suggest a new session at the next natural break." % (ctx // 1000, soft // 1000, hard // 1000))
	cold = idle_cold_cache_message(ctx, path=path, now=now)
	if cold:
		parts.append(cold)
	return "\n".join(parts) if parts else None


def check(path):
	try:
		ctx = last_context(path)
	except Exception as ex:
		print("cannot read %s: %s" % (path, ex))
		return 3
	soft, hard, _ = limits_for(path)
	lvl = level_of(ctx, soft, hard)
	print("%s: context %dk, soft %dk, hard %dk -> %s" % (os.path.basename(path), ctx // 1000, soft // 1000, hard // 1000, ("ok", "SOFT", "HARD")[lvl]))
	return lvl


def _load_provider_quota():
	pq_path = os.path.join(KIT_DIR, "provider_quota.py")
	if not os.path.isfile(pq_path):
		return None
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = importlib.util.spec_from_file_location("session_master_provider_quota", pq_path)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	except Exception:
		return None
	finally:
		sys.dont_write_bytecode = prev


def provider_policy_notice():
	"""Surface multi-provider delegation policy, task routing rules, instructions & quota warnings."""
	gs = {}
	cfg_gs = _FULL_CFG.get("general_settings")
	if isinstance(cfg_gs, dict):
		gs.update(cfg_gs)
	gs_path = os.path.join(STATE, "general-settings.json")
	if os.path.isfile(gs_path):
		try:
			with open(gs_path, encoding="utf-8") as f:
				doc = json.load(f)
			if isinstance(doc, dict):
				gs.update(doc)
		except Exception:
			pass
	master_prov = None
	try:
		with open(os.path.join(STATE, "master.json"), encoding="utf-8") as f:
			lk = json.load(f)
		if isinstance(lk, dict):
			master_prov = (lk.get("provider") or "").strip().lower() or None
	except Exception:
		pass

	follow_only = gs.get("follow_master_only", True)
	enabled = [p for p in (gs.get("enabled_providers") or []) if p in P.PROVIDERS]
	enabled = list(dict.fromkeys(enabled))
	if follow_only or not enabled:
		enabled = [master_prov] if (master_prov in P.PROVIDERS) else []

	pq = _load_provider_quota()
	quotas = {}
	thresholds = {}
	if pq is not None and enabled:
		try:
			quotas = pq.probe_all_providers(state_dir=STATE, config=_FULL_CFG, general_settings=gs)
			thresholds = pq.resolve_thresholds(config=_FULL_CFG, general_settings=gs)
		except Exception:
			quotas = {}

	skip_exhausted = thresholds.get("skip_exhausted", True)
	usable = []
	skipped = []
	lows = []
	for pid in enabled:
		q = quotas.get(pid)
		if q and q.get("status") == "exhausted":
			pct = q.get("remaining_pct")
			win = q.get("window") or "quota"
			label = f"{pid} ({pct:.0f}% {win} left)" if pct is not None else f"{pid} (exhausted)"
			if skip_exhausted:
				skipped.append(label)
				continue
			lows.append(label)
		elif q and q.get("status") == "low":
			pct = q.get("remaining_pct")
			win = q.get("window") or "quota"
			lows.append(f"{pid} ({pct:.0f}% {win} left)" if pct is not None else f"{pid} (low)")
		usable.append(pid)

	is_multi = (not follow_only) and (len(enabled) > 1 or (enabled and master_prov and enabled != [master_prov]))
	notices = []
	if is_multi:
		cfg_tiers = _FULL_CFG.get("model_tiers") if isinstance(_FULL_CFG.get("model_tiers"), dict) else {}
		parts = []
		for pid in usable:
			tiers = cfg_tiers.get(pid) if isinstance(cfg_tiers.get(pid), dict) else P.DEFAULT_MODEL_TIERS.get(pid, {})
			models = "/".join(str(v) for v in tiers.values() if v)
			q = quotas.get(pid)
			qtag = f", {q['remaining_pct']:.0f}% left" if (q and q.get("remaining_pct") is not None) else ""
			cli = (P.PROVIDER_METADATA.get(pid, {}) or {}).get("subagent_cli") or ""
			clitag = f", cli: `{cli}`" if (cli and pid != master_prov) else ""
			parts.append(f"{pid} ({models}{qtag}{clitag})" if models else pid)
		if parts:
			notices.append(f"PROVIDER POLICY (multi-provider enabled): master session may use/delegate models across {', '.join(parts)}.")
		else:
			notices.append("PROVIDER POLICY WARNING: all enabled providers are currently exhausted below quota threshold.")
		raw_rules = gs.get("provider_rules") if isinstance(gs.get("provider_rules"), dict) else {}
		routing_parts = []
		for pid in usable:
			rule = raw_rules.get(pid)
			if not isinstance(rule, dict):
				continue
			acts = [str(a).strip() for a in (rule.get("activities") or []) if str(a).strip()]
			note = " ".join(str(rule.get("instructions") or "").split())[:400]
			if acts or note:
				segs = []
				if acts:
					segs.append("activities: " + ", ".join(acts))
				if note:
					segs.append("instructions: " + note)
				routing_parts.append(f"{pid} -> {'; '.join(segs)}")
		if routing_parts:
			notices.append(f"PROVIDER ROUTING: {' | '.join(routing_parts)}.")
	deleg_instr = " ".join(str(gs.get("delegation_instructions") or "").split())[:1000]
	if deleg_instr:
		notices.append(f"DELEGATION INSTRUCTIONS: {deleg_instr}")
	if skipped:
		notices.append(f"QUOTA SKIP: avoid delegating to exhausted provider(s): {', '.join(skipped)} (threshold <= {thresholds.get('block_below_pct', 5):.0f}%).")
	if lows:
		notices.append(f"QUOTA LOW WARNING: {', '.join(lows)} (warn threshold <= {thresholds.get('warn_below_pct', 20):.0f}%) — check quota before heavy delegation.")
	return "\n".join(notices) if notices else None


def unread_inbox_notice():
	"""Surface unread master-inbox.jsonl posts (e.g. dashboard-submitted tasks) on the master's next turn."""
	inbox_path = os.path.join(STATE, "master-inbox.jsonl")
	if not os.path.isfile(inbox_path):
		return None
	try:
		with open(inbox_path, encoding="utf-8") as f:
			posts = [json.loads(line) for line in f if line.strip()]
	except Exception:
		return None
	if not posts:
		return None
	cur = 0
	try:
		with open(os.path.join(STATE, "master-inbox.cursor"), encoding="utf-8") as f:
			cur = int(f.read().strip() or 0)
	except Exception:
		cur = 0
	if len(posts) <= cur:
		return None
	unread = posts[cur:]
	latest = unread[-1] if isinstance(unread[-1], dict) else {}
	sender = str(latest.get("from") or "unknown")
	snip = " ".join(str(latest.get("text") or "").split())[:160]
	return (
		f'MASTER INBOX: {len(unread)} unread post(s) (#{cur + 1}..#{len(posts)}; latest from {sender}: "{snip}") '
		f'— run `python3 -I session-master-kit/master.py inbox` to process & decide, then `master.py ack {len(posts)}`.'
	)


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
	sid = str(data.get("session_id") or "default")
	nudges = P.pop_antigravity_nudges(STATE, sid) if proto == "antigravity" else []
	# Antigravity PreInvocation fires before every model call in a turn; only evaluate context size once per user turn (invocationNum == 0)
	if proto == "antigravity" and int(raw.get("invocationNum") or 0) != 0:
		P.emit_context_injection(proto, "PreInvocation", "\n".join(nudges) if nudges else None)
		return
	if data.get("agent_id"):
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", "\n".join(nudges) if nudges else None)
		return
	tp = os.path.expanduser(data.get("transcript_path") or "")
	is_subagent = bool(tp and "subagents" in tp.replace("\\", "/").split("/")[:-1])
	msg = None
	if tp and os.path.isfile(tp) and not is_subagent:
		msg = message(last_context(tp), path=tp)
	inbox_msg = None if is_subagent else unread_inbox_notice()
	policy_msg = None if is_subagent else provider_policy_notice()
	combined = "\n".join([x for x in ([msg, inbox_msg, policy_msg] + nudges) if x])
	P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", combined or None)


if __name__ == "__main__":
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(check(sys.argv[2]))
	try:
		main()
	except Exception:
		pass
	sys.exit(0)

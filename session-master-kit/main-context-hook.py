#!/usr/bin/env python3
"""Main-session context hook (session-master kit 9.6.0, opt-in). UserPromptSubmit hook, no matcher.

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
import importlib.util, json, os, sys, time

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
T = _KL.load("session_master_context_tuning", os.path.join(KIT_DIR, "context_tuning.py"))
T._REGISTRY = P	# context_tuning reads the provider tables (compaction commands, model windows) from this registry
if not P._CONTEXT_TUNING_MODULE:
	P._CONTEXT_TUNING_MODULE.append(T)	# providers.context_limits() reuses the module loaded here instead of executing it again

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
PROJECT = P.project_dir(KIT_DIR)
_FULL_CFG = P.load_config(PROJECT, KIT_DIR)
CFG = _FULL_CFG.get("main_context")
if not isinstance(CFG, dict):
	CFG = {}
STATE = P.state_dir(PROJECT, _FULL_CFG)
# A bad configuration or environment value falls back to the default: the hook must not fail.
SOFT = P.safe_int(os.environ.get("MAIN_CONTEXT_SOFT") or CFG.get("soft"), 200000)
HARD = P.safe_int(os.environ.get("MAIN_CONTEXT_HARD") or CFG.get("hard"), 300000)
BANNER = CFG.get("banner", "TIME FOR NEW SESSION!")
IDLE_CFG = CFG.get("idle_cold_cache") if isinstance(CFG.get("idle_cold_cache"), dict) else {}
IDLE_ENABLED = IDLE_CFG.get("enabled", True) is not False
IDLE_MIN_CTX = P.safe_int(IDLE_CFG.get("min_context"), 120000)
IDLE_MINUTES = P.safe_float(IDLE_CFG.get("idle_minutes"), 10.0)


def last_context(path, nbytes=524288):
	"""Last main-session (non-sidechain) usage near the end of the transcript (Claude, Antigravity/Gemini, Codex/GPT)."""
	return P.last_context_tokens(path, main_only=True, nbytes=nbytes)


def provider_for(path=None):
	"""Return the provider of the transcript PATH, else the session's provider hint, else the default provider."""
	return P.provider_of_transcript(path) if path else (P.env_provider_hint() or P.DEFAULT_PROVIDER)


def limits_for(path=None, model=None):
	"""Return (soft, hard, banner) for the main session of transcript PATH.

	The model of the transcript's last request (or MODEL) selects a tuned per-model limit when `context-tune` computed one;
	MAIN_CONTEXT_SOFT / MAIN_CONTEXT_HARD override everything.
	"""
	lim = P.resolve_provider_limits(CFG, path=path, defaults={"soft": 200000, "hard": 300000, "banner": BANNER})
	prov = provider_for(path)
	if model is None and path:
		model = P.last_model(path)
	limits = P.context_limits(prov, _FULL_CFG, P.saved_settings(STATE, _FULL_CFG), model=model or None, state=STATE)
	soft = P.safe_int(os.environ.get("MAIN_CONTEXT_SOFT"), limits["master_soft"])
	hard = P.safe_int(os.environ.get("MAIN_CONTEXT_HARD"), limits["master_context"])
	banner = lim.get("banner", BANNER)
	return soft, hard, banner


def level_of(ctx, soft=None, hard=None):
	"""Return 2 at or above the hard limit, 1 at or above the soft limit, else 0."""
	soft = SOFT if soft is None else soft
	hard = HARD if hard is None else hard
	return 2 if ctx >= hard else (1 if ctx >= soft else 0)


def compact_mode(prov):
	"""Return the compaction command (`/compact`, `/compress`) when the hard limit compacts this provider's session, else None.

	None (new-session hand-over as before) when `main_context.auto_compact` is false / mode "new_session", or the provider has no
	known compaction command.
	"""
	if T.compact_config(CFG)["mode"] != "compact":
		return None
	return T.compact_command(prov)


def compact_deferral(path=None):
	"""Return the reasons the master is not ready to compact yet (list of short phrases), or [] when it is READY.

	Runs `master.py compact-ready --json --transcript PATH` with the `ready_timeout` of `main_context.auto_compact`; every error,
	timeout or missing master.py counts as READY (the hook never blocks the compaction request on a failed check).
	"""
	import subprocess
	cfg = T.compact_config(CFG)
	master = os.path.join(KIT_DIR, "master.py")
	if not cfg["require_idle"] or not os.path.isfile(master):
		return []
	cmd = [sys.executable, "-I", master, "compact-ready", "--json"] + (["--transcript", path] if path else [])
	try:
		r = subprocess.run(cmd, cwd=PROJECT, capture_output=True, timeout=float(cfg["ready_timeout"]), **P.PC.text_kwargs())
		doc = json.loads(r.stdout)
		return [] if doc.get("ready", True) else [str(x) for x in doc.get("reasons") or []]
	except Exception:
		return []


def hard_message(ctx, hard, banner, prov, path=None):
	"""Return the line injected at or above the hard limit: compaction steps for providers that compact, else the hand-over banner.

	While the master is not idle and ready (`compact_deferral`, PATH = transcript) the compaction line is replaced by a single
	short `compaction deferred: <reasons>` note that asks for nothing.
	"""
	cmd = compact_mode(prov)
	if not cmd:
		return ("CONTEXT %dk >= %dk (main-context-hook): end EVERY output with the line `%s` and hand over now "
		        "(nothing running, rules written down, handover rewritten)." % (ctx // 1000, hard // 1000, banner))
	reasons = compact_deferral(path)
	if reasons:
		return "CONTEXT %dk >= %dk (main-context-hook): compaction deferred: %s." % (ctx // 1000, hard // 1000, "; ".join(reasons))
	return ("CONTEXT %dk >= %dk (main-context-hook): COMPACT NOW. 1) Rewrite the handover first (state, running agents, next steps): "
	        "it is what survives compaction. 2) Then ask the user for exactly one action, to type `%s`, and end EVERY output with the "
	        "line `TIME TO COMPACT: type %s` until the context is small again. Master role, lock and running agents are re-checked and "
	        "added back after compaction by the kit's compaction hooks." % (ctx // 1000, hard // 1000, cmd, cmd))


def retune_if_stale(now=None):
	"""Recompute the tuned limits when the cached result is stale (cheap stat calls otherwise); sync Claude windows when configured.

	Returns the new tuning document, or None when nothing was recomputed. Never raises.
	"""
	try:
		if not T.tune_config(_FULL_CFG)["enabled"] or not T.is_stale(STATE, _FULL_CFG, now=now):
			return None
		doc = T.run_tune(STATE, _FULL_CFG, P, now=now)
		target = T.compact_config(CFG)["claude_settings"]
		if target:
			path = target if os.path.isabs(target) else os.path.join(PROJECT, target)
			T.apply_claude_windows(path, T.claude_windows(doc, _FULL_CFG, P.saved_settings(STATE, _FULL_CFG), P), P.write_atomic)
		return doc
	except Exception:
		return None


def reinject_after_compaction(sid, ctx):
	"""Return the state text once after a compaction of session SID when no SessionStart(compact) hook added it, else None.

	A compaction counts as done when the PostCompact hook recorded it, or when the context CTX fell below 60 % of the context the
	PreCompact snapshot recorded (Gemini CLI has no PostCompact and no compact SessionStart).
	"""
	try:
		snap = T.read_snapshot(STATE)
		if not snap.get("pending") or str(snap.get("session_id") or "") != str(sid or ""):
			return None
		before = int(snap.get("context") or 0)
		if not snap.get("post_ts") and not (before and ctx and ctx < before * 0.6):
			return None
		T.mark_reinjected(STATE, P.write_atomic)
		return T.reinject_text(snap)
	except Exception:
		return None


def guard_notice(data, soft):
	"""10.10.0: the CRITICAL pre-compaction line (precompact_guard.py) while the handover is stale over SOFT, else None; fails open."""
	try:
		spec = _KL.spec("session_master_precompact_guard", os.path.join(KIT_DIR, "precompact_guard.py"))
		G = importlib.util.module_from_spec(spec)
		_prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec.loader.exec_module(G)
		finally:
			sys.dont_write_bytecode = _prev
		handover = _FULL_CFG.get("handover_file") or "docs/handover.md"
		reasons = G.stale_reasons(PROJECT, STATE, _FULL_CFG, handover, data, soft, last_context,
		                          since_of=P.context_over_since)
		return G.critical_text(reasons, "prompt") if reasons else None
	except Exception:
		return None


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


def message(ctx, path=None, now=None, model=None):
	"""Return the context lines for a main session at CTX tokens (limit banner, cold-cache warning), or None."""
	soft, hard, banner = limits_for(path, model=model)
	lvl = level_of(ctx, soft, hard)
	parts = []
	if lvl == 2:
		parts.append(hard_message(ctx, hard, banner, provider_for(path), path=path))
	elif lvl == 1:
		if compact_mode(provider_for(path)):
			parts.append("CONTEXT %dk (soft %dk, hard %dk): keep the handover current; at %dk the session compacts."
			             % (ctx // 1000, soft // 1000, hard // 1000, hard // 1000))
		else:
			parts.append("CONTEXT %dk (soft %dk, hard %dk): suggest a new session at the next natural break." % (ctx // 1000, soft // 1000, hard // 1000))
	cold = idle_cold_cache_message(ctx, path=path, now=now)
	if cold:
		parts.append(cold)
	return "\n".join(parts) if parts else None


def check(path):
	"""Dry run for transcript PATH: print its context and limits; exit code 0 = under soft, 1 = soft, 2 = hard, 3 = unreadable."""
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
	"""Return the provider_quota module (loaded from the kit folder), or None when it cannot be loaded."""
	pq_path = os.path.join(KIT_DIR, "provider_quota.py")
	if not os.path.isfile(pq_path):
		return None
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = _KL.spec("session_master_provider_quota", pq_path)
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
		# 10.8.1: cache-only (no codex app-server / agy usage / probe commands in the prompt path; the dashboard and `quota status`
		# refresh the caches) and only the enabled providers (was: all providers on every prompt)
		try:
			pq.set_cache_only(True)
			quotas = pq.probe_all_providers(state_dir=STATE, config=_FULL_CFG, general_settings=gs, providers=enabled)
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

	if pq is not None and hasattr(pq, "rank_providers_by_quota") and usable:
		usable = pq.rank_providers_by_quota(usable, quotas)

	is_multi = (not follow_only) and (len(enabled) > 1 or (enabled and master_prov and enabled != [master_prov]))
	notices = []
	local_unavailable = []
	if is_multi:
		cfg_tiers = P.model_tiers(_FULL_CFG, gs)
		parts = []
		effective_usable = []
		for pid in usable:
			tiers = cfg_tiers.get(pid) if isinstance(cfg_tiers.get(pid), dict) else P.DEFAULT_MODEL_TIERS.get(pid, {})
			raw_models = list(dict.fromkeys(str(v).strip() for v in tiers.values() if str(v or "").strip()))
			is_loc = pid in getattr(P, "LOCAL_PROVIDERS", ())
			if is_loc:
				installed = P.local_models(pid)[1]
				avail = [m for m in raw_models if P.model_installed(pid, m, installed)]
				for im in installed:
					if not any(P.model_installed(pid, im, [x]) for x in avail):
						avail.append(im)
				if not avail:
					local_unavailable.append(pid)
					continue
				raw_models = avail
			models = "/".join(raw_models)
			q = quotas.get(pid)
			if q and q.get("remaining_pct") is not None:
				st_suf = ", exhausted" if q.get("status") == "exhausted" else (", low" if q.get("status") == "low" else "")
				qtag = f", {q['remaining_pct']:.0f}% left{st_suf}"
			elif is_loc:
				qtag = ", local"
			else:
				qtag = ""
			cli = (P.PROVIDER_METADATA.get(pid, {}) or {}).get("subagent_cli") or ""
			clitag = f", cli: `{cli}`" if (cli and pid != master_prov) else ""
			parts.append(f"{pid} ({models}{qtag}{clitag})" if models else pid)
			effective_usable.append(pid)
		if parts:
			notices.append(
				f"PROVIDER POLICY (multi-provider enabled): prefer providers/models with remaining quota (deprioritize low/exhausted); "
				f"master session may use/delegate models across {', '.join(parts)}."
			)
		else:
			notices.append("PROVIDER POLICY WARNING: all enabled providers are currently exhausted or have no available models.")
		raw_rules = gs.get("provider_rules") if isinstance(gs.get("provider_rules"), dict) else {}
		routing_parts = []
		for pid in effective_usable:
			rule = raw_rules.get(pid)
			if not isinstance(rule, dict):
				continue
			note = " ".join(str(rule.get("instructions") or "").split())[:400]
			complexity = " ".join(str(rule.get("complexity") or "").replace("_", " ").replace("-", " ").split())
			if note or complexity:
				segs = []
				if note:
					segs.append("instructions: " + note)
				if complexity:
					segs.append("complexity: " + complexity.lower())
				routing_parts.append(f"{pid} -> {'; '.join(segs)}")
		if routing_parts:
			notices.append(f"PROVIDER ROUTING: {' | '.join(routing_parts)}.")
	if enabled:
		notices.append("SUB-AGENT MODEL TIERS: default mid for implementation and review, light for lookups and mechanical work. "
		               "Use top for design and deep for research only with --task and --model-reason. "
		               "Select the target with master.py brief JOB --provider P --model TIER.")
	if local_unavailable:
		notices.append(f"LOCAL MODELS UNAVAILABLE: {', '.join(local_unavailable)} has no locally installed models — do not delegate to it.")
	deleg_instr = " ".join(str(gs.get("delegation_instructions") or "").split())[:1000]
	if deleg_instr:
		notices.append(f"DELEGATION INSTRUCTIONS: {deleg_instr}")
	if skipped:
		notices.append(f"QUOTA SKIP: avoid delegating to exhausted provider(s): {', '.join(skipped)} (threshold <= {thresholds.get('block_below_pct', 5):.0f}%).")
	if lows:
		notices.append(f"QUOTA LOW WARNING: {', '.join(lows)} (warn threshold <= {thresholds.get('warn_below_pct', 20):.0f}%) — check quota before heavy delegation.")
	try:
		mq_path = os.path.join(KIT_DIR, "model_quality.py")
		if os.path.isfile(mq_path):
			spec = _KL.spec("session_master_model_quality", mq_path)
			mq = importlib.util.module_from_spec(spec)
			_prev_bc = sys.dont_write_bytecode
			sys.dont_write_bytecode = True	# no __pycache__ in the kit folder
			try:
				spec.loader.exec_module(mq)
			finally:
				sys.dont_write_bytecode = _prev_bc
			if mq.load_records(PROJECT, _FULL_CFG):
				hint = mq.format_routing_hint(PROJECT, enabled_providers=usable, config=_FULL_CFG)
				if hint: notices.append(hint)
	except Exception:
		pass
	return "\n".join(notices) if notices else None


def _is_master_session(session_id):
	"""False when the master lock names another session than SESSION_ID (only the master can acknowledge inbox posts); True when unknown."""
	try:
		with open(os.path.join(STATE, "master.json"), encoding="utf-8") as f:
			lk = json.load(f)
		owner = str(lk.get("session_id") or lk.get("thread_id") or "") if isinstance(lk, dict) else ""
	except Exception:
		return True
	return not owner or not session_id or owner == str(session_id)


def unread_inbox_notice(session_id=None):
	"""Surface unread master-inbox.jsonl posts (e.g. dashboard-submitted tasks) on the master's next turn; nothing for other sessions."""
	inbox_path = os.path.join(STATE, "master-inbox.jsonl")
	if not os.path.isfile(inbox_path) or not _is_master_session(session_id):
		return None
	posts = []
	try:
		with open(inbox_path, encoding="utf-8", errors="replace") as f:
			for line in f:
				if not line.strip():
					continue
				try:
					posts.append(json.loads(line))
				except ValueError:
					posts.append({})	# a corrupt line keeps its position so the read cursor stays aligned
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


def shared_rag_notice():
	"""Remind master and sub-agents to query and update the shared SQLite RAG store when present."""
	rag_dir = os.path.join(STATE, "rag")
	dbs = [n for n in ("docs.sqlite", "code.sqlite") if os.path.isfile(os.path.join(rag_dir, n))]
	if not dbs:
		return None
	return (
		f"SHARED SQLITE RAG ({rag_dir}: {', '.join(dbs)}): query `python3 -I session-master-kit/doc-search.py q|section` "
		f"and `code-search.py q|def|outline|callers` before reading large docs/code; after editing docs or source files, "
		f"re-index with `doc-search.py index` / `code-search.py index` so all agents share fresh references."
	)


def _policy_budget():
	"""Seconds the provider policy may take inside the prompt hook ($MAIN_CONTEXT_POLICY_BUDGET, default 3; hook timeout is 10)."""
	try:
		return max(0.1, float(os.environ.get("MAIN_CONTEXT_POLICY_BUDGET") or 3.0))
	except ValueError:
		return 3.0


def _time_boxed(fn, seconds):
	"""10.8.1: run FN in a daemon thread; None when it does not finish within SECONDS (the hook then emits the rest without it)."""
	import threading
	box = []
	t = threading.Thread(target=lambda: box.append(_safe(fn)), daemon=True)
	t.start()
	t.join(seconds)
	return box[0] if box else None


def _safe(fn):
	"""Call `fn()` and return its result, or None when it raises."""
	try:
		return fn()
	except Exception:
		return None


def main():
	"""Hook entry point: at each user prompt inject the context-size banner, unread inbox notice, provider policy and search notices.

	Sub-agents only receive the search notice. Disabled by MAIN_CONTEXT_OFF=1 or the `enabled` setting. The `--check TRANSCRIPT`
	dry run is handled before main() is called.
	"""
	if os.environ.get("MAIN_CONTEXT_OFF") == "1" or CFG.get("enabled") is False:
		return
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	sid = str(data.get("session_id") or "default")
	nudges = P.pop_nudges(proto, STATE, sid)	# [] unless the protocol has "queued_nudges"
	# some hosts fire the per-turn hook before every model call of a turn; evaluate the context size once per user turn
	if P.repeat_invocation(proto, raw):
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", "\n".join(nudges) if nudges else None)
		return
	rag_msg = shared_rag_notice()
	if data.get("agent_id"):
		sub_combined = "\n".join([x for x in ([rag_msg] + nudges) if x])
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", sub_combined or None)
		return
	tp = os.path.expanduser(data.get("transcript_path") or "")
	is_subagent = bool(tp and P.is_agent_transcript(tp))
	msg = None
	if tp and os.path.isfile(tp) and not is_subagent:
		retune_if_stale()	# per-model limits from the session statistics (cached; recomputed at most every max_age_hours)
		ctx = last_context(tp)
		msg = message(ctx, path=tp)	# 10.8.1: the context banner is computed first and always emitted
		guard_msg = guard_notice(data, limits_for(tp)[0])
		if guard_msg:
			msg = "\n".join(x for x in (msg, guard_msg) if x)
		state_msg = reinject_after_compaction(sid, ctx)
		if state_msg:
			msg = "\n".join(x for x in (state_msg, msg) if x)
	inbox_msg = None if is_subagent else unread_inbox_notice(data.get("session_id"))
	policy_msg = None if is_subagent else _time_boxed(provider_policy_notice, _policy_budget())
	combined = "\n".join([x for x in ([msg, inbox_msg, policy_msg, rag_msg] + nudges) if x])
	P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", combined or None)


if __name__ == "__main__":
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		sys.exit(check(sys.argv[2]))
	try:
		main()
	except Exception:
		pass
	sys.exit(0)

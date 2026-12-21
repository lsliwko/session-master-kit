"""Code of main-context-hook.py: the script is a thin entry point that loads this module."""
import importlib.util, json, os, re, sys, time


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)
T = _KL.load("session_master_context_tuning", os.path.join(KIT_DIR, "context_tuning.py"))
T._REGISTRY = P	# context_tuning reads the provider tables (compaction commands, model windows) from this registry
if not P._CONTEXT_TUNING_MODULE:
	P._CONTEXT_TUNING_MODULE.append(T)	# providers.context_limits() reuses the module loaded here instead of executing it again

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
from smk import project as _project  # noqa: E402
from smk.providers.protocol import audit_ids
from smk.search import paths
from smk.session import tier_notice
_REC = _project.build(KIT_DIR)
PROJECT, _FULL_CFG = _REC.path, _REC.config
CFG = _FULL_CFG.get("main_context")
if not isinstance(CFG, dict):
	CFG = {}
STATE = _REC.state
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


def compact_mode(prov, protocol=None, path=None):
	"""Return the compaction command (`/compact`, `/compress`) when the hard limit compacts this provider's session, else None.

	None (new-session hand-over as before) when `main_context.auto_compact` is false / mode "new_session", or the provider has no
	known compaction command.
	"""
	if T.compact_config(CFG)["mode"] != "compact":
		return None
	owner = P.protocol_owner(protocol)
	if path and (owner is None or owner.NAME != prov):
		protocol = P.detect_transcript_format(path)
	return T.compact_command(prov, protocol)


def native_window(prov, path=None, model=None):
	"""The compaction window the host settings already hold for this session's model, or None (the host does not compact)."""
	try:
		model = model or (P.last_model(path) if path else None)
		owner = P.get_provider(prov)
		if not model or not owner.COMPACT_SETTINGS_FILE:
			return None
		window = owner.held_compact_window(os.path.join(PROJECT, owner.COMPACT_SETTINGS_FILE), model)
		return window if type(window) is int and window > 0 else None
	except Exception:
		return None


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


def hard_message(ctx, hard, banner, prov, path=None, protocol=None):
	"""Return the line injected at or above the hard limit: compaction steps for providers that compact, else the hand-over banner.

	While the master is not idle and ready (`compact_deferral`, PATH = transcript) the compaction line is replaced by a single
	short `compaction deferred: <reasons>` note that asks for nothing.
	"""
	cmd = compact_mode(prov, protocol, path)
	window = None if cmd else native_window(prov, path)
	if window:
		return ("CONTEXT %dk >= %dk (main-context-hook): keep the handover current (state, running agents, next steps); "
		        "the host compacts this session at %dk." % (ctx // 1000, hard // 1000, window // 1000))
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
	"""Recompute the tuned limits when the cached result is stale (cheap stat calls otherwise); sync native compaction settings when configured.

	Returns the new tuning document, or None when nothing was recomputed. Never raises.
	"""
	try:
		if not T.tune_config(_FULL_CFG)["enabled"] or not T.is_stale(STATE, _FULL_CFG, now=now):
			return None
		doc = T.run_tune(STATE, _FULL_CFG, P, now=now)
		target = T.compact_config(CFG)["claude_settings"]
		if target:
			path = target if os.path.isabs(target) else os.path.join(PROJECT, target)
			T.apply_claude_windows(path, T.claude_windows(doc, _FULL_CFG, P.saved_settings(STATE, _FULL_CFG), P, STATE), P.write_atomic)
		target = T.compact_config(CFG)["gemini_settings"]
		if target:
			path = target if os.path.isabs(target) else os.path.join(PROJECT, target)
			T.apply_gemini_windows(path, T.gemini_windows(doc, _FULL_CFG, P.saved_settings(STATE, _FULL_CFG)), P.write_atomic)
		return doc
	except Exception:
		return None


def reinject_after_compaction(sid, ctx):
	"""Return the state text once after a compaction of session SID when no SessionStart(compact) hook added it, else None.

	A compaction counts as done when the PostCompact hook recorded it, or when the context CTX fell below 60 % of the context the
	snapshot recorded (Gemini CLI and Antigravity have no PostCompact or compact SessionStart).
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


def snapshot_antigravity(data, ctx, soft):
	"""Save the master's state above the soft limit, since Antigravity has no PreCompact hook."""
	if ctx < soft or not compact_mode("gemini", "antigravity") or not data.get("session_id") or not _is_master_session(data["session_id"]):
		return
	try:
		spec = _KL.spec("session_master_compact_snapshot", os.path.join(KIT_DIR, "master.py"))
		master = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(master)
		master.attach_facade(master, eager=False)
		is_master, snap = master.compaction_snapshot(data)
		if is_master:
			previous = T.read_snapshot(STATE)
			if previous.get("pending") and previous.get("session_id") == snap["session_id"]:
				# Keep the largest context until a compaction is detected, even across smaller drops.
				snap["context"] = max(snap["context"], P.safe_int(previous.get("context"), 0))
			T.write_snapshot(STATE, snap, P.write_atomic)
	except Exception:
		pass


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


def message(ctx, path=None, now=None, model=None, protocol=None, soft_due=True):
	"""Return the context lines for a main session at CTX tokens (limit banner, cold-cache warning), or None.

	SOFT_DUE False leaves out the soft-limit line (it was shown in this session for the same 10k step); the hard line always shows.
	"""
	soft, hard, banner = limits_for(path, model=model)
	lvl = level_of(ctx, soft, hard)
	parts = []
	if lvl == 2:
		parts.append(hard_message(ctx, hard, banner, provider_for(path), path=path, protocol=protocol))
	elif lvl == 1 and soft_due:
		if compact_mode(provider_for(path), protocol, path) or native_window(provider_for(path), path, model):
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
	notices = []
	for pid in enabled:
		q = quotas.get(pid)
		if q and q.get("status") == "login_required":
			notices.append(f"LOGIN REQUIRED: do not delegate to {pid}. {q['detail']}")
			continue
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
				rule = {}
			note = " ".join(str(rule.get("instructions") or "").split())[:400]
			complexity = " ".join(P.rule_complexity(pid, rule).replace("_", " ").replace("-", " ").split())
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
		notices.append(tier_notice.NOTICE)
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
	try:
		sf = P.PC.state_files()
		with sf.locked(os.path.join(STATE, "master.json"), sf.HOOK_WAIT, suffix=".flock"):
			if os.path.exists(inbox_path + ".pending"):
				return "MASTER INBOX: run `master.py inbox` to finish archive recovery and check unread posts."
			posts = [p or {} for _, p, _ in sf.read_jsonl(inbox_path, sf.is_object, errors="replace")]
			cur = sf.read_json(os.path.join(STATE, "master-inbox.cursor"), 0, int)
			offset = sf.read_json(inbox_path + ".offset", 0, int)
	except OSError:
		return None
	if len(posts) <= cur:
		return None
	unread = [(i, p) for i, p in enumerate(posts[cur:], offset + cur + 1) if not p.get("handled")]
	if not unread:
		return None
	first_id, last_id = unread[0][0], unread[-1][0]
	latest = unread[-1][1]
	sender = str(latest.get("from") or "unknown")
	snip = " ".join(str(latest.get("text") or "").split())[:160]
	return (
		f'MASTER INBOX: {len(unread)} unread post(s) (#{first_id}..#{last_id}; latest from {sender}: "{snip}") '
		f'— run `python3 -I session-master-kit/master.py inbox` to process & decide, then `master.py ack {last_id}`.'
	)


def shared_rag_notice():
	"""Remind master and sub-agents to query and update the shared SQLite RAG store when present."""
	rag_dir = P.env_rag_dir() or os.path.join(STATE, "rag")
	projects = _REC.registry
	files = paths.indexes(PROJECT, _FULL_CFG, rag_dir, projects, projects.current() if projects else "home")
	dbs = [files[k] for k in ("doc", "code") if os.path.isfile(files[k])]
	if not dbs:
		return None
	return (
		f"SHARED SQLITE RAG ({', '.join(dbs)}): query `python3 -I session-master-kit/doc-search.py q|section` "
		f"and `code-search.py q|def|outline|callers` before reading large docs/code; after editing docs or source files, "
		f"re-index with `doc-search.py index` / `code-search.py index` so all agents share fresh references."
	)


PCT_LEFT = re.compile(r"\d+(?:\.\d+)?% (?:\w+ )?left")	# a quota percentage moving is no meaningful change
UPDATE_PART = 240	# characters per changed line in the PROVIDER UPDATE line


def _kind(line):
	"""Notice kind of a provider block line: its label before the first colon."""
	return line.split(":", 1)[0][:60]


def provider_block(sid, text, group="provider"):
	"""TEXT (provider policy, routing, search index lines) in full once per session and after a compaction; afterwards one
	PROVIDER UPDATE line naming only the lines whose meaning changed (a provider usable, low, exhausted; a rule or tier). None
	when nothing changed."""
	lines = [l for l in (text or "").splitlines() if l.strip()]
	kinds = {}
	for line in lines:
		kinds.setdefault(_kind(line), []).append(line)
	fresh, changed = tier_notice.deliver(STATE, sid, group, {k: PCT_LEFT.sub("left", "\n".join(v)) for k, v in kinds.items()})
	if fresh:
		return "\n".join(lines) or None
	parts = []
	for k in changed:
		part = " ".join(kinds[k]) if k in kinds else k + " cleared"
		parts.append(part if len(part) <= UPDATE_PART else part[:UPDATE_PART - 3] + "...")
	return "PROVIDER UPDATE: " + " | ".join(parts) if parts else None


def changed_only(sid, group, text):
	"""TEXT when it differs from what this session was last shown for GROUP (or after a compaction), else None."""
	fresh, changed = tier_notice.deliver(STATE, sid, group, {"text": text})
	return text if text and (fresh or changed) else None


def _first_hook(sid, kind):
	"""True unless prompt-hook already printed the line KIND for this prompt (tier_notice.first_hook); fails open."""
	try:
		return tier_notice.first_hook(STATE, sid, kind, "main-context-hook")
	except Exception:
		return True


def soft_step_due(sid, ctx, soft, hard):
	"""True when the soft-limit line is due: once on reaching SOFT, then once per further 10k tokens (below HARD)."""
	if not soft or not soft <= ctx < hard:
		return True
	return changed_only(sid, "context", "soft+%d" % ((ctx - soft) // 10000)) is not None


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
	tier_sid = audit_ids(data)[0]
	nudges = P.pop_nudges(proto, STATE, sid)	# [] unless the protocol has "queued_nudges"
	# some hosts fire the per-turn hook before every model call of a turn; evaluate the context size once per user turn
	if P.repeat_invocation(proto, raw):
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", "\n".join(nudges) if nudges else None)
		return
	rag_msg = shared_rag_notice()
	if data.get("agent_id"):
		rag_msg = provider_block("%s#%s" % (tier_sid or sid, data["agent_id"]), rag_msg, "search") if rag_msg else None
		sub_combined = "\n".join([x for x in ([rag_msg] + nudges) if x])
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", sub_combined or None)
		return
	tp = os.path.expanduser(data.get("transcript_path") or "")
	is_subagent = bool(tp and P.is_agent_transcript(tp))
	msg = None
	if tp and os.path.isfile(tp) and not is_subagent:
		retune_if_stale()	# per-model limits from the session statistics (cached; recomputed at most every max_age_hours)
		ctx = last_context(tp)
		state_msg = reinject_after_compaction(sid, ctx)
		if state_msg:
			tier_notice.reset(STATE, tier_sid)	# the compacted context gets every notice again
		soft, hard = limits_for(tp)[:2]
		msg = message(ctx, path=tp, protocol=proto, soft_due=soft_step_due(tier_sid, ctx, soft, hard))	# computed first, hard line always
		guard_msg = guard_notice(data, soft)
		if guard_msg and _first_hook(tier_sid, "critical"):	# prompt-hook carries the same line
			msg = "\n".join(x for x in (msg, guard_msg) if x)
		if state_msg:
			msg = "\n".join(x for x in (state_msg, msg) if x)
		elif proto == "antigravity":
			snapshot_antigravity(data, ctx, soft)
	if is_subagent:
		inbox_msg = policy_msg = None
	else:
		inbox_msg = changed_only(tier_sid, "inbox", unread_inbox_notice(data.get("session_id")))
		policy_msg = _time_boxed(provider_policy_notice, _policy_budget())
		if policy_msg is not None:	# None = no policy or over its time budget: the recorded block stays as it is
			lines = policy_msg.splitlines()
			tier = tier_notice.NOTICE in lines and changed_only(tier_sid, "tier", tier_notice.NOTICE)	# shared with the Agent hook
			policy_msg = provider_block(tier_sid, "\n".join(l for l in lines if l != tier_notice.NOTICE))
			policy_msg = "\n".join(x for x in (policy_msg, tier) if x) or None
	rag_msg = provider_block(tier_sid, rag_msg, "search") if rag_msg else None
	combined = "\n".join([x for x in ([msg, inbox_msg, policy_msg, rag_msg] + nudges) if x])
	P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", combined or None)

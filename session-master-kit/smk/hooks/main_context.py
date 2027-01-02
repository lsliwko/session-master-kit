"""Code of main-context-hook.py: the script is a thin entry point that loads this module."""
import importlib.util, json, os, re, sys, time


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)
from smk.usage import context_tuning as T  # noqa: E402
T._REGISTRY = P	# context_tuning reads the provider tables (compaction commands, model windows) from this registry
if not P._CONTEXT_TUNING_MODULE:
	P._CONTEXT_TUNING_MODULE.append(T)	# providers.context_limits() reuses the module loaded here instead of executing it again

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
from smk import project as _project  # noqa: E402
from smk.project import folders  # noqa: E402
from smk.hooks.precompact_guard import KEEP  # noqa: E402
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
HARD = P.safe_int(os.environ.get("MAIN_CONTEXT_HARD") or CFG.get("hard"), P.ROLE_DEFAULT)
BANNER = CFG.get("banner", "TIME FOR NEW SESSION!")
IDLE_CFG = CFG.get("idle_cold_cache") if isinstance(CFG.get("idle_cold_cache"), dict) else {}
IDLE_ENABLED = IDLE_CFG.get("enabled", True) is not False
IDLE_MIN_CTX = P.safe_int(IDLE_CFG.get("min_context"), 120000)
IDLE_MINUTES = P.safe_float(IDLE_CFG.get("idle_minutes"), 0.0)	# 0 = the cache lifetime of the session's provider
LOCAL_PROBE_TIMEOUT = 2.0	# seconds for the local model check: a loopback server on a busy machine can take ~0.5 s, a stopped one refuses at once


def last_context(path, nbytes=524288):
	"""Last main-session (non-sidechain) usage near the end of the transcript (Claude, Antigravity/Gemini, Codex/GPT)."""
	return P.last_context_tokens(path, main_only=True, nbytes=nbytes)


def provider_for(path=None):
	"""Return the provider of the transcript PATH, else the session's provider hint, else the default provider."""
	return P.provider_of_transcript(path) if path else (P.env_provider_hint() or P.DEFAULT_PROVIDER)


def limits_for(path=None, model=None):
	"""Return (hard, banner) for the main session of transcript PATH: the master limit of its provider (providers.role_limit(); one
	value for every model, capped by the window of the transcript's last model or MODEL; MAIN_CONTEXT_HARD wins)."""
	lim = P.resolve_provider_limits(CFG, path=path, defaults={"banner": BANNER})
	prov = provider_for(path)
	if model is None and path:
		model = P.last_model(path)
	hard = P.role_limit(prov, "master", _FULL_CFG, P.saved_settings(STATE, _FULL_CFG), model=model or None)["tokens"]
	return hard, lim.get("banner", BANNER)


def level_of(ctx, hard=None):
	"""Return 2 at or above the hard limit, else 0 (there is no soft limit)."""
	hard = HARD if hard is None else hard
	return 2 if ctx >= hard else 0


def compact_mode(prov, protocol=None, path=None):
	"""Return the compaction command (`/compact`) when the hard limit compacts this provider's session, else None.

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


def compaction_point(prov, path=None, model=None):
	"""Return (the context at which the host compacts this session, a warning or None) for a held window, or None without one.

	The point is the held window minus the provider's COMPACT_MARGIN. The host reads the window when a session starts, so a changed
	setting reaches new sessions only: the warning names this session's last automatic compaction (transcript PATH) when it came
	more than 10k from the point.
	"""
	window = native_window(prov, path, model)
	if not window:
		return None
	owner = P.get_provider(prov)
	point = window - owner.COMPACT_MARGIN
	try:
		seen = [e["pre_tokens"] for e in owner.compaction_events(PROJECT, None, path=path) or ()
		        if e.get("trigger") == "automatic" and not e.get("approximate") and e.get("pre_tokens")] if path else []
	except Exception:
		seen = []
	if not seen or abs(seen[-1] - point) <= 10000:
		return point, None
	return point, ("the setting (window %d) compacts at about %dk, but this session's last automatic compaction came at %dk: the host "
	               "reads the window when a session starts, so expect about %dk until a new session"
	               % (window, point // 1000, seen[-1] // 1000, seen[-1] // 1000))


def compact_deferral(path=None, own=False):
	"""Return the reasons the master is not ready to compact yet (list of short phrases), or [] when it is READY.

	Runs `master.py compact-ready --json --transcript PATH` with the `ready_timeout` of `main_context.auto_compact`; every error,
	timeout or missing master.py counts as READY (the hook never blocks the compaction request on a failed check). OWN = the
	session compacts itself: only what compaction could spoil counts (`compact-ready --self`).
	"""
	import subprocess
	cfg = T.compact_config(CFG)
	master = os.path.join(KIT_DIR, "master.py")
	if not cfg["require_idle"] or not os.path.isfile(master):
		return []
	cmd = [sys.executable, "-I", master, "compact-ready", "--json"] + (["--transcript", path] if path else []) + (["--self"] if own else [])
	try:
		r = subprocess.run(cmd, cwd=PROJECT, capture_output=True, timeout=float(cfg["ready_timeout"]), **P.PC.text_kwargs())
		doc = json.loads(r.stdout)
		return [] if doc.get("ready", True) else [str(x) for x in doc.get("reasons") or []]
	except Exception:
		return []


def deferred_line(ctx, hard, reasons):
	"""The note of a compaction that is put off: it asks for nothing."""
	return "CONTEXT %dk >= %dk (main-context-hook): compaction deferred: %s." % (ctx // 1000, hard // 1000, "; ".join(reasons))


def hard_message(ctx, hard, banner, prov, path=None, protocol=None, own=False):
	"""Return the line injected at or above the hard limit: compaction steps for providers that compact, else the hand-over banner.

	While the master is not idle and ready (`compact_deferral`, PATH = transcript) the compaction line is replaced by a single
	short `compaction deferred: <reasons>` note that asks for nothing. OWN = this session compacts itself (`self_compacts`):
	the line names the marker (from HINT_MIN on: below it the mod ignores it) and asks the user for nothing, in both modes, unless
	compaction could spoil something just now (deferred note).
	"""
	if own and ctx >= HINT_MIN:
		reasons = compact_deferral(own=True)
		if reasons:
			return deferred_line(ctx, hard, reasons)
		return ("CONTEXT %dk >= %dk (main-context-hook): COMPACT NOW. 1) %s. 2) Rewrite the handover (state, running agents, next "
		        "steps). 3) Then end the answer with [[compact now]]: the session compacts itself." % (ctx // 1000, hard // 1000, KEEP.capitalize()))
	cmd = compact_mode(prov, protocol, path)
	point = None if cmd else compaction_point(prov, path)
	if point:
		return ("CONTEXT %dk >= %dk (main-context-hook): keep the handover current (state, running agents, next steps); "
		        "the host compacts this session at about %dk%s." % (ctx // 1000, hard // 1000, point[0] // 1000,
		                                                           "; " + point[1] if point[1] else ""))
	if not cmd:
		return ("CONTEXT %dk >= %dk (main-context-hook): end EVERY output with the line `%s` and hand over now "
		        "(nothing running, rules written down, handover rewritten)." % (ctx // 1000, hard // 1000, banner))
	reasons = compact_deferral(path)
	if reasons:
		return deferred_line(ctx, hard, reasons)
	return ("CONTEXT %dk >= %dk (main-context-hook): COMPACT NOW. 1) %s. 2) Rewrite the handover (state, running agents, next steps): "
	        "it is what survives compaction. 3) Then ask the user for exactly one action, to type `%s`, and end EVERY output with the "
	        "line `TIME TO COMPACT: type %s` until the context is small again. Master role, lock and running agents are re-checked and "
	        "added back after compaction by the kit's compaction hooks." % (ctx // 1000, hard // 1000, KEEP.capitalize(), cmd, cmd))


def retune_if_stale(now=None):
	"""Recompute the cached tuning recommendation when it is stale (cheap stat calls otherwise). Recommend only: no limit and no
	host setting is written here. Returns the new tuning document, or None when nothing was recomputed. Never raises."""
	try:
		return T.retune_if_stale(STATE, _FULL_CFG, P, now=now)
	except Exception:
		return None


HINT_AT = 0.93	# share of the master's hard limit from which the self-compaction hint is due ...
HINT_RESERVE = 20000	# ... earlier where that leaves fewer tokens than this to save the notes ...
HINT_MIN = 100000	# ... but not below this context: the mod ignores the marker there


def self_compacts(sid, prov):
	"""True when session SID holds the master claim, the setting "self_compaction" is on and PROV can compact itself."""
	try:
		with open(os.path.join(STATE, "master.json"), encoding="utf-8") as f:
			lock = json.load(f)
		owner = lock.get("session_id") or lock.get("thread_id")
		if not lock.get("name") or str(owner) != str(sid):
			return False
		host = P.get_provider(prov)
		return bool(P.self_compaction_on(P.saved_settings(STATE, _FULL_CFG)) and not os.path.exists(host.failure_mark(STATE, sid))
		            and not host.self_compaction_problem())
	except Exception:
		return False


def self_compaction_hint(tier_sid, ctx, hard):
	"""Return the hint of a self-compacting master (`self_compacts`), once per crossing of its threshold, else None.

	The threshold is HINT_AT of the HARD limit, at least HINT_RESERVE below it.

	A context below the threshold, a compaction (tier_notice.reset) or a deferral (`compact_deferral`) arms it again.
	"""
	over = ctx >= max(min(hard * HINT_AT, hard - HINT_RESERVE), HINT_MIN)
	try:
		fresh, changed = tier_notice.deliver(STATE, tier_sid, "compact-hint", {"over": "1" if over else ""})
	except Exception:
		return None
	if not over or not (fresh or changed):
		return None
	if compact_deferral(own=True):
		tier_notice.deliver(STATE, tier_sid, "compact-hint", {"over": ""})	# due again when nothing puts it off
		return None
	return ("Context %dk of %dk: compact at the next clean point: 1) %s; 2) rewrite the handover; 3) then end the answer with "
	        "[[compact now]]" % (ctx // 1000, hard // 1000, KEEP))


def reinject_after_compaction(sid, ctx):
	"""Return the state text once after a compaction of session SID when no SessionStart(compact) hook added it, else None.

	A compaction counts as done when the PostCompact hook recorded it, or when the context CTX fell below 60 % of the context the
	snapshot recorded (Antigravity has no PostCompact or compact SessionStart).
	"""
	try:
		snap = T.read_snapshot(STATE)
		if not snap.get("pending") or str(snap.get("session_id") or "") != str(sid or ""):
			return None
		before = int(snap.get("context") or 0)
		if not snap.get("post_ts") and not (before and ctx and ctx < before * 0.6):
			return None
		T.mark_reinjected(STATE, P.write_atomic, snapshot=snap)
		return T.reinject_text(snap)
	except Exception:
		return None


def snapshot_antigravity(data, ctx, hard):
	"""Save the master's state at the hard limit, since Antigravity has no PreCompact hook."""
	if ctx < hard or not compact_mode("gemini", "antigravity") or not data.get("session_id") or not _is_master_session(data["session_id"]):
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


def guard_notice(data, hard):
	"""10.10.0: the CRITICAL pre-compaction line (precompact_guard.py) while the handover is stale over HARD, else None; fails open."""
	try:
		from smk.hooks import precompact_guard as G
		handover = _FULL_CFG.get("handover_file") or "docs/handover.md"
		reasons = G.stale_reasons(PROJECT, STATE, _FULL_CFG, handover, data, hard, last_context,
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
	limit = IDLE_MINUTES
	if limit <= 0:
		prov = P.get_provider(provider_for(path))
		limit = (prov.cache_lifetime_minutes(path) if prov else None) or 10.0
	if idle_min >= limit:
		return ("COLD CACHE WARNING (main-context-hook): session is at %dk context after %.0f min idle "
		        "(prompt cache expired). Continuing burns ~%dk fresh input tokens; prefer starting a fresh handover session (~16k)."
		        % (ctx // 1000, idle_min, ctx // 1000))
	return None


def message(ctx, path=None, now=None, model=None, protocol=None, own=False):
	"""Return the context lines for a main session at CTX tokens (the one hard-limit reminder, cold-cache warning), or None."""
	hard, banner = limits_for(path, model=model)
	parts = []
	if level_of(ctx, hard) == 2:
		parts.append(hard_message(ctx, hard, banner, provider_for(path), path=path, protocol=protocol, own=own))
	cold = idle_cold_cache_message(ctx, path=path, now=now)
	if cold:
		parts.append(cold)
	return "\n".join(parts) if parts else None


def check(path):
	"""Dry run for transcript PATH: print its context and limits; exit code 0 = under the hard limit, 2 = at or above it, 3 = unreadable."""
	try:
		ctx = last_context(path)
	except Exception as ex:
		print("cannot read %s: %s" % (path, ex))
		return 3
	hard, _ = limits_for(path)
	lvl = level_of(ctx, hard)
	print("%s: context %dk, hard %dk -> %s" % (os.path.basename(path), ctx // 1000, hard // 1000, "HARD" if lvl else "ok"))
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
			quotas = {pid: P.get_provider(pid).worker_quota(q) for pid, q in quotas.items()}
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
	local_unknown = []	# the local server did not answer: its models are unknown, not missing
	if is_multi:
		cfg_tiers = P.model_tiers(_FULL_CFG, gs)
		parts = []
		effective_usable = []
		for pid in usable:
			tiers = cfg_tiers.get(pid) if isinstance(cfg_tiers.get(pid), dict) else P.DEFAULT_MODEL_TIERS.get(pid, {})
			raw_models = list(dict.fromkeys(str(v).strip() for v in tiers.values() if str(v or "").strip()))
			is_loc = pid in getattr(P, "LOCAL_PROVIDERS", ())
			if is_loc:
				status, installed = P.local_models(pid, timeout=LOCAL_PROBE_TIMEOUT)
				avail = [m for m in raw_models if P.model_installed(pid, m, installed)]
				for im in installed:
					if not any(P.model_installed(pid, im, [x]) for x in avail):
						avail.append(im)
				if not avail:
					(local_unavailable if status == "empty" else local_unknown).append(pid)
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
			cli = getattr(P.get_provider(pid), "SUBAGENT_CLI", "")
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
	if local_unknown:
		notices.append(f"LOCAL MODELS UNKNOWN: {', '.join(local_unknown)} did not answer the model check (server stopped or busy) — do not delegate to it until it answers.")
	deleg_instr = " ".join(str(gs.get("delegation_instructions") or "").split())[:1000]
	if deleg_instr:
		notices.append(f"DELEGATION INSTRUCTIONS: {deleg_instr}")
	if skipped:
		notices.append(f"QUOTA SKIP: avoid delegating to exhausted provider(s): {', '.join(skipped)} (threshold <= {thresholds['block_below_pct']:.0f}%).")
	if lows:
		notices.append(f"QUOTA LOW WARNING: {', '.join(lows)} (warn threshold <= {thresholds['warn_below_pct']:.0f}%) — check quota before heavy delegation.")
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
		if not isinstance(lk, dict):
			return False
		owner = str(lk.get("session_id") or lk.get("thread_id") or "")
	except FileNotFoundError:
		return True
	except (OSError, ValueError):
		return False	# a damaged lock: nobody's inbox is shown
	return not owner or not session_id or owner == str(session_id)


def _lock_names(session_id):
	"""True when the master lock names SESSION_ID; unlike _is_master_session, False when unknown."""
	try:
		with open(os.path.join(STATE, "master.json"), encoding="utf-8") as f:
			lock = json.load(f)
		return str(lock.get("session_id") or lock.get("thread_id") or "") == str(session_id)
	except (OSError, ValueError, AttributeError):
		return False


def unread_inbox_notice(session_id=None):
	"""Surface unread master-inbox.jsonl posts (e.g. dashboard-submitted tasks) on the master's next turn; nothing for other sessions."""
	inbox_path = os.path.join(STATE, "master-inbox.jsonl")
	cursor_path = os.path.join(STATE, "master-inbox.cursor")
	if not (os.path.isfile(inbox_path) or os.path.isfile(cursor_path)) or not _is_master_session(session_id):
		return None
	try:
		sf = P.PC.state_files()
		with sf.locked(os.path.join(STATE, "master.json"), sf.HOOK_WAIT, suffix=".flock"):
			if not _is_master_session(session_id):	# a handoff may have come before the guard
				return None
			if os.path.exists(inbox_path + ".pending"):
				return "MASTER INBOX: run `master.py inbox` to finish archive recovery and check unread posts."
			posts = [p or {} for _, p, _ in sf.preview_inbox(inbox_path)]
			cur = sf.read_json(cursor_path, 0, int)
			offset = sf.read_json(inbox_path + ".offset", 0, int)
	except OSError:
		return None
	if cur > len(posts):	# A cut inbox that could not be healed. Match read_inbox's unread preview.
		cur, posts = 0, [{k: v for k, v in p.items() if k != "handled"} for p in posts]
	if len(posts) == cur:
		return None
	unread = [(i, p) for i, p in enumerate(posts[cur:], offset + cur + 1) if not p.get("handled")]
	unread = _wanted(unread)
	if not unread:
		return None
	first_id, last_id = unread[0][0], unread[-1][0]
	latest = unread[-1][1]
	sender = str(latest.get("from") or "unknown")
	snip = " ".join(str(latest.get("text") or "").split())[:100]
	ids = f"#{last_id}, " if len(unread) == 1 else f"#{first_id}..#{last_id}, latest "
	notice = _Notice(f'MASTER INBOX: {len(unread)} unread ({ids}{sender}: "{snip}"): `master.py inbox`, then `master.py ack {last_id}`.')
	try:	# from the same posts as the text: a later STOP is not marked as shown
		notice.key = _key(unread)
	except Exception:
		pass
	return notice


def _wanted(unread):
	"""UNREAD without the moot task-loop posts; unchanged when that cannot be told."""
	try:
		from smk.session import moot
		facts = moot.Facts()
		return [(i, p) for i, p in unread if not moot.moot(p, facts)]
	except Exception:
		return unread


class _Notice(str):
	"""The MASTER INBOX line with the key of the posts it was made from."""
	key = None


def _key(unread):
	"""Who waits in UNREAD [(id, post)], and the newest post that never waits."""
	from smk.session import batching
	urgent = max((i for i, p in unread if batching.urgent(p)), default=0)
	return "%s|%d" % (",".join(sorted({str(p.get("from")) for _i, p in unread})), urgent)


def inbox_key(text):
	"""What of the MASTER INBOX line matters for showing it again: who waits, and the newest post that never waits."""
	if getattr(text, "key", None) is not None:
		return text.key
	try:
		from smk.session import inbox
		posts, cur = inbox.read_inbox(wait=2)
		return _key(_wanted([(p["inbox_id"], p) for p in posts[cur:] if not p.get("handled")]))
	except Exception:
		return text


def shared_rag_notice():
	"""Remind master and sub-agents to query and update the shared SQLite RAG store when present."""
	rag_dir = folders.index_folder(PROJECT, STATE)
	projects = _REC.registry
	files = paths.indexes(PROJECT, _FULL_CFG, rag_dir, projects, projects.current() if projects else "home")
	dbs = [files[k] for k in ("doc", "code") if os.path.isfile(files[k])]
	if not dbs:
		return None
	return (
		f"SHARED SQLITE RAG ({', '.join(dbs)}): query `python3 -I session-master-kit/doc-search.py q|section` "
		f"and `code-search.py q|def|refs|outline|callers|tree` before reading large docs/code; after editing docs or source files, "
		f"re-index with `doc-search.py index` / `code-search.py index` so all agents share fresh references."
	)


PCT_LEFT = re.compile(r"\d+(?:\.\d+)?% (?:\w+ )?left")	# a quota percentage moving is no meaningful change
UPDATE_PART = 240	# characters per changed line in the PROVIDER UPDATE line


def _kind(line):
	"""Notice kind of a provider block line: its label before the first colon, without a list of files in brackets."""
	return line.split(":", 1)[0].split(" (", 1)[0][:60]


def _meaning(kind, text):
	"""TEXT of a provider block line as it is compared: without quota figures and the order of its parts; the search line matters
	only by being there, not by which project's index files it names."""
	if kind == "SHARED SQLITE RAG":
		return kind
	text = text.replace(kind + ":", " ")
	return " ".join(sorted(x for x in re.split(r"\s*[|,;]\s*", PCT_LEFT.sub("left", text).strip()) if x))


def provider_block(sid, text, group="provider"):
	"""TEXT (provider policy, routing, search index lines) in full once per session and after a compaction; afterwards one
	PROVIDER UPDATE line naming only the lines whose meaning changed (a provider usable, low, exhausted; a rule or tier). None
	when nothing changed."""
	lines = [l for l in (text or "").splitlines() if l.strip()]
	kinds = {}
	for line in lines:
		kinds.setdefault(_kind(line), []).append(line)
	fresh, changed = tier_notice.deliver(STATE, sid, group, {k: _meaning(k, "\n".join(v)) for k, v in kinds.items()})
	if fresh:
		return "\n".join(lines) or None
	parts = []
	for k in changed:
		part = " ".join(kinds[k]) if k in kinds else k + " cleared"
		parts.append(part if len(part) <= UPDATE_PART else part[:UPDATE_PART - 3] + "...")
	return "PROVIDER UPDATE: " + " | ".join(parts) if parts else None


def changed_only(sid, group, text, key=None):
	"""TEXT when it (or its KEY) differs from what this session was last shown for GROUP (or after a compaction), else None."""
	fresh, changed = tier_notice.deliver(STATE, sid, group, {"text": text if key is None or not text else key})
	return text if text and (fresh or changed) else None


def _first_hook(sid, kind):
	"""True unless prompt-hook already printed the line KIND for this prompt (tier_notice.first_hook); fails open."""
	try:
		return tier_notice.first_hook(STATE, sid, kind, "main-context-hook")
	except Exception:
		return True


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
	from smk.base import suspension
	if suspension.active():
		return 0
	if os.environ.get("MAIN_CONTEXT_OFF") == "1" or CFG.get("enabled") is False:
		return
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if proto == "copilot" and data.get("hook_event_name") != "SessionStart":
		return	# command prompt output can be discarded. Leave notices pending for agentStop.
	P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", notices(proto, data, raw))


def notices(proto, data, raw):
	"""Build context only for a hook whose output the host uses."""
	if os.environ.get("MAIN_CONTEXT_OFF") == "1" or CFG.get("enabled") is False:
		return None
	sid = str(data.get("session_id") or "default")
	tier_sid = audit_ids(data)[0]
	nudges = P.pop_nudges(proto, STATE, sid)	# [] unless the protocol has "queued_nudges"
	# some hosts fire the per-turn hook before every model call of a turn; evaluate the context size once per user turn
	if P.repeat_invocation(proto, raw):
		return "\n".join(nudges) if nudges else None
	rag_msg = shared_rag_notice()
	agent_id = data.get("agent_id") or P.hook_agent_id(data)	# inside a sub-agent
	if agent_id:
		rag_msg = provider_block("%s#%s" % (tier_sid or sid, agent_id), rag_msg, "search") if rag_msg else None
		sub_combined = "\n".join([x for x in ([rag_msg] + nudges) if x])
		return sub_combined or None
	tp = os.path.expanduser(data.get("transcript_path") or "")
	is_subagent = bool(tp and P.is_agent_transcript(tp))
	msg = None
	if tp and os.path.isfile(tp) and not is_subagent:
		retune_if_stale()	# recommended limits per role from the session statistics (cached; recomputed at most every max_age_hours)
		ctx = last_context(tp)
		state_msg = reinject_after_compaction(sid, ctx)
		if state_msg:
			tier_notice.reset(STATE, tier_sid)	# the compacted context gets every notice again
		hard = limits_for(tp)[0]
		own = self_compacts(sid, provider_for(tp))
		msg = message(ctx, path=tp, protocol=proto, own=own)	# computed first: the one hard-limit reminder
		guard_msg = guard_notice(data, hard)
		if guard_msg and _first_hook(tier_sid, "critical"):	# prompt-hook carries the same line
			msg = "\n".join(x for x in (msg, guard_msg) if x)
		hint = self_compaction_hint(tier_sid, ctx, hard) if own else None
		if hint:
			msg = "\n".join(x for x in (msg, hint) if x)
		if state_msg:
			msg = "\n".join(x for x in (state_msg, msg) if x)
		elif proto == "antigravity":
			snapshot_antigravity(data, ctx, hard)
	if is_subagent:
		inbox_msg = policy_msg = None
	else:
		# the inbox is the master's: not for the process of a started agent, unless the lock names this very session
		agent_process = os.environ.get("SMK_AGENT_JOB")
		if agent_process and data.get("session_id"):
			agent_process = not _lock_names(data["session_id"])
		inbox_msg = None if agent_process else unread_inbox_notice(data.get("session_id"))
		if not agent_process:
			inbox_msg = changed_only(tier_sid, "inbox", inbox_msg, inbox_key(inbox_msg) if inbox_msg else None)
		policy_msg = _time_boxed(provider_policy_notice, _policy_budget())
		if policy_msg is not None:	# None = no policy or over its time budget: the recorded block stays as it is
			lines = policy_msg.splitlines()
			tier = tier_notice.NOTICE in lines and changed_only(tier_sid, "tier", tier_notice.NOTICE)	# shared with the Agent hook
			policy_msg = provider_block(tier_sid, "\n".join(l for l in lines if l != tier_notice.NOTICE))
			policy_msg = "\n".join(x for x in (policy_msg, tier) if x) or None
	rag_msg = provider_block(tier_sid, rag_msg, "search") if rag_msg else None
	combined = "\n".join([x for x in ([msg, inbox_msg, policy_msg, rag_msg] + nudges) if x])
	return combined or None

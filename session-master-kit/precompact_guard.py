"""Pre-compaction guard: no compaction of the master session before the handover (and optionally the memory folder)
was rewritten.

Once the master's context reaches its hard limit, the moment of the first crossing is stored in `<STATE>/precompact-guard.json`.
The handover file (config `precompact_guard.handover`, default the kit's handover file) must then have an mtime newer than that
moment. Until it has, the guard
  - adds a `CRITICAL: write handover, reference docs, memory BEFORE compaction` line to every prompt (UserPromptSubmit),
  - blocks the end of a turn once (Stop hook; `stop_hook_active` ends the chain),
  - blocks the compaction itself (PreCompact hook, `{"decision": "block"}`; auto and manual).
With a ledger the handover must also name every running agent and every task in progress (smk/session/note_check.py); that check
blocks a few times per crossing and then only warns.
Config (session-master.json): "precompact_guard": {"enabled": true, "handover": "docs/handover.md", "memory_dir": null, "check_note": true}
The limit is the master's hard context limit (providers.role_limit); `memory_dir` (optional) must hold a file newer than the crossing too.
Env PRECOMPACT_GUARD_OFF=1 disables. Every error fails open (no block, no line).
"""
import json
import os
import sys
import time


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
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

STATE_FILE = "precompact-guard.json"
CRITICAL = "CRITICAL: write handover, reference docs, memory BEFORE compaction"


def config(cfg):
	"""The `precompact_guard` settings of CFG with defaults."""
	c = cfg.get("precompact_guard") if isinstance(cfg, dict) else None
	c = c if isinstance(c, dict) else {}
	return {"enabled": c.get("enabled", True) is not False and os.environ.get("PRECOMPACT_GUARD_OFF") != "1",
	        "handover": c.get("handover"), "memory_dir": c.get("memory_dir"), "check_note": c.get("check_note", True) is not False}


def _mtime(path):
	"""Newest mtime of PATH (a file, or the newest file below a folder), or None when it does not exist."""
	if os.path.isfile(path):
		return os.path.getmtime(path)
	best = None
	for root, _dirs, files in os.walk(path):
		for n in files:
			try:
				m = os.path.getmtime(os.path.join(root, n))
			except OSError:
				continue
			best = m if best is None or m > best else best
	return best


def _is_master(state, sid):
	"""False when the master lock names another session than SID; True when unknown."""
	try:
		with open(os.path.join(state, "master.json"), encoding="utf-8") as f:
			lk = json.load(f)
		owner = str(lk.get("session_id") or lk.get("thread_id") or "") if isinstance(lk, dict) else ""
	except (OSError, ValueError, AttributeError):
		return True
	return not owner or not sid or owner == str(sid)


def _crossing(state, sid, ctx, limit, now, write, since=None):
	"""Moment the hard limit was first passed by session SID (stored), None under LIMIT.

	The first call over LIMIT takes the time from SINCE() (the request that passed it, at most NOW), or NOW when that is unknown.
	"""
	path = os.path.join(state, STATE_FILE)
	try:
		with open(path, encoding="utf-8") as f:
			rec = json.load(f)
		rec = rec if isinstance(rec, dict) else {}
	except (OSError, ValueError):
		rec = {}
	same = rec.get("session_id") == sid and isinstance(rec.get("crossed_ts"), (int, float))
	if ctx < limit:
		if same and write:
			os.remove(path)
		return None
	if same:
		return float(rec["crossed_ts"])
	now = min(now, (since() if since else None) or now)
	if write:
		os.makedirs(state, exist_ok=True)
		tmp = "%s.tmp.%d" % (path, os.getpid())
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump({"session_id": sid, "crossed_ts": now, "context": ctx, "limit": limit}, f)
		PC.replace_atomic(tmp, path)
	return now


def stale_reasons(project, state, cfg, handover, data, limit, ctx_of, now=None, write=True, since_of=None, note_of=None):
	"""Reasons the handover/memory is not fresh yet (list of short phrases); [] = fine, compaction may go on.

	DATA is the hook payload (session_id, transcript_path); LIMIT the hard limit in tokens; CTX_OF(path) the context of a transcript;
	SINCE_OF(path, limit) the time of the request that passed LIMIT (None = unknown); NOTE_OF(note path, STATE) what the note leaves
	out, asked only when nothing else is stale.
	Fails open (returns []): disabled, sub-agent, other session is master, unreadable transcript, no handover file, any error.
	"""
	try:
		g = config(cfg)
		if not g["enabled"] or data.get("agent_id"):
			return []
		sid = str(data.get("session_id") or "")
		if not _is_master(state, sid):
			return []
		tp = os.path.expanduser(str(data.get("transcript_path") or ""))
		if not tp or not os.path.isfile(tp):
			return []
		ctx = ctx_of(tp) or 0
		now = time.time() if now is None else now
		crossed = _crossing(state, sid, ctx, limit, now, write, since=(lambda: since_of(tp, limit)) if since_of else None)
		if crossed is None:
			return []
		reasons = []
		path = os.path.join(project, g["handover"] or handover)
		m = _mtime(path) if os.path.exists(path) else None
		if m is None:
			return []	# nothing to check
		if m < crossed:
			reasons.append("handover %s not rewritten since the context passed %dk" % (g["handover"] or handover, limit // 1000))
		if g["memory_dir"]:
			mem = os.path.join(project, os.path.expanduser(str(g["memory_dir"])))
			mm = _mtime(mem) if os.path.isdir(mem) else None
			if mm is not None and mm < crossed:
				reasons.append("memory %s not updated since the context passed %dk" % (g["memory_dir"], limit // 1000))
		if not reasons and note_of and g["check_note"]:
			reasons = note_of(path, state)
		return reasons
	except Exception:
		return []


def critical_text(reasons, event="compaction"):
	"""The line shown to the session for REASONS (EVENT: prompt line, `stop`, or `compaction`)."""
	why = "; ".join(reasons)
	if reasons and all(type(r).__name__ == "Released" for r in reasons):
		return "WARNING: " + why
	if event == "stop":
		return "%s (%s). Write them now, then end the turn." % (CRITICAL, why)
	return "%s (%s). Rewrite the handover, update the docs HOW TOs and the memory index first; no compaction before that." % (CRITICAL, why)

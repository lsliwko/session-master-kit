"""Lifecycle events for plugins and compaction."""
import json
import os
import time

from smk.hooks import common
from smk.pluginhost import loader
from smk.providers.protocol import audit_ids
from smk.session import home
from smk.session import tier_notice
from smk.session.home import P
from smk.base.flat import submod as _submod


def _compaction_event(name, proto, data):
	"""PreCompact / PreCompress / PostCompact of the main session: snapshot + summary instructions, or record the finished compaction.

	PreCompact writes the snapshot only for the master session and prints the summary instructions (Claude Code uses a
	PreCompact hook's stdout as instructions for the summary; Codex ignores plain stdout; Gemini CLI's PreCompress is advisory).
	"""
	T = _submod("context_tuning")
	sid = str(data.get("session_id") or "")
	if name in ("PreCompact", "PreCompress"):
		is_master, snap = common.compaction_snapshot(data)
		T.log_compaction(home.STATE, {"event": "pre", "session_id": sid, "trigger": snap["trigger"], "context": snap["context"],
		                         "master": is_master})
		if is_master:
			T.write_snapshot(home.STATE, snap, P.write_atomic)
			if name == "PreCompact" and P.protocol_has(proto, "precompact"):
				print(T.summary_instructions(snap))
		return
	T.log_compaction(home.STATE, {"event": "post", "session_id": sid, "trigger": data.get("trigger") or ""})
	tier_notice.reset(home.STATE, audit_ids(data)[0])
	snap = T.read_snapshot(home.STATE)
	if snap.get("pending") and str(snap.get("session_id") or "") == sid:
		snap["post_ts"] = time.time()
		P.write_atomic(os.path.join(home.STATE, T.SNAPSHOT_FILE), json.dumps(snap, indent=1))


def event_hook():
	"""Observe lifecycle events in HOOK_EVENT_NAMES.

	PreCompact / PreCompress / PostCompact of the main session (no agent_id) also run the compaction safety (_compaction_event).
	SubagentStop records a possible end, since another hook may keep the native agent running.
	"""
	raw = common._read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	name = str(data.get("hook_event_name", ""))
	audit = {"PermissionRequest": "prompt", "PermissionDenied": "denied", "PostToolUseFailure": "finish"}.get(name)
	if audit:
		common.audit_command(data, audit)
	ev = loader.HOOK_EVENT_NAMES.get(name)
	if ev:
		loader.plugin_hook_event(ev, data)
	if name == "SubagentStop":
		try:
			common._record_native_stop(data)
		except Exception:
			pass
	if name == "PreCompact" and P.protocol_has(proto, "precompact") and not data.get("agent_id"):
		reasons = common.guard_reasons(data)	# 10.10.0: no compaction before the handover is rewritten
		if reasons:
			print(json.dumps({"decision": "block", "reason": _submod("precompact_guard").critical_text(reasons)}))
			return 0
	if name in ("PreCompact", "PreCompress", "PostCompact") and not data.get("agent_id"):
		try:
			_compaction_event(name, proto, data)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)
	return 0

"""Lifecycle events for plugins and compaction."""
import json
import re

from smk.base.binding import for_master
from smk.hooks import common
from smk.pluginhost import loader
from smk.providers.protocol import audit_ids
from smk.session import home
from smk.session import tier_notice
from smk.session.home import P
from smk.base.flat import submod as _submod


def _compaction_event(name, proto, data):
	"""PreCompact / PostCompact of the main session: snapshot + summary instructions, or record the finished compaction.

	PreCompact writes the snapshot only for the master session and prints the summary instructions (Claude Code uses a
	PreCompact hook's stdout as instructions for the summary; Codex ignores plain stdout).
	"""
	from smk.usage import context_tuning
	T = for_master(context_tuning, _submod)
	sid = str(data.get("session_id") or "")
	if name == "PreCompact":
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
	T.mark_post(home.STATE, sid, P.write_atomic)


def event_hook():
	"""Observe lifecycle events in HOOK_EVENT_NAMES.

	PreCompact / PostCompact of the main session (no agent_id) also run the compaction safety (_compaction_event).
	SubagentStop records a possible end, since another hook may keep the native agent running.
	"""
	raw = common._read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	name = str(data.get("hook_event_name", ""))
	ev = loader.HOOK_EVENT_NAMES.get(name)
	if ev:
		loader.plugin_hook_event(ev, data)
	if proto == "copilot" and name == "SubagentStart":
		agent = data.get("agent_id")
		if isinstance(agent, str) and re.fullmatch(r"[\w.-]{1,128}", agent):
			return P.emit_context_injection(proto, name,
			       f"Before editing a shared file, claim it with `master.py lock-files {agent} PATH...`.")
	if name == "SubagentStop":
		try:
			if proto == "copilot" and data.get("agent_id") and data.get("session_id"):
				from smk.session import file_locks, processes
				pid = processes.session_pid()
				if pid:
					file_locks.unlock_agent_files(data["agent_id"], data["session_id"], pid)
			else:
				common._record_native_stop(data)
		except Exception:
			pass
	if name == "PreCompact" and not P.hook_agent_id(data):
		from smk.upkeep import handover_render
		for_master(handover_render, _submod).auto_refresh(data)
	if name == "PreCompact" and P.protocol_has(proto, "precompact") and not data.get("agent_id"):
		reasons = common.guard_reasons(data, blocking=True)	# 10.10.0: no compaction before the handover is rewritten
		if reasons:
			from smk.hooks import precompact_guard
			print(json.dumps({"decision": "block", "reason": for_master(precompact_guard, _submod).critical_text(reasons)}))
			return 0
	if name in ("PreCompact", "PostCompact") and not data.get("agent_id"):
		try:
			_compaction_event(name, proto, data)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)
	return 0

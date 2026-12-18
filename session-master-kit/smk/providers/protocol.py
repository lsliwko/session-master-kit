"""Hook protocol: payload detection and normalisation, the answers a hook gives, nudges, and the tool-name aliases."""
import json

from smk.providers.registry import DEFAULT_PROVIDER, _COMMAND_TOOLS, _FILE_TOOLS, _TOOL_ALIASES, provider, providers


# ---- Hook wire-protocol adapter: each provider recognises, normalizes and answers its own hook payloads ----

def protocol_owner(protocol):
	"""Return the provider object that owns the hook wire format PROTOCOL, or None."""
	for prov in providers():
		if protocol in prov.PROTOCOLS:
			return prov
	return None


def _default_hook_provider():
	"""Return the provider of the default hook wire format (the one a payload without a recognised shape uses)."""
	return provider(DEFAULT_PROVIDER)


def default_protocol():
	"""Return the default hook wire format: the first protocol of DEFAULT_PROVIDER (its id when it has none or is not loaded)."""
	dprov = _default_hook_provider()
	return dprov.PROTOCOLS[0] if dprov is not None and dprov.PROTOCOLS else DEFAULT_PROVIDER


def protocol_has(protocol, feature):
	"""True when the hook wire format PROTOCOL has FEATURE ("agent_model_hints", "precompact", "queued_nudges"; Provider.PROTOCOL_FEATURES)."""
	owner = protocol_owner(protocol)
	return bool(owner) and feature in owner.PROTOCOL_FEATURES.get(protocol, ())


def repeat_invocation(protocol, data):
	"""True when the hook payload DATA of PROTOCOL is a repeat of a per-turn event within the same turn (Provider.repeat_invocation)."""
	owner = protocol_owner(protocol)
	return bool(owner and owner.repeat_invocation(protocol, data))


def shell_default(protocol, data, config):
	"""Return the configured default decision for a shell call in the normalized payload DATA of PROTOCOL, or None (Provider.shell_default)."""
	owner = protocol_owner(protocol)
	return owner.shell_default(protocol, data, config) if owner else None


def detect_hook_protocol(data):
	"""Detect the caller's hook wire format from its JSON payload: the protocol name of the first provider that recognises it
	(providers are asked in HOOK_DETECT_PRIORITY order), else the default format (the first protocol of DEFAULT_PROVIDER)."""
	default = default_protocol()
	if not isinstance(data, dict):
		return default
	for prov in sorted(providers(), key=lambda p: p.HOOK_DETECT_PRIORITY):
		proto = prov.detect_protocol(data)
		if proto:
			return proto
	return default


def canonical_tool_name(name):
	"""Map a provider-specific tool name to the Claude-style canonical name (`run_command` -> `Bash`); unknown names pass through."""
	if not name:
		return ""
	return _TOOL_ALIASES.get(name, name)


def normalize_hook_payload(data):
	"""Return (protocol, normalized_dict) with Claude-compatible keys (including session_id) and original provider fields;
	a `tool_input` that is not a JSON object (null, string, list) becomes {} so every hook can call .get() on it."""
	proto, norm = _normalize_hook_payload(data)
	if "tool_input" in norm and not isinstance(norm["tool_input"], dict):
		norm["tool_input"] = {}
	return proto, norm


def _hook_session_id(data):
	"""Return the canonical session id or the first populated provider alias."""
	return (data.get("session_id") or data.get("codex_session_id") or data.get("sessionId")
	        or data.get("conversationId") or data.get("conversation_id") or data.get("trajectory_id"))


def audit_ids(data):
	"""Return session, agent and call identifiers without adding fields to the hook or plugin payload."""
	session = _hook_session_id(data)
	call = (data.get("tool_use_id") or data.get("toolUseId") or data.get("tool_call_id")
	        or data.get("toolCallId") or data.get("call_id"))
	if not call and isinstance(data.get("toolCall"), dict):
		call = data["toolCall"].get("id")
	return session, data.get("agent_id") or data.get("agentId") or "", call


def permission_reason(data):
	"""Return the reason or reason type supplied with a permission event for local classification."""
	reason = (data.get("permission_decision_reason") or data.get("permissionDecisionReason")
	          or data.get("decision_reason") or data.get("reason"))
	return reason.get("type") if isinstance(reason, dict) else reason


def tool_failed(data):
	"""Recognize explicit failure events and structured failure indicators."""
	result = data.get("tool_response") or data.get("toolResult") or data.get("toolResponse") or data.get("tool_result")
	if not isinstance(result, dict):
		result = {}
	code = result.get("exit_code", result.get("exitCode", data.get("exit_code")))
	return (data.get("hook_event_name") == "PostToolUseFailure" or result.get("is_error") is True
	        or result.get("isError") is True or result.get("resultType") == "failure"
	        or result.get("success") is False or (type(code) is int and code != 0))


def _normalize_hook_payload(data):
	"""Return (protocol, normalized_dict) with Claude-compatible keys plus original fields preserved."""
	if not isinstance(data, dict):
		return _default_hook_provider().PROTOCOLS[0], {}
	proto = detect_hook_protocol(data)
	norm = dict(data)
	session = _hook_session_id(data)
	if session:
		norm["session_id"] = session
	norm["_protocol"] = proto
	owner = protocol_owner(proto)
	if owner is not None:
		done = owner.normalize(proto, data, norm)	# a provider with its own payload shape fills the Claude-style keys; None = use the shared shape
		if done is not None:
			return proto, done
	if owner is not None and proto != _default_hook_provider().PROTOCOLS[0]:
		raw_tool = data.get("tool_name") or data.get("toolName") or ""
		raw_inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
		if not raw_inp and isinstance(data.get("toolArgs"), str):
			try:
				raw_inp = json.loads(data["toolArgs"])
			except Exception:
				raw_inp = {}
		elif not raw_inp and isinstance(data.get("toolArgs"), dict):
			raw_inp = data["toolArgs"]
		canon = canonical_tool_name(raw_tool)
		inp = dict(raw_inp)
		if not owner.normalize_tool(raw_tool, inp, raw_inp):
			if raw_tool in _COMMAND_TOOLS:
				inp.setdefault("command", raw_inp.get("command") or raw_inp.get("cmd") or "")
			elif raw_tool in _FILE_TOOLS:
				inp.setdefault("file_path", raw_inp.get("file_path") or raw_inp.get("path") or raw_inp.get("file") or "")
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		owner.normalize_extra(data, norm)
	return proto, norm


def _emitter(protocol):
	"""Return the provider that answers hooks of PROTOCOL: its owner, else the default-format provider (Provider.emit_* defaults)."""
	return protocol_owner(protocol) or _default_hook_provider()


def emit_pre_tool_result(protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
	"""Write PreToolUse response in PROTOCOL's native format and return process exit code."""
	return _emitter(protocol).emit_pre_tool(protocol, denied_reason, allow_reason, default_decision)


def emit_pre_tool_context(protocol, text):
	"""Answer a PreToolUse hook in PROTOCOL's format: allow the call and add TEXT to the context. Returns the exit code 0."""
	return _emitter(protocol).emit_pre_tool_context(protocol, text)


def emit_post_tool_noop(protocol):
	"""Answer a PostToolUse hook that has nothing to say in PROTOCOL's format (`{}` for some, no output elsewhere). Returns the exit code 0."""
	return _emitter(protocol).emit_post_tool_noop(protocol)


def emit_context_injection(protocol, event_name, text):
	"""Emit injected context for SessionStart / UserPromptSubmit / PreInvocation / PostToolUse."""
	return _emitter(protocol).emit_context(protocol, event_name, text)


NUDGE_TTL_SECONDS = 2 * 3600	# T80: a queued nudge older than this is dropped (a stale command must not fire in a later, unrelated session)


def queue_nudge(protocol, state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
	"""Queue a short PostToolUse nudge to inject on the next turn of a PROTOCOL with the "queued_nudges" feature (else nothing happens);
	entries expire after TTL seconds (default NUDGE_TTL_SECONDS)."""
	if protocol_has(protocol, "queued_nudges"):
		protocol_owner(protocol).queue_nudge(state_dir, session_id, msg, max_per_session, ttl, now)


def pop_nudges(protocol, state_dir, session_id, ttl=None, now=None):
	"""Pop and return the queued nudges of SESSION_ID (list of strings) for a PROTOCOL with the "queued_nudges" feature, else []."""
	if not protocol_has(protocol, "queued_nudges"):
		return []
	return protocol_owner(protocol).pop_nudges(state_dir, session_id, ttl, now)


def queue_antigravity_nudge(state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
	"""Queue a short PostToolUse nudge for Antigravity to inject on the next PreInvocation (entries expire after TTL seconds, default 2 h)."""
	return queue_nudge("antigravity", state_dir, session_id, msg, max_per_session, ttl, now)


def pop_antigravity_nudges(state_dir, session_id, ttl=None, now=None):
	"""Pop and return any queued PostToolUse nudges for SESSION_ID (list of strings); nudges older than TTL (default 2 h) are dropped."""
	return pop_nudges("antigravity", state_dir, session_id, ttl, now)


def emit_stop_reminder(protocol, text, block=False):
	"""Emit a Stop-hook reminder TEXT in the protocol's native format (a blocking reply when BLOCK). Returns the exit code 0."""
	return _emitter(protocol).emit_stop(protocol, text, block)

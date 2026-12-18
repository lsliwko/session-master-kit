"""The UserPromptSubmit hook."""

from smk.hooks import common
from smk.hooks import session_start
from smk.session.home import P
from smk.base.flat import submod as _submod


def prompt_hook():
	"""10.1.0 / 10.4.0: UserPromptSubmit / PreInvocation hook. Runs plugin on_prompt callbacks and emits native context."""
	raw = common._read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	common._hook_beat(data.get("session_id"))
	if P.repeat_invocation(proto, raw):	# a repeated per-turn call within one turn
		P.emit_context_injection(proto, data.get("hook_event_name") or "UserPromptSubmit", None)
		return 0
	extra = [session_start.resume_master(data)]	# before anything that elects a new master
	reasons = common.guard_reasons(data)
	if reasons:
		extra.append(_submod("precompact_guard").critical_text(reasons, "prompt"))
	common._context_hook("prompt", data.get("hook_event_name") or "UserPromptSubmit", data.get("prompt") if isinstance(data.get("prompt"), str) else "", data, protocol=proto, extra=extra)
	return 0

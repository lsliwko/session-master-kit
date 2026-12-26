"""The UserPromptSubmit hook."""

from smk.hooks import common
from smk.hooks import session_start
from smk.session import home, master_lock, processes
from smk.session.home import P
from smk.base.flat import submod as _submod


def _live_master(data):
	"""The lock when this prompt is one of the live master session itself (not of a sub-agent), else None."""
	if data.get("agent_id") or P.hook_agent_id(data) or P.transcript_agent_id(str(data.get("transcript_path") or "")):
		return None
	lock = master_lock.read_lock()
	sid = data.get("session_id") or data.get("codex_session_id")
	if processes.owner_state(lock) != "alive" or master_lock.owner_mismatch(lock, processes.session_pid(), sid):
		return None
	if lock.get("thread_id") and data.get("thread_id") and lock["thread_id"] != data["thread_id"]:
		return None
	return lock


def _hold_agents(data):
	"""The word stop in a message of the user to the master holds the agent jobs that wait in the queue."""
	try:
		text = data.get("prompt")
		if not isinstance(text, str) or "stop" not in text.lower() or text.lstrip().startswith("<task-notification") or not _live_master(data):
			return None
		from smk.jobqueue import starts, store
		cfg = store.agent_settings()
		if cfg["enabled"] and cfg["hold_on_stop"] and starts.STOP.search(text) and starts.hold_all("the word stop in the chat", only_waiting=True):
			return "queue held: `queue release all`"
	except Exception:
		pass
	return None


def _master_model_warning(data):
	"""Return the current model warning only to the live master issuing this prompt."""
	try:
		lock = _live_master(data)
		if not lock:
			return None
		warning = _submod("maintenance").current_master_model_warning(lock, home.CONFIG)
		return "WARNING: " + warning if warning else None
	except Exception:
		return None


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
	extra.append(_master_model_warning(data))
	extra.append(_hold_agents(data))
	reasons = common.guard_reasons(data)
	if reasons and common.first_hook(data, "critical", "prompt-hook"):	# main-context-hook.py carries the same line
		extra.append(_submod("precompact_guard").critical_text(reasons, "prompt"))
	common._context_hook("prompt", data.get("hook_event_name") or "UserPromptSubmit", data.get("prompt") if isinstance(data.get("prompt"), str) else "", data, protocol=proto, extra=extra)
	return 0

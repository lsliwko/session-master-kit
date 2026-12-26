"""Code of context-cap-hook.py: the script is a thin entry point that loads this module."""
import json, os, sys


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
from smk import project as _project  # noqa: E402
_REC = _project.build(KIT_DIR)
PROJECT, _cfg, STATE = _REC.path, _REC.config, _REC.state
try:
	CFG = _cfg.get("context_cap", {})
	if str(_cfg.get("context_cap_hook", "")).strip().lower() in ("off", "false", "no", "disabled"):	# 9.9.0
		CFG = False
except Exception:
	CFG = {}
if CFG is False:	# "context_cap": false = cap switched off on purpose
	CFG = {"enabled": False}
elif not isinstance(CFG, dict):
	CFG = {}
HANDOFF_TEXT = ("To hand over, write these points to your status file: Done (finished steps and their checks); Changed files (full paths); "
                "Open steps (in order, with the next command); Running processes (pid and command, or none); and as the last line exactly "
                "`STATUS: HANDOFF`. Then give a short report and stop. A fresh agent continues from the status file and does not redo the "
                "finished steps. Without a status file in your brief, put the same points into your final report.")


def is_agent_transcript(data):
	"""Return the transcript and warning key of a native sub-agent or an agent-run process."""
	tp = os.path.expanduser(data.get("transcript_path") or "")
	if not tp or not os.path.exists(tp):
		return None, None
	if P.is_agent_transcript(tp):
		return tp, os.path.basename(tp)
	aid = data.get("agent_id")
	if aid:
		cand = P.agent_transcript_path(tp, data.get("session_id"), str(aid))
		return (cand, os.path.basename(cand)) if cand else (None, None)
	if os.environ.get("SMK_AGENT_JOB"):
		lock = P.PC.state_files().read_json(os.path.join(STATE, "master.json"), default={}, kind=dict)
		owner = lock.get("session_id") or lock.get("thread_id")
		if owner and owner == data.get("session_id"):
			return None, None
		return tp, os.path.basename(tp)
	try:
		with open(tp, encoding="utf-8", errors="replace") as f:
			first = json.loads(f.readline())
		if P.is_agent_transcript(tp, first):
			return tp, os.path.basename(tp)
	except Exception:
		pass
	return None, None


def last_context(path, nbytes=262144):
	"""Return the total context tokens of the last request in the transcript PATH (any provider)."""
	return P.last_context_tokens(path, main_only=False, nbytes=nbytes)


def _assigned_cap(path, agent_id):
	"""Read the registered cap, or the initial brief before a native Agent call has returned its ID."""
	ids = {str(a) for a in (agent_id, P.transcript_agent_id(path)) if a}
	ids |= {P.transcript_agent_id(a + ".jsonl") for a in ids} - {""}
	for row in reversed(P.agent_context_rows(STATE)):
		name = str(row.get("agent_id") or "")
		if name in ids or P.transcript_agent_id(name + ".jsonl") in ids:
			return row["context_limit"].get("tokens")
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			remaining = 1024 * 1024
			while remaining:
				line = f.readline(remaining)
				if not line:
					break
				remaining -= len(line)
				try:
					record = json.loads(line)
				except ValueError:
					continue
				if isinstance(record, dict):
					items = P.record_items(record) or ()
					text = "\n".join(value for kind, role, value in items if kind == "text" and role == "user" and isinstance(value, str))
					if text:
						return P.brief_context_limit(text).get("tokens")
	except OSError:
		pass
	return None


def cap_for(path=None, agent_id=None):
	"""Return the effective cap and strong factor shared with the brief and dashboard."""
	prov = P.provider_of_transcript(path) if path else (P.env_provider_hint() or P.DEFAULT_PROVIDER)
	model = P.last_model(path, main_only=False) if path else ""
	assigned = _assigned_cap(path, agent_id) if path else None
	return P.agent_limits(_cfg, prov, model, P.saved_settings(STATE, _cfg), assigned)


def _cap_text(cap):
	"""Show exact cap tokens while preserving the compact label for whole thousands."""
	return f"{cap // 1000}k" if cap % 1000 == 0 else f"{cap:,} tokens"


def check(path):
	"""9.6.0 dry run (no state written): --check TRANSCRIPT prints its last context and whether the hook would fire for it.
	Exit 0 = would fire, 1 = would not (main-session transcript or under the cap), 2 = unreadable."""
	try:
		ctx = last_context(path)
		with open(path, encoding="utf-8", errors="replace") as f:
			first = json.loads(f.readline() or "{}")
	except Exception as ex:
		print("cannot read %s: %s" % (path, ex))
		return 2
	if not ctx:
		print("%s: context not available (no request with token counts in the transcript) -> would not fire" % os.path.basename(path))
		return 1
	cap, factor = cap_for(path)
	agent = P.is_agent_transcript(os.path.abspath(path), first)
	level = 0 if ctx < cap else (2 if ctx >= cap * factor else 1)
	fire = agent and level > 0
	print("%s: %s transcript, last context %dk tokens, cap %s -> %s" % (os.path.basename(path), "sub-agent" if agent else "main-session",
	      ctx // 1000, _cap_text(cap), ("WOULD FIRE level %d (%s)" % (level, "finish now" if level == 1 else "STOP NOW")) if fire else "would not fire"))
	return 0 if fire else 1


def main():
	"""Hook entry point: when a sub-agent transcript exceeds its context cap, inject a finish-now (or stop-now) message once per level.

	`--check TRANSCRIPT` runs the dry run instead. The level reached per session is stored in context-cap.json so each
	message is sent once. Disabled by CONTEXT_CAP_OFF=1 or the `enabled` setting. Other transcripts get a no-op reply.
	"""
	if len(sys.argv) == 3 and sys.argv[1] == "--check":
		return check(sys.argv[2])
	if os.environ.get("CONTEXT_CAP_OFF") == "1" or CFG.get("enabled") is False:
		return
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	note = None
	if data.get("tool_name") in ("Edit", "Write", "MultiEdit", "apply_patch"):	# imported for edits only: this hook runs after every tool
		try:
			from smk.hooks import syntax_check
			note = syntax_check.nudge(data, _REC)
		except Exception:	# a failed syntax check must not stop the cap
			pass
		try:
			from smk.hooks import edit_paths
			from smk.search import doc_keywords
			from smk.session import tier_notice
			sid = str(data.get("session_id") or "default") + (":" + str(data["agent_id"]) if data.get("agent_id") else "")
			note = "\n".join(filter(None, (note, doc_keywords.after_edit(data, [p for p, gone in edit_paths.targets(data, PROJECT) if not gone],
			                                                             _REC, STATE, lambda kind: tier_notice.once(STATE, sid, kind))))) or None
		except Exception:	# nor a failed reminder
			pass
		if note and P.protocol_has(proto, "queued_nudges"):
			P.queue_nudge(proto, STATE, data.get("session_id") or "default", note)
			note = None

	def reply():
		"""Answer with the syntax note alone, or with nothing."""
		if note:
			P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", note)
		else:
			P.emit_post_tool_noop(proto)
	path, key = is_agent_transcript(data)
	if not path:
		reply()
		return
	ctx = last_context(path)
	aid = data.get("agent_id")
	if not aid and os.environ.get("SMK_AGENT_JOB") and not P.is_agent_transcript(path):
		aid = data.get("session_id")
	cap, factor = cap_for(path, aid)
	if ctx < cap:
		reply()
		return
	level = 2 if ctx >= cap * factor else 1
	sf = os.path.join(STATE, "context-cap.json")
	key = (data.get("session_id") or "") + "/" + key
	fresh = []

	def mark(st):
		"""Record LEVEL for this agent unless an equal or higher level was already recorded (parallel agents share the file)."""
		if not isinstance(st, dict):
			st = {}
		if st.get(key, 0) < level:
			st[key] = level
			fresh.append(True)
		return st
	P.locked_json_update(sf, mark)	# read-modify-write under a file lock: parallel agents neither repeat a message nor lose each other's levels
	if not fresh:
		reply()
		return
	k = int(round(ctx / 1000.0))
	if level == 1:
		msg = ("CONTEXT CAP: your context is %dk tokens (cap %s). Every further request re-reads all of it. If only a few more steps are left, "
		       "finish them and end your status file with `STATUS: DONE`. Otherwise finish the step you are in and hand over. " % (k, _cap_text(cap)))
	else:
		msg = ("CONTEXT CAP EXCEEDED (%dk tokens, %.1fx the cap of %s): STOP NOW. Do not start another step. Hand over "
		       "(a finished job: `STATUS: DONE` as the last line). " % (k, ctx / cap, _cap_text(cap)))
	msg += HANDOFF_TEXT
	if P.protocol_has(proto, "queued_nudges"):	# a host that cannot inject text after a tool call: a no-op reply
		P.emit_post_tool_noop(proto)
	else:
		P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", "\n".join(filter(None, (note, msg))))
		P.record_guard_event(STATE, "context", data, over_cap=ctx - cap)

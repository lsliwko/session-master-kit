"""Shared parts of the hooks: payload, beat, edit paths, file-write record, reminders, compaction facts and fail-open."""
import json
import os
import re
import sys
import time

from smk.base.binding import for_master
from smk.ledger import access
from smk.hooks import edit_paths
from smk.hooks.entry import run as fail_open
from smk.agents import overview
from smk.agents import registry
from smk.pluginhost import loader
from smk.project.registry import real
from smk.session import handover
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def _record_refusal(data, gate):
	"""Keep the original deny response even if the history module cannot load."""
	try:
		from smk.usage import run_history
		for_master(run_history, _submod).record_refusal(P, home.STATE, data, gate)
	except Exception:
		pass


WRITE_LOG_MAX_BYTES = 1000000	# write-log.jsonl is cut to its newest half past this size


def _text_lines(text):
	"""Number of lines in TEXT (0 for anything that is not a non-empty string)."""
	return len(text.splitlines()) if isinstance(text, str) and text else 0


def _patch_counts(patch, path):
	"""(plus, minus) of the apply_patch section for PATH, else of the whole PATCH when no section matches."""
	sections, cur = {}, None
	for line in patch.replace("\r\n", "\n").split("\n"):
		m = re.match(r"\*\*\* (?:Add|Update|Delete) File: (.+)$", line)
		if m:
			cur = sections.setdefault(m.group(1).strip(), [0, 0])
		elif cur is not None and line[:1] in ("+", "-") and not line.startswith(("+++", "---")):
			cur[0 if line[0] == "+" else 1] += 1
	norm = "/" + PC.posix_path(path)
	names = [name for name in sections if norm.endswith("/" + PC.posix_path(name).lstrip("/"))]	# whole names only
	if names:
		return tuple(sections[max(names, key=len)])	# x.py and sub/x.py: the longer one is the file
	return (sum(v[0] for v in sections.values()), sum(v[1] for v in sections.values()))


def record_file_write(data):
	"""11.0.0: append {ts, file, plus, minus} to STATE/write-log.jsonl for an Edit/Write/MultiEdit/apply_patch call (line counts from
	the tool input); `t-done --auto-size` sums these records. The file is cut to its newest half past WRITE_LOG_MAX_BYTES."""
	if data.get("tool_name") not in ("Edit", "Write", "MultiEdit", "apply_patch"):
		return
	inp = data.get("tool_input") or {}
	path = inp.get("file_path") or inp.get("path") or ""
	if not isinstance(path, str) or not path:	# patch only (codex payloads normalize to Edit with an empty path): the first file header names the path
		patch = inp.get("command") or inp.get("input") or inp.get("patch")
		m = re.search(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch if isinstance(patch, str) else "", re.M)
		path = m.group(1).strip() if m else ""
	if not isinstance(path, str) or not path:
		return
	if isinstance(inp.get("edits"), list):	# MultiEdit
		plus = sum(_text_lines(e.get("new_string")) for e in inp["edits"] if isinstance(e, dict))
		minus = sum(_text_lines(e.get("old_string")) for e in inp["edits"] if isinstance(e, dict))
	elif isinstance(inp.get("content"), str):	# Write: the old file length is the removed side when known
		plus, minus = _text_lines(inp["content"]), 0
		try:
			with open(path, encoding="utf-8", errors="replace") as f:
				minus = _text_lines(f.read())
		except OSError:
			pass
	elif "new_string" in inp or "old_string" in inp:
		plus, minus = _text_lines(inp.get("new_string")), _text_lines(inp.get("old_string"))
	else:	# apply_patch: the patch text
		patch = inp.get("command") or inp.get("input") or inp.get("patch")
		plus, minus = _patch_counts(patch, path) if isinstance(patch, str) else (0, 0)
	log = os.path.join(home.STATE, "write-log.jsonl")
	os.makedirs(home.STATE, exist_ok=True)
	sf = PC.state_files()
	try:
		with sf.locked(log, sf.HOOK_WAIT):	# append and cut under one lock: parallel writers lose no line
			with open(log, "a", encoding="utf-8") as f:
				f.write(json.dumps({"ts": round(time.time(), 1), "project_id": data.get("project_id", "home"), "file": path, "plus": plus, "minus": minus}) + "\n")
			if os.path.getsize(log) > WRITE_LOG_MAX_BYTES:
				with open(log, encoding="utf-8", errors="replace") as f:
					lines = f.readlines()
				tmp = log + ".tmp%d" % os.getpid()
				with open(tmp, "w", encoding="utf-8") as f:
					f.writelines(lines[len(lines) // 2:])
				PC.replace_atomic(tmp, log)
	except sf.LockTimeout:	# a hook goes on without its record
		pass


def _hook_agent_owns(data, fl):
	"""False when the hook input names a sub-agent (P.hook_agent_id) that is not the owner of the file claim FL (its id, or the registered
	agent name of that id); True for the session itself (no agent id), so only the owner passes a claim of an agent."""
	aid = P.hook_agent_id(data) or P.transcript_agent_id(str(data.get("transcript_path") or ""))
	if not aid:
		return True
	names = {aid}
	try:
		names.update(e.get("agent") for e in running.read_procs() if e.get("kind") == "agent" and e.get("agent_id") == aid)
	except Exception:
		pass
	return fl.get("owner") in names


def _hook_cwd(data):
	"""Resolve relative tool paths against the host's real working directory."""
	return edit_paths.cwd(data, home.REPO)


def _edit_paths(data):
	"""Include every patch target and rename destination, even for a pathless tool call."""
	if data.get("tool_name") not in ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"):
		return []
	return [real(path) for path, _ in edit_paths.targets(data, home.REPO)]



def _read_hook_json():
	"""The hook's JSON object from stdin, or None (bad JSON, not an object)."""
	try:
		data = json.load(sys.stdin)
	except Exception:
		return None
	return data if isinstance(data, dict) else None


def question_reminders(data):
	"""Return pending reply commands only to a verified master, never to a sub-agent."""
	try:
		if not (data.get("agent_id") or P.hook_agent_id(data)) and (master_lock.read_lock() or {}).get("name") and not master_lock.master_blocks(processes.session_pid()):
			return access.current(_submod).pending_questions()
	except Exception:
		pass
	return []


def _context_hook(kind, hook_event, first_arg, data, protocol=None, extra=None):
	"""Run every loaded plugin's KIND callbacks (func(FIRST_ARG, data)); emit EXTRA texts plus the joined plugin texts in PROTOCOL's
	native format (default: providers.default_protocol())."""
	import types
	protocol = protocol or P.default_protocol()
	recs = [r for r in loader.loaded_plugins() if r[kind]]
	texts = [t for t in (extra or []) if t]	# EXTRA (master lock, model and compaction warnings) shows on every prompt
	lines = []
	if kind in ("prompt", "session"):
		lines.extend(question_reminders(data))
	if kind == "prompt" and not P.hook_agent_id(data):	# T80: stalled-agent watchdog, only for the verified master session
		try:
			if not master_lock.master_blocks(processes.session_pid()):
				lines.extend(overview.watchdog_lines())
		except Exception:
			pass
	ro = types.MappingProxyType(dict(data))
	for rec in recs:
		for f in rec[kind]:
			t = loader.prompt_text(loader.plugin_call(rec, "on_" + {"prompt": "prompt", "session": "session_start"}[kind], f, first_arg, ro))
			if t:
				lines.append(t)
	texts.extend(changed_lines(data, lines) if kind == "prompt" else lines)
	if texts and not data.get("agent_id"):
		try:
			access.current(_submod).note_printed("\n".join(texts))	# the reminder line holds the author's message
		except Exception:
			pass
	P.emit_context_injection(protocol, hook_event, "\n".join(texts) if texts else None)


PERCENT = re.compile(r"\d+(?:\.\d+)?%")
LOAD = re.compile(r"\bload \d+(?:\.\d+)?")


def changed_lines(data, texts):
	"""The lines of TEXTS this session was not shown on its previous prompt (a moving percentage or load figure is no change): reminders, task
	loop and plugin lines repeat only when their content changes, and in full again after a compaction. Fails open."""
	from smk.providers.protocol import audit_ids
	from smk.session import tier_notice
	import hashlib
	lines = [l for t in texts for l in str(t).splitlines() if l.strip()]
	keys = [hashlib.sha1(LOAD.sub("load", PERCENT.sub("%", l)).encode("utf-8", "replace")).hexdigest()[:16] for l in lines]
	sid, agent = audit_ids(data)[:2]
	try:
		fresh, changed = tier_notice.deliver(home.STATE, sid and (sid + ("#" + agent if agent else "")), "prompt", dict.fromkeys(keys, "1"))
	except Exception:
		return lines
	return lines if fresh else [l for l, k in zip(lines, keys) if k in changed]


def first_hook(data, kind, hook):
	"""True unless another prompt hook already printed the line KIND for this prompt (tier_notice.first_hook); fails open."""
	try:
		from smk.providers.protocol import audit_ids
		from smk.session import tier_notice
		return tier_notice.first_hook(home.STATE, audit_ids(data)[0], kind, hook)
	except Exception:
		return True


def hook_beat_path(sid):
	"""Path of the heartbeat file (its mtime counts) the prompt and post hooks of host session SID leave in the state folder."""
	return os.path.join(home.STATE, "hook-beats", re.sub(r"[^\w-]", "_", str(sid or "default"))[:80])


def _hook_beat(sid):
	"""Refresh the heartbeat of host session SID, at most once per minute (else only one stat call); never raises."""
	path = hook_beat_path(sid)
	try:
		if not 0 <= time.time() - os.stat(path).st_mtime < 60:
			os.utime(path)
	except OSError:
		try:
			os.makedirs(os.path.dirname(path), exist_ok=True)
			open(path, "a").close()
		except OSError:
			pass


def _running_agents():
	"""Return [{agent, status, what}] of the registered sub-agents that are RUNNING now."""
	out = []
	for e in running.read_procs():
		if e.get("kind") == "agent" and registry.execution.may_run(e) and registry.agent_state(e) in registry.execution.RESERVED:
			out.append({"agent": e.get("agent"), "status": e.get("status"), "what": str(e.get("what") or "")[:80]})
	return out


def _holds_master(lock, data):
	"""True when the live master lock LOCK belongs to the session of hook payload DATA."""
	return (bool(lock.get("name")) and not master_lock.lock_unreadable(lock) and processes.owner_state(lock) == "alive"
	        and not master_lock.owner_mismatch(lock, processes.session_pid(), data.get("session_id")))


def compaction_snapshot(data):
	"""Return (is_master, snapshot) for the session of hook payload DATA: master lock facts, running agents, handover, context."""
	lock = master_lock.read_lock() or {}
	is_master = _holds_master(lock, data)
	tp = os.path.expanduser(str(data.get("transcript_path") or ""))
	ctx = P.last_context_tokens(tp, main_only=True) if tp and os.path.isfile(tp) else 0
	snap = {"session_id": str(data.get("session_id") or ""), "trigger": data.get("trigger") or "", "master": lock.get("name"),
	        "pid": lock.get("pid"), "fence": lock.get("fence_token"), "agents": _running_agents(), "handover": handover.HANDOVER,
	        "context": ctx, "provider": lock.get("provider") or ""}
	if is_master:
		snap["master_questions"] = question_reminders(data)
	return is_master, snap


def compaction_reinject_text(data):
	"""Return the state text for a session that just compacted (SessionStart source `compact`), or None for a non-master session.

	Re-checks the lock live: the role is reported KEPT only when this session still owns the master lock; the agent list is the
	live registry, and agents that finished since the PreCompact snapshot are named.
	"""
	from smk.usage import context_tuning
	T = for_master(context_tuning, _submod)
	snap = T.read_snapshot(home.STATE)
	sid = str(data.get("session_id") or "")
	own_snap = bool(snap) and snap.get("pending") and str(snap.get("session_id") or "") == sid
	lock = master_lock.read_lock() or {}
	blocks = master_lock.master_blocks(processes.session_pid())
	if _holds_master(lock, data) and not blocks:
		line = ("Master role: KEPT. This session is still MASTER `%s` (lock verified: pid %s, fence #%s)."
		        % (lock["name"], lock.get("pid"), lock.get("fence_token")))
	elif own_snap:
		line = ("Master role: NOT CONFIRMED (lock now: %s). Do not write master-only files; run `python3 -I %s/master.py who` and "
		        "`claim` again only if no other master is alive." % (blocks or "no live master", home.KIT_REL))
	else:
		return None
	text = T.reinject_text(snap if own_snap else {"handover": handover.HANDOVER}, line, _running_agents(), home.KIT_REL)
	if own_snap:
		T.mark_reinjected(home.STATE, P.write_atomic, snapshot=snap)
	T.log_compaction(home.STATE, {"event": "reinject", "session_id": sid, "via": "session_start"})
	return text


def guard_reasons(data, blocking=False):
	"""10.10.0: why the master's handover/memory is stale while the context is over the hard limit (list, [] = fine, fails open).
	BLOCKING: the caller blocks on a reason."""
	try:
		from smk.hooks import precompact_guard
		G = for_master(precompact_guard, _submod)
		tp = os.path.expanduser(str(data.get("transcript_path") or ""))
		if not tp or not os.path.isfile(tp):
			return []
		hard = P.role_limit(P.provider_of_transcript(tp), "master", home.CONFIG, P.saved_settings(home.STATE, home.CONFIG), model=P.last_model(tp) or None)["tokens"]
		return G.stale_reasons(home.PROJECT, home.STATE, home.CONFIG, handover.HANDOVER, data, hard,
		                       lambda path: P.last_context_tokens(path, main_only=True), since_of=P.context_over_since,
		                       note_of=lambda note, state: _note_reasons(note, state, blocking))
	except Exception:
		return []


def _note_reasons(note, state, blocking):
	"""Which running agents and tasks in progress the handover NOTE does not name (smk.session.note_check)."""
	from smk.session import note_check
	return note_check.reasons(note, state, blocking, _running_agents)


def _record_native_stop(data):
	"""Record a stop attempt for a known native agent without closing its registration."""
	agent_id = P.hook_agent_id(data)
	pid = processes.session_pid() if agent_id else None
	if not pid:
		return
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard, PC.state_files().HOOK_WAIT)
		rows = running.read_procs()
		entry = next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("by") == "agent-hook"
		              and e.get("agent_id") == agent_id and e.get("pid") == pid), None)
		if entry and not (entry.get("done") or entry.get("archived") or entry.get("ended")):
			entry["native_stop"] = {"time": time.time(), "transcript": data.get("agent_transcript_path")}
			running.write_procs(rows)

"""Cross-provider question requests and master improvement notes.

Sub-agents submit numbered-question requests to the master inbox; only the
master promotes a request into the protected question ledger. Master notes use
an append-only JSONL ledger in docs/ so the next provider can continue them.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import re
import sys

version = "1.0.0"
requires = ">=10.1"

NOTE_ID_RE = re.compile(r"^MI-(\d+)$")
REQUEST_ID_RE = re.compile(r"^QREQ-(\d+)$")


def _timestamp():
	"""Return the current UTC time as an ISO-8601 string."""
	return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _registry():
	"""Return the provider registry module (providers/__init__.py) of the running master.py."""
	m = _master_module()
	reg = getattr(m, "P", None) if m else None
	return reg if reg is not None else sys.modules.get("providers")


def _provider_label(provider):
	"""Return the display name of the provider id PROVIDER (skill label, then label, then the id)."""
	reg = _registry()
	prov = reg.get_provider(provider) if reg else None
	return (prov.SKILL_LABEL or prov.LABEL or prov.NAME) if prov else provider


def _provider(value):
	"""Normalize a provider VALUE (id or alias) to a registered provider id."""
	reg = _registry()
	if reg is None:
		raise ValueError("provider registry unavailable")
	p = reg.canonical_provider(value)
	if reg.get_provider(p) is None:
		raise ValueError("provider is required; use one of: " + ", ".join(reg.provider_ids()))
	return p


def _master_module():
	"""Return the module that runs master.py."""
	import sys
	m = sys.modules.get("__main__")
	if m and hasattr(m, "session_pid") and hasattr(m, "read_lock"):
		return m
	for m in sys.modules.values():
		if getattr(m, "__file__", None) and os.path.basename(m.__file__) == "master.py" and hasattr(m, "session_pid"):
			return m
	return None


def _state_files():
	"""Return the kit's shared module for state files (state_files.py)."""
	return sys.modules["smk_platform_compat"].state_files()


def _read_events(path):
	"""Return the events stored in the JSONL file PATH; damaged lines are skipped and their number is reported on stderr."""
	sf = _state_files()
	lines = sf.read_jsonl(path, sf.is_object)
	sf.report_damaged(path, [n for n, row, _ in lines if row is None])
	return [row for _, row, _ in lines if row is not None]


def _append(api, path, row):
	"""Serialize cross-provider appends so concurrent sessions cannot reuse IDs or interleave events."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with api.lock("master-notes-ledgers", timeout=10.0) as held:
		if not held:
			raise RuntimeError("timed out waiting for the master notes ledger lock; nothing was written")
		_append_line(path, row)


@contextmanager
def _note_guard(row):
	"""Recheck a note writer under the claim guard. Question requests remain open to agents."""
	if "note_id" not in row:
		yield
		return
	m = _master_module()
	me = m.P.env_session_pid() or m.session_pid()	# before the guard: other sessions wait for it
	with open(m.GUARD, "a+") as guard:
		m.lock_ex(guard)
		lock = m.read_lock()
		fence = row.get("actor_fence_token", row.get("fence_token"))
		if not lock or not row.get("actor_identity_verified", row.get("identity_verified")) or fence != lock.get("fence_token"):
			raise ValueError("claim master before writing improvement notes")
		if m.master_blocks(me, fence_token=fence, locked=True):
			raise ValueError("master changed before note write")
		yield


def _append_line(path, row):
	"""Persist one compact JSONL event and fsync it so the audit trail survives a stopped session."""
	with _note_guard(row):
		_state_files().append_jsonl(path, [row], fsync=True, ensure_ascii=False, separators=(",", ":"))


def _latest(rows, id_key):
	"""Replay append-only status events into current items while retaining each original add record."""
	items = {}
	for row in rows:
		ident = row.get(id_key)
		if not ident:
			continue
		if row.get("event") == "add" or row.get("event") == "request":
			items[ident] = dict(row)
		elif ident in items and row.get("event") == "comment":
			items[ident].setdefault("comments", []).append(row)
		elif ident in items:
			items[ident].update(row)
	return items


def _next_id(path, pattern, key):
	"""Return the next free id for PATTERN (number part of KEY) in the ledger PATH. An id that can still be read in a damaged line is used."""
	sf, nums = _state_files(), []
	for _, row, raw in sf.read_jsonl(path, sf.is_object):
		if row is None:
			found = re.search(r'"%s":\s*"([^"]*)"' % key, raw.decode("utf-8", "replace"))
			row = {key: found.group(1)} if found else {}
		m = pattern.match(str(row.get(key, "")))
		if m:
			nums.append(int(m.group(1)))
	return "MI-%04d" % (max(nums or [0]) + 1) if key == "note_id" else "QREQ-%04d" % (max(nums or [0]) + 1)


def _explicit_identity(args):
	"""Explicit labels provide attribution only. Mutations require a verified master."""
	m = _master_module()
	lock = m.read_lock() if m else None
	pid = lock.get("pid") if isinstance(lock, dict) else None
	# A restricted process table must not turn a recorded master into an unowned ledger.
	state = m.owner_state(lock) if lock and hasattr(m, "owner_state") else None
	if state == "unknown":
		raise ValueError("master ownership UNKNOWN. Retry with host process access before writing")
	live = state == "alive" if state else bool(pid and m and m.alive(pid))
	if not live:
		raise ValueError("claim master before writing notes or reviewing question requests")
	env_pid = _registry().env_session_pid()
	me = int(env_pid) if env_pid else (m.session_pid() if m else None)
	if live and hasattr(m, "_owner_mismatch") and m._owner_mismatch(lock, me):
		raise ValueError("master lock belongs to %s, session identity or fence mismatch" % (lock.get("name") or "unnamed session"))
	if live and (not me or int(me) != int(pid)):
		name = lock.get("name") or "unnamed session"
		raise ValueError("active master is %s (pid %s); this session is not verified as master" % (name, pid))
	if pid and env_pid and int(env_pid) != int(pid):
		name = lock.get("name") or "unnamed session"
		raise ValueError("master lock belongs to %s (pid %s), while this session reports pid %s; claim master before writing" %
		                 (name, pid, env_pid))
	current_lock = bool(live and me and int(me) == int(pid))
	name = str(getattr(args, "master", None) or ((lock or {}).get("name") if current_lock else "") or "").strip()
	prov_hint = None
	if m and live:
		try:
			prov_hint = m.session_provider()
		except Exception:
			pass
	provider = _provider(getattr(args, "provider", None) or (lock or {}).get("provider") or prov_hint or os.environ.get("SESSION_MASTER_PROVIDER"))
	if not name:
		raise ValueError("name the elected master with claim before writing")
	if current_lock and (lock or {}).get("name") and name != lock["name"]:
		raise ValueError("--master must match live master name %r" % lock["name"])
	model = str(getattr(args, "model", None) or os.environ.get("MASTER_MODEL") or "").strip() or None
	return {
		"provider": provider,
		"provider_label": _provider_label(provider),
		"master": name,
		"session_pid": int(me) if me else None,
		"fence_token": (lock or {}).get("fence_token") if current_lock else None,
		"model": model,
		"identity_verified": bool(live and me and int(me) == int(pid)),
	}


def _with_session_identity(identity, action):
	"""Make a validated explicit session PID visible to legacy master-only actions for this call only."""
	m = _master_module()
	pid = identity.get("session_pid")
	if not m or not pid:
		return action()
	old = m.session_pid
	m.session_pid = lambda: pid
	try:
		return action()
	finally:
		m.session_pid = old


def _actor(args):
	"""Return the verified identity (provider, session) behind a command's ARGS."""
	identity = _explicit_identity(args)
	return {"actor_provider": identity["provider"], "actor_master": identity["master"],
	        "actor_model": identity["model"], "actor_fence_token": identity["fence_token"],
	        "actor_identity_verified": identity["identity_verified"]}


def _note_items(path):
	"""Return the latest state of every note."""
	return _latest(_read_events(path), "note_id")


def _request_items(path):
	"""Return the latest state of every question request."""
	return _latest(_read_events(path), "request_id")


def _open_notes(path):
	"""Return the notes that are open, doing or blocked."""
	return [x for x in _note_items(path).values() if x.get("status", "open") in ("open", "doing", "blocked")]


def _pending_requests(path):
	"""Return the question requests waiting for the master."""
	return [x for x in _request_items(path).values() if x.get("status", "pending") == "pending"]


def _display_note(row):
	"""Format a note ROW as one display line."""
	provider = row.get("provider", "?")
	provider_label = row.get("provider_label")
	provider_text = "%s (%s)" % (provider_label, provider) if provider_label and provider_label != provider else provider
	print("%s [%s/%s] %s | provider=%s master=%s | %s" % (
		row.get("note_id", "?"), row.get("status", "open"), row.get("kind", "note"), row.get("title", ""),
		provider_text, row.get("master", "?"), row.get("created_at", "?")))
	print("  " + str(row.get("details", "")).replace("\n", "\n  "))
	for field in ("observation", "observed", "expected", "impact", "evidence", "recommendation"):
		if row.get(field):
			print("  %s: %s" % (field.capitalize(), str(row[field]).replace("\n", "\n  ")))
	for comment in row.get("comments", []):
		print("  %s %s" % (comment["ts"], comment["text"]))
	if row.get("task_id"):
		print("  Linked task: T%s" % row["task_id"])


def register(api):
	"""Expose the request and improvement workflows as plugin commands, keeping protected master.py unchanged."""
	project = getattr(api, "project_dir", None) or os.getcwd()
	notes_path = getattr(api, "improvement_ledger", None) or os.path.join(project, "docs", "master-improvement-ledger.jsonl")
	requests_path = api.state_path("question-requests.jsonl")

	def note_parser():
		"""Build the argument parser of `improvements`."""
		p = argparse.ArgumentParser(prog="master.py improvements", description="Append-only, cross-provider master improvement ledger")
		s = p.add_subparsers(dest="action", required=True)
		add = s.add_parser("add", help="record a self-improvement note or bug")
		add.add_argument("--kind", choices=("bug", "improvement", "workflow"), required=True)
		add.add_argument("--title", required=True)
		add.add_argument("--details", required=True, help="full context and observed behaviour")
		for field in ("observation", "expected", "impact", "evidence", "recommendation"):
			add.add_argument("--" + field, dest=field)
		add.add_argument("--provider")
		add.add_argument("--master")
		add.add_argument("--model")
		add.add_argument("--priority", choices=("low", "medium", "high", "critical"), default="medium")
		add.add_argument("--task", type=int)
		ls = s.add_parser("list", help="list open notes; --all includes processed notes")
		ls.add_argument("--all", action="store_true")
		ls.add_argument("--json", action="store_true")
		nxt = s.add_parser("next", help="show the oldest open note for the idle master")
		show = s.add_parser("show", help="show one note in full")
		show.add_argument("note_id")
		s.add_parser("queue", help="link all actionable notes to tasks once, oldest first")
		comment = s.add_parser("comment", help="append an instruction without changing note status")
		comment.add_argument("note_id")
		comment.add_argument("--text", required=True)
		comment.add_argument("--master")
		comment.add_argument("--provider")
		comment.add_argument("--model")
		for action in ("start", "done", "block", "reopen", "task"):
			sp = s.add_parser(action, help={"start": "mark a note in progress", "done": "close a processed note",
				"block": "record a blocker", "reopen": "reopen a note", "task": "create and link a numbered task"}[action])
			sp.add_argument("note_id")
			sp.add_argument("--provider")
			sp.add_argument("--master")
			sp.add_argument("--model")
			if action == "done":
				sp.add_argument("--result", required=True)
			elif action == "block":
				sp.add_argument("--reason", required=True)
		return p

	def question_parser():
		"""Build the argument parser of `q-request`."""
		p = argparse.ArgumentParser(prog="master.py q-request", description="Submit a numbered-question request to the master inbox")
		p.add_argument("--title", required=True)
		p.add_argument("--text", required=True, help="question text")
		p.add_argument("--provider", required=True, help="requesting provider, e.g. codex or gemini")
		p.add_argument("--from", dest="requester", required=True, help="sub-agent or session name")
		p.add_argument("--model")
		p.add_argument("--task", type=int)
		p.add_argument("--option", action="append", default=[], help="repeat for each option; options are labelled automatically")
		p.add_argument("--default", help="default option letter (a-z) or explanatory text")
		return p

	def command_improvements(argv):
		"""Run `improvements` (add, list, update notes)."""
		args = note_parser().parse_args(argv)
		if args.action == "add":
			identity = _explicit_identity(args)
			os.makedirs(os.path.dirname(notes_path), exist_ok=True)
			with api.lock("master-notes-ledgers", timeout=10.0) as held:
				if not held:
					raise RuntimeError("timed out waiting for the master notes ledger lock; nothing was written")
				ident = _next_id(notes_path, NOTE_ID_RE, "note_id")
				row = {"ts": _timestamp(), "note_id": ident, "event": "add", "status": "open",
				       "created_at": _timestamp(), "provider": identity["provider"], "provider_label": identity["provider_label"],
				       "master": identity["master"], "fence_token": identity["fence_token"], "model": identity["model"],
				       "identity_verified": identity["identity_verified"], "kind": args.kind, "priority": args.priority,
				       "title": args.title.strip(), "details": args.details.strip()}
				for field in ("observation", "expected", "impact", "evidence", "recommendation"):
					value = getattr(args, field)
					if value and value.strip():
						row[field] = value.strip()
				if args.task:
					row["task_id"] = args.task
				_append_line(notes_path, row)
			print("recorded %s in %s" % (ident, os.path.relpath(notes_path, project)))
			return 0
		items = _note_items(notes_path)
		if args.action == "list":
			rows = sorted(items.values(), key=lambda x: (x.get("created_at", ""), x.get("note_id", "")))
			if not args.all:
				rows = [x for x in rows if x.get("status", "open") in ("open", "doing", "blocked")]
			if args.json:
				print(json.dumps(rows, ensure_ascii=False, indent=2))
			else:
				for row in rows:
					_display_note(row)
				if not rows:
					print("no %s improvement notes" % ("open" if not args.all else ""))
			return 0
		if args.action == "next":
			rows = sorted((x for x in _open_notes(notes_path) if x.get("status", "open") in ("open", "doing")),
			              key=lambda x: (x.get("created_at", ""), x.get("note_id", "")))
			if not rows:
				blocked = sum(1 for x in _open_notes(notes_path) if x.get("status") == "blocked")
				print("no actionable master improvement notes" + (" (%d blocked; use `improvements list` to review)" % blocked if blocked else ""))
				return 0
			_display_note(rows[0])
			return 0
		if args.action == "show":
			row = items.get(args.note_id.upper())
			if not row:
				raise ValueError("no such note %s" % args.note_id)
			_display_note(row)
			return 0
		if args.action == "queue":
			for note in sorted(items.values(), key=lambda item: (item.get("created_at", ""), item["note_id"])):
				if note.get("status") in ("open", "doing") and not note.get("task_id"):
					if command_improvements(["task", note["note_id"]]):
						return 1
			return 0
		ident = args.note_id.upper()
		row = items.get(ident)
		if not row:
			raise ValueError("no such note %s" % ident)
			return 2
		if args.action == "comment":
			text = args.text.strip()
			if not 1 <= len(text) <= 4000:
				raise ValueError("comment must be 1..4000 characters")
			_append(api, notes_path, {"ts": _timestamp(), "note_id": ident, "event": "comment", "text": text, **_actor(args)})
			print("commented on %s" % ident)
			return 0
		if args.action == "task":
			# Serialize the read/create/link sequence across concurrent idle sweeps.
			with api.lock("improvement-tasks", timeout=10.0) as held:
				if not held:
					raise RuntimeError("improvement task queue is busy")
				identity = _explicit_identity(args)
				if not identity["identity_verified"]:
					raise ValueError("claim master before creating improvement tasks")
				row = _note_items(notes_path)[ident]
				if row.get("task_id"):
					print("%s already linked to T%s" % (ident, row["task_id"]))
					return 0
				text = "Self-improvement ledger %s: %s\n\n%s" % (ident, row["title"], row["details"])
				for key in ("observation", "expected", "impact", "evidence", "recommendation"):
					if row.get(key):
						text += "\n" + key.title() + ": " + row[key]
				for comment in row.get("comments", []):
					text += "\nComment " + comment["ts"] + ": " + comment["text"]
				n = _with_session_identity(identity, lambda: api.task("[%s] %s" % (ident, row["title"]), text))
				if n is None:
					return 1
				_event_update(api, notes_path, ident, "tasked", args, result="linked T%s" % n, task_id=n)
				print("created T%s and linked it to %s" % (n, ident))
				return 0
		status = {"start": "doing", "done": "done", "block": "blocked", "reopen": "open"}[args.action]
		changes = {}
		if args.action == "done":
			changes["result"] = args.result.strip()
		elif args.action == "block":
			changes["reason"] = args.reason.strip()
		_event_update(api, notes_path, ident, status, args, **changes)
		print("%s %s" % (ident, status))
		return 0

	def _event_update(api_, path, ident, status, args, **fields):
		"""Append an update event for the item IDENT with the new STATUS."""
		items_ = _note_items(path)
		if ident not in items_:
			raise ValueError("no such note %s" % ident)
		row = {"ts": _timestamp(), "note_id": ident, "event": status, "status": status}
		row.update(_actor(args))
		row.update({k: v for k, v in fields.items() if v not in (None, "")})
		_append(api_, path, row)

	def command_q_request(argv):
		"""Run `q-request`: submit a question request to the master inbox."""
		args = question_parser().parse_args(argv)
		provider = _provider(args.provider)
		options = [x.strip() for x in args.option if x.strip()]
		if len(options) > 26:
			raise ValueError("at most 26 options are supported")
		if args.default and options and len(args.default.strip()) == 1 and args.default.strip().lower() in "abcdefghijklmnopqrstuvwxyz":
			if ord(args.default.strip().lower()) - 97 >= len(options):
				raise ValueError("--default must name one of the supplied options")
		os.makedirs(os.path.dirname(requests_path), exist_ok=True)
		with api.lock("master-notes-ledgers", timeout=10.0) as held:
			if not held:
				raise RuntimeError("timed out waiting for the master notes ledger lock; nothing was written")
			ident = _next_id(requests_path, REQUEST_ID_RE, "request_id")
			row = {"ts": _timestamp(), "request_id": ident, "event": "request", "status": "pending",
			       "provider": provider, "provider_label": _provider_label(provider), "requester": args.requester,
			       "model": args.model, "task_id": args.task, "title": args.title.strip(), "text": args.text.strip(),
			       "options": options, "default": args.default.strip() if args.default else None}
			row = {k: v for k, v in row.items() if v not in (None, "")}
			_append_line(requests_path, row)
		message = "[Question request %s]\nRequester: %s / %s%s%s\nTitle: %s\nQuestion: %s" % (
			ident, _provider_label(provider), args.requester, (" / " + args.model) if args.model else "",
			(" / T%s" % args.task) if args.task else "", row["title"], row["text"])
		if options:
			message += "\nOptions: " + " ".join("(%s) %s" % (chr(97 + i), value) for i, value in enumerate(options))
		if row.get("default"):
			message += "\nDefault: " + row["default"]
		post_no = api.post(message)
		if post_no:
			_append(api, requests_path, {"ts": _timestamp(), "request_id": ident, "event": "posted", "inbox_post": post_no})
		print("recorded %s%s; master must review and promote it with `master.py q-promote %s`" % (
			ident, (" (inbox post #%s)" % post_no) if post_no else "", ident))
		return 0

	def command_q_requests(argv):
		"""Run `q-requests`: list the pending question requests."""
		p = argparse.ArgumentParser(prog="master.py q-requests", description="List sub-agent question requests awaiting master review")
		p.add_argument("--all", action="store_true")
		args = p.parse_args(argv)
		rows = sorted(_request_items(requests_path).values(), key=lambda x: (x.get("ts", ""), x.get("request_id", "")))
		if not args.all:
			rows = [x for x in rows if x.get("status", "pending") == "pending"]
		for row in rows:
			print("%s [%s] %s | %s/%s%s" % (row["request_id"], row.get("status", "pending"), row.get("title", ""),
			      row.get("provider", "?"), row.get("requester", "?"), (" | Q%s" % row["question_id"]) if row.get("question_id") else ""))
			print("  " + row.get("text", "").replace("\n", "\n  "))
		if not rows:
			print("no %s question requests" % ("pending" if not args.all else ""))
		return 0

	def command_q_promote(argv):
		"""Run `q-promote`: turn a reviewed request into a master question."""
		p = argparse.ArgumentParser(prog="master.py q-promote", description="Promote a reviewed question request into the master-owned question ledger")
		p.add_argument("request_id")
		p.add_argument("--provider")
		p.add_argument("--master")
		p.add_argument("--model")
		args = p.parse_args(argv)
		ident = args.request_id.upper()
		row = _request_items(requests_path).get(ident)
		if not row or row.get("status", "pending") != "pending":
			raise ValueError("no pending question request %s" % ident)
		actor = _explicit_identity(args)
		q = _with_session_identity(actor, lambda: api.ask(row["title"], row["text"], options=row.get("options") or None,
		                                                   default=row.get("default")))
		if q is None:
			print("request remains pending; only the master may promote it", file=sys.stderr)
			return 1
		_append(api, requests_path, {"ts": _timestamp(), "request_id": ident, "event": "promoted", "status": "promoted",
		       "question_id": q, "actor_provider": actor["provider"], "actor_master": actor["master"],
		       "actor_fence_token": actor["fence_token"], "actor_identity_verified": actor["identity_verified"]})
		print("promoted %s to Q%s" % (ident, q))
		return 0

	def command_q_dismiss(argv):
		"""Run `q-dismiss`: dismiss a reviewed request."""
		p = argparse.ArgumentParser(prog="master.py q-dismiss", description="Dismiss a question request after master review")
		p.add_argument("request_id")
		p.add_argument("--reason", required=True)
		p.add_argument("--provider")
		p.add_argument("--master")
		p.add_argument("--model")
		args = p.parse_args(argv)
		ident = args.request_id.upper()
		row = _request_items(requests_path).get(ident)
		if not row or row.get("status", "pending") != "pending":
			raise ValueError("no pending question request %s" % ident)
		_append(api, requests_path, {"ts": _timestamp(), "request_id": ident, "event": "dismissed", "status": "dismissed",
		       "reason": args.reason.strip(), **_actor(args)})
		print("dismissed %s" % ident)
		return 0

	def pending_summary():
		"""Return a summary of open notes and pending requests, or None."""
		notes = sorted(_open_notes(notes_path), key=lambda x: (x.get("created_at", ""), x.get("note_id", "")))
		actionable = [n for n in notes if n.get("status", "open") in ("open", "doing")]
		blocked = len(notes) - len(actionable)
		requests = _pending_requests(requests_path)
		lines = []
		if actionable:
			lines.append("master improvement ledger: %d actionable, %d blocked; next %s [%s] %s (when idle run `master.py improvements queue`, then execute the linked tasks)" % (
				len(actionable), blocked, actionable[0]["note_id"], actionable[0].get("kind", "note"), actionable[0].get("title", "")))
		elif blocked:
			lines.append("master improvement ledger: no actionable notes, %d blocked (`master.py improvements list` to review blockers)" % blocked)
		if requests:
			lines.append("sub-agent question requests: %d pending (`master.py q-requests`; review, then q-promote or q-dismiss)" % len(requests))
		return lines

	def prompt_context(prompt, data):
		"""Return the note and request summary for the user prompt hook."""
		m = _master_module()
		lock = m.read_lock() if m else None
		if not lock or not lock.get("pid"):
			return None
		env_pid = _registry().env_session_pid()
		me = int(env_pid) if env_pid else (m.session_pid() if m else None)
		if not me or int(me) != int(lock["pid"]):
			return None
		lines = pending_summary()
		if not lines:
			return None
		return "MASTER QUEUE: " + " | ".join(lines)

	def claim_line():
		"""Return the pending summary for the claim output."""
		return pending_summary() or None

	api.command("q-request", command_q_request, help="submit a sub-agent numbered-question request to the master inbox", args="--title T --text TEXT --provider P --from JOB [--option X ...] [--default a]", min_args=1)
	api.command("q-requests", command_q_requests, help="list pending sub-agent question requests", args="[--all]")
	api.command("q-promote", command_q_promote, help="promote a reviewed question request into the master-owned question ledger", args="QREQ-ID", min_args=1)
	api.command("q-dismiss", command_q_dismiss, help="dismiss a question request after master review", args="QREQ-ID --reason TEXT", min_args=1)
	api.command("improvements", command_improvements, help="append, inspect, and process the cross-provider master improvement ledger", args="add|list|next|show|comment|start|done|block|reopen|task|queue ...", min_args=1)
	api.on_claim(claim_line)
	api.on_status(claim_line)
	api.on_prompt(prompt_context)

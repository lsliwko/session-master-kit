"""Task commands: add, amend, list, status, pause, block, release, push limit, done."""
import json
import os
import re
import sys
from smk.base import bounds
from smk.base.errors import KitError
from smk.base import facts_cache, once, task_waits
from smk.base import timefmt
from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import format
from smk.ledger import timing, token_sums
from smk.ledger import item_facts, outcomes, replay, views
from smk.ledger import archive
from smk.ledger import append
from smk.ledger import chat
from smk.ledger import history
field_cmds = host.lazy("field_cmds")  # loaded when a command needs it: listing tasks does not
question_cmds = host.lazy("question_cmds")
open = PC.text_open  # text files are UTF-8 on every OS


def _load_model_quality(path):
	"""Load model_quality.py from PATH without writing bytecode into the kit folder."""
	import importlib.util
	prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	try:
		spec = sys.modules["smk_kit_loader"].spec("smk_model_quality", path)
		mq = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mq)
		return mq
	finally:
		sys.dont_write_bytecode = prev


def t_add(task, title, source="user", added=None, category=None, batch=None, project=None, only_provider=None, after=None, reuse_brief=False, before_add=None, est=None, recurring_owner=None, question=None):
	"""category, batch (10.2.0): optional ledger fields (ledger mode). project (10.9.0): target project label; default
	MASTER_TASK_PROJECT, then the configured home name for home tasks. only_provider: the provider that may run the task (ledger mode).
	AFTER is a dependency list stored atomically with the new task.
	With reuse_brief, return the existing open task for the brief label when present. BEFORE_ADD runs under the allocation lock."""
	bounds.check_estimate(host.progress_plugin() if est else None, est)
	if recurring_owner is not None and not source.startswith("recurring:"):
		raise ValueError("A recurring owner fence can only add a recurring task")
	owner = entries._named_home_owner(project)
	project = chat._project_arg(project)
	d = added or timefmt.format_local(fmt="%Y-%m-%d")
	ev = {"kind": "t", "id": None, "event": "add", "title": title, "added": d, "source": source, "project": project, "text": task, **owner}
	if est:
		ev["_est"] = est
	ev.update({k: v for k, v in (("category", category), ("batch", batch), ("only_provider", only_provider)) if v})
	field_cmds.complete_new_task(ev, after, question)
	n = append.ledger_append([ev], new_kind="t", reuse_brief_task=reuse_brief, before_add=before_add, recurring_owner=recurring_owner)
	views.write_view("t")
	if not reuse_brief:
		print(f"added T{n}: {title}")
	if not reuse_brief or ev.get("id") == n:
		host.up("plugin_event")("t_add", id=n, title=title, source=source, added=d, project=project, text=task, **({"est": est} if est else {}), **chat._qt_paths(views.list_path("t", n), "tasks_path"))
	if not reuse_brief:
		_print_similar(n, title, task)
	return n


def _print_similar(n, title, task):
	"""After t-add: name the similar open tasks that are not started, with the t-amend command."""
	opened = views.t_load()[1]
	project = next((append.entry_project(e) for e in opened if entries.t_num(e) == n), None)
	opn = [e for e in opened if entries.t_num(e) != n and append.entry_project(e) == project]
	if not opn:
		return
	if places.ledger_mode():
		idle = entries.not_started_task_ids()
	else:
		idle = {entries.t_num(e) for e in opn if entries.q_field(e, "Status").lower().startswith("open")} - entries._agent_task_ids()
	for num, name in entries.similar_tasks(title, task, [e for e in opn if entries.t_num(e) in idle]):
		print(f'similar task not started: T{num} {name}\n  to extend it instead: master.py t-amend {num} "extra instructions"')


def t_amend(n, text):
	"""Append extra instructions to open task N that is not started (ledger event "amend"); the original text stays."""
	text = str(text).strip()
	if not text or len(text) > 4000:
		raise KitError("Extra instructions need 1 to 4000 characters.")
	head, opn, done = views.t_load()
	e = next((x for x in opn if entries.t_num(x) == n), None)
	if e is None:
		if any(entries.t_num(x) == n for x in done):
			raise KitError(f"T{n} is closed: add a new task with t-add")
		raise KitError(f"T{n} is not open (see t-list)")
	if replay.is_prerelease(e):
		raise KitError(entries._amend_refusal(n))
	d = timefmt.format_local(fmt="%Y-%m-%d")
	if places.ledger_mode():
		append.ledger_append([{"kind": "t", "id": n, "event": "amend", "date": d, "text": text}])	# refuses a started task
	elif not entries.q_field(e, "Status").lower().startswith("open") or n in entries._agent_task_ids():
		raise KitError(entries._amend_refusal(n))
	opn[opn.index(e)] = entries._with_amendment(e, d, text)
	views.t_save(head, opn, done)
	print(f"T{n} amended: {entries.q_title(e)}")
	host.up("plugin_event")("ledger_event", kind="t", id=n, type="amend", fields=json.dumps({"text": text}), **chat._qt_paths(views.list_path("t", n), "tasks_path"))


def task_block_info(wait, blocked_by_provider=False):
	"""Return the active dependency references and the existing question and block-kind fields."""
	refs, questions = (wait["remaining"], wait["questions"]) if wait else ([], [])
	return {"block_kind": "question" if questions else "task" if refs else "provider" if blocked_by_provider else "",
	        "blocking_questions": questions, "blocked_by": refs}


def list_task_waits():
	"""Print unmet dependencies and the reasons for progress blocks."""
	active_waits = {}
	notes = {}
	item_facts.progress_states(blocked_notes=notes)
	for e in views.t_load(active_waits)[1]:
		n = entries.t_num(e)
		display = history._display_task_block(e, active_waits.get(n))
		if display != e:
			retry = task_waits.dependency(n, active_waits[n]["remaining"], replay.wait_reason(e))
			print(f"T{n} [{entries.q_field(display, 'Status')}] {entries.q_title(e)} | retry when {retry['retry_when']}")
		elif notes.get(n) and not replay.is_held(e):
			print(f"T{n} [blocked: {notes[n]}] {entries.q_title(e)} | retry when {task_waits.manual(notes[n])['retry_when']}")


@facts_cache.on()
@once.reads(files=True)	# one token summary for the view check, the replay and the list
def t_list(show_all=False, full=False, project=None, paused_only=False, unassigned=False, only_provider=None, flat=False, active=False, no_prerelease=False, joint={}):	# joint: {task number: state of its joint review}, read only
	"""Print the open tasks (active first, then the paused ones) and, with show_all, the done tasks.

	project keeps only that project's entries; paused_only lists just the paused open tasks; unassigned (10.10.0) keeps only
	the entries without a project (see is_unassigned); only_provider keeps only the tasks bound to that provider (`- Only provider:` line).
	A task bound to a provider that cannot be used now is listed as BLOCKED with the reason (derived, not stored).
	Paused and pre-release tasks are grouped under their reason (one line with short titles); flat keeps one line per task, full prints every field.
	"""
	views.ledger_hint()
	active_waits = {}
	dependencies = {}
	head, opn, done = views.t_load(active_waits, dependencies)
	bound = archive.task_only_providers() if places.ledger_mode() else {}
	if only_provider is not None:
		opn = [e for e in opn if bound.get(entries.t_num(e)) == only_provider]
		done = [e for e in done if bound.get(entries.t_num(e)) == only_provider]
	if unassigned:
		opn = [e for e in opn if field_cmds.is_unassigned(e)]
		done = [e for e in done if field_cmds.is_unassigned(e)]
	if project is not None:
		opn = [e for e in opn if append.entry_label(e) == project]
		done = [e for e in done if append.entry_label(e) == project]
	if paused_only:
		opn, show_all = [e for e in opn if replay.is_paused(e)], False
	if active:
		opn, show_all = [e for e in opn if not replay.is_held(e)], False
	elif no_prerelease:
		opn = [e for e in opn if not replay.is_prerelease(e)]
	if not opn:
		print("no paused tasks" if paused_only else "no open tasks")
	summ, spans = {}, {}
	if places.ledger_mode():	# 10.2.0: tokens/time of tasks with tokens events; open time counted up to now
		evs = store.ledger_events(False)
		summ, spans = token_sums.task_token_summary(evs), timing.task_spans(evs)
	tok = lambda e: (" | tokens: " + timing.tokens_note(summ[entries.t_num(e)], timing.span_text(spans.get(entries.t_num(e))))) if entries.t_num(e) in summ else ""
	notes = {}
	prog = item_facts.progress_states(blocked_notes=notes)
	labels = history._blocker_note_labels({n: notes[n] for n in map(entries.t_num, opn) if n in notes})
	why, groups = {}, {}
	for e in sorted(opn, key=lambda x: (replay.is_held(x), entries.t_num(x))):
		wait = dependencies.get(entries.t_num(e), {})
		refs = ", ".join(f"{ref} ({'open' if ref in wait['remaining'] else 'closed'})" for ref in wait.get("on" if full else "remaining", ()))
		summary = " | waits: " + refs if refs else ""
		if not (full or flat) and (replay.is_paused(e) or replay.is_prerelease(e) or replay.is_postrelease(e)):
			reason = re.sub(r"\s*\(\d{4}-\d\d-\d\d\)$", "", entries.q_field(e, "Status"))
			extra = f" (+{entries.amendment_count(e)} extra)" if entries.amendment_count(e) else ""
			tag = f" ({joint[entries.t_num(e)]})" if entries.t_num(e) in joint else ""
			groups.setdefault(reason, []).append(f"T{entries.t_num(e)} {entries.q_title(e)[:40]}{extra}{summary}{tag}")
			continue
		tid = entries.t_num(e)
		status = entries.q_field(e, "Status")
		state = prog.get(tid, status) if status.lower().startswith("open") else status
		# A progress hold can coexist with an earlier "doing" status.
		if tid in notes and status.lower().startswith(("doing", "working", "in_progress", "in progress", "started", "active")):
			state = "blocked"
		block = ""
		if bound.get(entries.t_num(e)) and not replay.is_held(e) and not state.lower().startswith(("review", "blocked")):
			why.setdefault((bound[entries.t_num(e)], entries.t_num(e)), archive.task_block_reason(bound[entries.t_num(e)], entries.t_num(e)))
			block = why[(bound[entries.t_num(e)], entries.t_num(e))]
		display = history._display_task_block(e, active_waits.get(entries.t_num(e)), links=True)
		if display != e:
			state = entries.q_field(display, "Status")
		elif state == "blocked" and tid in notes:
			hold = task_waits.manual(notes[tid])
			reason = hold["reason"] + labels.get(tid, "")
			state = "blocked: " + reason
			if full:
				block = reason
		# Explain only current holds. Closed dependencies remain visible in the full history.
		retry = None
		if tid in active_waits:
			retry = task_waits.dependency(tid, active_waits[tid]["remaining"], replay.wait_reason(e))
		elif state.lower().startswith(("blocked", "waiting", "hold", "on hold", "on_hold")):
			retry = task_waits.manual(notes.get(tid) or state)
		elif block:
			retry = task_waits.provider(bound[tid], block)
		hint = "retry when " + retry["retry_when"] if retry else ""
		if tid in active_waits and tid in notes and notes[tid] != " ".join(status.split()):
			hold = task_waits.manual(notes[tid])
			hint += f" | {hold['reason']}{labels.get(tid, '')} — {hold['retry_when']}"
		if full:
			print(display + (f"- BLOCKED: {block}\n" if block else "") + (f"- waits: {refs}\n" if refs else "")
			      + (f"- {hint}\n" if hint else "") + (f"- {joint[tid]}\n" if tid in joint else ""))
		else:
			print(f"T{entries.t_num(e)} [{'blocked' if block else state}] {entries.q_title(e)} | {entries.q_field(e, 'Task')[:110]}"
			      + (f" | topic: {entries.q_field(e, 'Topic')}" if entries.q_field(e, "Topic") else "")
			      + (f" | +{entries.amendment_count(e)} extra instructions (t-show {entries.t_num(e)})" if entries.amendment_count(e) else "")
			      + (f" | only provider {bound[entries.t_num(e)]}" + (f", BLOCKED: {block}" if block else "") if bound.get(entries.t_num(e)) else "") + tok(e) + summary
			      + (" | " + hint if hint else "") + (" | " + joint[tid] if tid in joint else ""))
	for reason, items in groups.items():
		print(f"[{reason[:100]}] {len(items)}: " + "; ".join(items))
	if show_all:
		for e in done:
			print(f"T{entries.t_num(e)} DONE {entries.q_title(e)} -> {entries.q_field(e, 'Result')[:110]}{tok(e)}")


def t_status(n, text):
	"""Set the progress status text of open task N and record it in the ledger."""
	head, opn, done = views.t_load()
	e = append.t_find(n, opn)
	d = timefmt.format_local(fmt="%Y-%m-%d")
	if places.ledger_mode():
		append.ledger_append([{"kind": "t", "id": n, "event": "status", "date": d, "text": text}])
	opn[opn.index(e)] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {text} ({d})", e)
	views.t_save(head, opn, done)
	print(f"T{n}: {text}")
	host.up("plugin_event")("t_status", id=n, title=entries.q_title(e), date=d, text=text, **chat._qt_paths(views.list_path("t", n), "tasks_path"))


def t_pause(n, reason=""):
	"""Pause open task N (ledger event "pause"): it stays in the open list with Status PAUSED and the reason."""
	head, opn, done = views.t_load()
	append.t_find(n, opn)
	reason = " ".join(str(reason).split())[:300]
	field_cmds.item_event("t", n, "pause", {"reason": reason})
	print(f"T{n} paused" + (f": {reason}" if reason else ""))


def t_resume(n):
	"""Resume a held task or clear its current wait, including a satisfied wait. A paused task retains its wait."""
	dependencies = {}
	head, opn, done = views.t_load(dependencies=dependencies)
	if not replay.is_held(append.t_find(n, opn)) and n not in dependencies:
		raise KitError(f"T{n} is not paused")
	field_cmds.item_event("t", n, "resume", {})
	left = replay.wait_reason(append.t_find(n, views.t_load()[1]))
	print(f"T{n} resumed" + (f", still BLOCKED: {left}" if left else ""))


def t_block(n, on, note="", question=None, require_question=None):
	"""Let open task N wait for the dependencies ON (ledger event "block"). Replaces an earlier wait of N.
	Exits for an unknown number, for N itself and for a wait in a circle. QUESTION is a (title, text) pair for a new question.
	REQUIRE_QUESTION is a selected question that must still be open."""
	if not places.ledger_mode():
		raise KitError("t-block needs the ledger: run `master.py ledger-import` once")
	head, opn, done = views.t_load()
	task = append._blockable_task(n, opn)
	if question is not None:
		title, text = question
		qid = question_cmds.q_add(text, title=title, project=append.entry_project(task) if host.up("PROJECTS") else entries.q_field(task, "Project") or None,
		            question_block={"kind": "t", "id": n, "event": "block", "date": timefmt.format_local(fmt="%Y-%m-%d")})
		print(f"T{n} waits for Q{qid}")
		return
	refs = field_cmds._task_wait_refs(on)
	field_cmds.item_event("t", n, "block", {"on": refs, "reason": " ".join(str(note).split())[:300]}, require_question=require_question)
	e = append.t_find(n, views.t_load()[1])
	print(f"T{n} BLOCKED: {replay.wait_reason(e)}" if replay.wait_reason(e) else f"T{n} waits for {', '.join(refs)}: " + (
		"shown when it is resumed (" + entries.q_field(e, "Status") + ")" if replay.is_held(e) else "not blocked, nothing of it is open"))


def agent_report_notes(numbers):
	"""Return warning lines for the tasks NUMBERS from recorded facts only: linked agents of the registry that are not marked done, and
	finished linked agents whose run has no token record on the task (the count is unknown, not zero). Read-only; never raises."""
	try:
		wanted = set(numbers)
		linked = [e for e in host.read_registry() if e.get("kind") == "agent" and not e.get("archived")
		          and wanted & {int(x) for x in e.get("tasks") or [] if str(x).isdigit()}]
		events = store.ledger_events(False) if places.ledger_mode() else None
		lines = []
		for n in sorted(wanted):
			mine = [e for e in linked if n in {int(x) for x in e.get("tasks") or [] if str(x).isdigit()}]
			active = [e.get("agent") or "?" for e in mine if not e.get("done")]
			if active:
				lines.append(f"WARNING: T{n} has linked agent(s) not marked done: {', '.join(active)}")
			if events is not None:
				missing = [e.get("agent") or "?" for e in mine if e.get("done") and not format.tasks_with_agent_tokens([n], e.get("agent"), events, run_id=e.get("run_id"))]
				if missing:
					lines.append(f"NOTE: T{n} has no token record for finished agent(s) {', '.join(missing)} (count unknown); see `master.py t-trace {n}` and `t-tokens`")
		return lines
	except Exception:
		return []


def t_prerelease(n, note=""):
	"""Mark open task N as finished but unreleased (ledger event "prerelease"): it stays in the open list with Status
	DONE, PRE-RELEASE (+ note) and is skipped like a paused task. t-release closes it; t-resume / t-status reopen it."""
	head, opn, done = views.t_load()
	append.t_find(n, opn)
	note = " ".join(str(note).split())[:300]
	field_cmds.item_event("t", n, "prerelease", {"reason": note})
	print(f"T{n} {replay.PRERELEASE_STATUS}" + (f": {note}" if note else ""))
	for line in agent_report_notes([n]):
		print(line, file=sys.stderr)
	question_cmds._print_freed({entries.t_num(e) for e in opn if replay.wait_reason(e)} - {n})


def t_postrelease(n, note=""):
	"""Pause open task N until the next release is completed (ledger event "postrelease"): it stays in the open list with Status
	PAUSED (POST-RELEASE) (+ note) and is skipped like a paused task. t-release reopens it; t-resume / t-status reopen it by hand."""
	head, opn, done = views.t_load()
	append.t_find(n, opn)
	note = " ".join(str(note).split())[:300]
	field_cmds.item_event("t", n, "postrelease", {"reason": note})
	print(f"T{n} {replay.POSTRELEASE_STATUS}" + (f": {note}" if note else ""))


def t_release(project=None, note="", *, numbers=None, all_projects=False, dry_run=False):
	"""Close the selected pre-release tasks and reopen post-release tasks in the project scope. Return the IDs closed or previewed."""
	name = None if all_projects else field_cmds._project_scope(project)
	scope = f" of project {name}" if name else ""
	_, opn, _ = views.t_load()
	hit = sorted(entries.t_num(e) for e in opn if replay.is_prerelease(e) and (name is None or append.scope_label(e) == name))
	if numbers is not None:
		selected = set(numbers)
		invalid = sorted(selected.difference(hit))
		if invalid:
			raise KitError(f"{entries.tasks_text(invalid)} must be open and {replay.PRERELEASE_STATUS} in the release scope{scope}")
		hit = [n for n in hit if n in selected]
	post = sorted(entries.t_num(e) for e in opn if replay.is_postrelease(e) and (name is None or append.scope_label(e) == name))
	if not dry_run:
		host.up("plugin_report")()
		note = note or "released"
		resumes = _hold_changes(post, True)
		if hit:
			# push-record uses one shared counter, independent of the selected task owners.
			push = next((e.get("hash", "") for e in reversed(store.ledger_events(False)) if e.get("kind") == "push"), "")
			release = {"kind": "t", "event": "release", "push": push, "version": host.up("kit_version")(), "note": note}
			t_done(hit, note, _release=release, _resumes=resumes)
		elif resumes:
			append.ledger_append(resumes, operation="release")
	print(f"{'would close' if dry_run else 'released'} {len(hit)} task(s){scope}" + (": " + ", ".join(f"T{n}" for n in hit) if hit else ""))
	if not dry_run:
		_holds_saved(resumes)
	if dry_run or post:
		print(f"{'would reopen' if dry_run else 'reopened'} {len(post)} PAUSED (POST-RELEASE) task(s){scope}" + (": " + ", ".join(f"T{n}" for n in post) if post else ""))
	return hit


def _hold_changes(numbers, resume, reason=""):
	"""Prepare all hold transitions for a single project command."""
	date = timefmt.format_local(fmt="%Y-%m-%d")
	reason = " ".join(str(reason).split())[:300]
	fields = {"reason": reason} if reason and not resume else {}
	return [dict(kind="t", id=n, event="resume" if resume else "pause", date=date, **fields) for n in numbers]


def _holds_saved(changes):
	"""Notify plugins and report each saved transition after publication."""
	for ev in changes:
		chat._item_event_saved(ev)
		n = ev["id"]
		if ev["event"] == "resume":
			left = replay.wait_reason(append.t_find(n, views.t_load()[1]))
			print(f"T{n} resumed" + (f", still BLOCKED: {left}" if left else ""))
		else:
			print(f"T{n} paused" + (f": {ev['reason']}" if ev.get("reason") else ""))


def t_pause_project(project, reason="", resume=False, unassigned=False):
	"""Pause (or, with resume, resume) every open task of the Project label PROJECT (unassigned, 10.10.0: every open task without a
	label); print each affected task and return their numbers."""
	head, opn, done = views.t_load()
	name = "(unassigned)" if unassigned else field_cmds._project_scope(project)
	hit = [entries.t_num(e) for e in sorted(opn, key=entries.t_num) if ((field_cmds.is_unassigned(e)) if unassigned else (append.scope_label(e) or "") == name) and (replay.is_paused(e) if resume else not replay.is_held(e) or replay.wait_reason(e))]
	if hit:
		changes = _hold_changes(hit, resume, reason)
		append.ledger_append(changes)
		_holds_saved(changes)
	print(f"{'resumed' if resume else 'paused'} {len(hit)} task(s) of project {name}" + (": " + ", ".join(f"T{n}" for n in hit) if hit else ""))
	return hit


PUSH_LIMIT_DEFAULT = 3


def push_limit(override=None):
	"""Return the daily push limit: OVERRIDE, else config `push_limit_per_day`, else 3 (0 = no limit)."""
	for v in (override, host.get("CONFIG", {}).get("push_limit_per_day")):
		if v is not None and str(v).strip() != "":
			try:
				return max(0, int(v))
			except (TypeError, ValueError):
				raise KitError("push limit must be a whole number (0 = off): %r" % (v,))
	return PUSH_LIMIT_DEFAULT


def pushes_today(events=None):
	"""Return the ledger push events (dicts) recorded on the local date of today, oldest first."""
	today = timefmt.format_local(fmt="%Y-%m-%d")
	return [e for e in (events if events is not None else store.ledger_events(False)) if e.get("kind") == "push" and str(e.get("ts", ""))[:10] == today]


def push_record(commit):
	"""Append a ledger event for one pushed commit hash (7-64 hex digits; a hash already recorded is not added twice)."""
	commit = (commit or "").strip().lower()
	if not re.fullmatch(r"[0-9a-f]{7,64}", commit):
		raise KitError("usage: master.py push-record HASH   (HASH = 7-64 hex digits of the pushed commit)")
	if any(e.get("kind") == "push" and str(e.get("hash", "")).startswith(commit[:7]) and (str(e["hash"]).startswith(commit) or commit.startswith(str(e["hash"])))
	       for e in store.ledger_events(False)):
		print("push %s already recorded" % commit)
		return
	append.ledger_append([{"kind": "push", "id": 0, "event": "push", "hash": commit}])
	print("push %s recorded (%d today)" % (commit, len(pushes_today())))


def push_check(limit=None):
	"""Print the pushes used today against the daily limit; return 0 when one more push fits (or the limit is off), else 1."""
	lim = push_limit(limit)
	used = len(pushes_today())
	if lim == 0:
		print("pushes today: %d (no daily limit)" % used)
		return 0
	left = lim - used
	print("pushes today: %d of %d%s" % (used, lim, "; next push allowed" if left > 0 else "; LIMIT REACHED, the next push would exceed it"))
	return 0 if left > 0 else 1


def _task_start_epoch(n):
	"""Epoch seconds of task N's first non-idle status event, else of its add event (ts, then added date), else None."""
	add = start = None
	for ev in store.ledger_events(False):
		if ev.get("kind") != "t" or str(ev.get("id")) != str(n):
			continue
		if ev.get("event") == "add" and add is None:
			add = format._epoch(ev.get("ts")) if not ev.get("imported") else None
			add = add if add is not None else format._epoch(ev.get("added"))
		elif ev.get("event") == "status" and start is None and not str(ev.get("text")).lower().startswith(("open", "idle")):
			start = format._epoch(ev.get("ts"))
	return start if start is not None else add


def _write_log_size(n):
	"""11.0.0: return (files, plus, minus) summed from STATE/write-log.jsonl (written by the PreToolUse hook) since task N started, or None."""
	path = os.path.join(host.up("STATE"), "write-log.jsonl")
	since = _task_start_epoch(n) or 0
	owner = store.project_ids(store.ledger_events(False)).get(("t", str(n)), "home") if host.up("PROJECTS") else None
	files, plus, minus = set(), 0, 0
	for r in PC.state_files().read_rows(path):
		try:
			if owner and r.get("project_id", "home") != owner:
				continue
			if float(r["ts"]) >= since:
				files.add(str(r["file"]))
				plus += int(r.get("plus") or 0)
				minus += int(r.get("minus") or 0)
		except (ValueError, KeyError, TypeError):
			continue
	return (len(files), plus, minus) if files else None


def _current_session_model_provider():
	"""Best-effort (model, provider) for the current session from session-stats.jsonl and the master lock; the model is attributed only when the lock holds the session or thread id."""
	prov = ""
	try:
		prov = (host.up("session_provider")() or "").strip().lower()
	except Exception:
		pass
	if not prov:
		try:
			lk = host.up("read_lock")() or {}
			prov = (lk.get("provider") or "").strip().lower()
		except Exception:
			pass
	model = ""
	try:
		stats_path = os.path.join(host.up("STATE"), "session-stats.jsonl")
		if os.path.isfile(stats_path):
			lk = host.up("read_lock")() or {}
			owner_id = lk.get("thread_id") or lk.get("session_id")
			with open(stats_path, encoding="utf-8") as f:
				for line in f:
					line = line.strip()
					if not line:
						continue
					try:
						r = json.loads(line)
					except Exception:
						continue
					if not isinstance(r, dict) or r.get("kind") != "session":
						continue
					rm = str(r.get("model") or "").strip()
					if not rm:
						continue
					rp = str(r.get("provider") or "").strip().lower()
					sid = str(r.get("session") or "").strip()
					# Codex transcript keys end in the thread UUID. Never credit an unrelated provider session.
					# Without the lock's session or thread id nothing is attributed: a session NAME is user-chosen and can collide with another transcript key.
					matches = host.up("P").is_session_key(sid, owner_id)
					if matches:
						model = rm
						if rp:
							prov = rp
	except Exception:
		pass
	return model, prov


def _ack_done_notices(numbers, opn, done):
	"""Acknowledge the task-loop notices of tasks in NUMBERS that are already done. A t-done interrupted after its ledger write
	leaves the notice unread; repeating the command repairs it before reporting that the task is no longer open."""
	open_ids = {entries.t_num(e) for e in opn}
	done_ids = {entries.t_num(e) for e in done}
	if places.ledger_mode() and host.has("ack_matching"):
		for n in numbers:
			if n not in open_ids and n in done_ids:
				host.up("ack_matching")("task-loop", f"T{n}")


def t_done(n, text, date=None, outcome=None, superseded_by=None, duplicate_of=None, auto_size=False, models=None, complexity="", quality=None, confidence="", confidence_note="", *, checks=None, left=None, kept=None, consolidated=(), _release=None, _resumes=()):
	"""outcome (10.2.0): done|failed|superseded|cancelled|duplicate (stored only when given; --superseded-by / --duplicate-of imply it).
	checks, left: what was checked and what stays open, stored and written into the outcome file (outcomes.py).
	auto_size (10.5.0): when True, sums the hook's write log since the task started (files/plus/minus) and records a size event."""
	numbers = [n] if isinstance(n, int) else list(dict.fromkeys(n))
	if not numbers:
		raise KitError("t-done needs at least one task number", code=2)
	head, opn, done = views.t_load()
	_ack_done_notices(numbers, opn, done)
	selected = [append.t_find(n, opn) for n in numbers]
	d = date or timefmt.format_local(fmt="%Y-%m-%d")
	outcome = outcome or ("superseded" if superseded_by else "duplicate" if duplicate_of else None)
	cur_model, cur_prov = _current_session_model_provider()
	evs_to_add = []
	ev = {"kind": "t", "event": "done", "date": d, "text": text}
	if kept is not None or consolidated:
		if len(numbers) != 1 or outcome not in (None, "done") or superseded_by or duplicate_of:
			raise KitError("Document consolidation requires one successfully completed task", code=2)
		if not kept or not consolidated:
			raise KitError("Supply --kept and at least one --consolidated path", code=2)
		paths = [kept, *consolidated]
		if any(not re.fullmatch(r"docs/(?:[\w-][\w. -]*/)*[\w-][\w. -]*\.md", path) for path in paths):
			raise KitError("Use project-relative Markdown paths under docs/ with forward slashes", code=2)
		if len({path.casefold() for path in paths}) != len(paths):
			raise KitError("Document consolidation paths must be distinct", code=2)
		ev["doc_consolidation"] = {"kept": kept, "sources": list(consolidated)}
	try:
		mq_path = os.path.join(host.up("KIT_DIR"), "model_quality.py")
		if os.path.isfile(mq_path):
			mq = _load_model_quality(mq_path)
			resolved_models = mq.normalize_models(models if models is not None else ([{"provider": cur_prov, "model": cur_model}] if cur_model else []))
		else:
			resolved_models = models or ([{"provider": cur_prov, "model": cur_model}] if cur_model else [])
	except Exception:
		resolved_models = models or ([{"provider": cur_prov, "model": cur_model}] if cur_model else [])
	if resolved_models:
		ev["models"] = resolved_models
	for key, value in (("complexity", complexity), ("quality", quality), ("confidence", confidence), ("confidence_note", confidence_note)):
		if value not in (None, ""):
			ev[key] = value
	if cur_model:
		ev["model"] = cur_model
	if cur_prov:
		ev["provider"] = cur_prov
	ev.update({k: v for k, v in (("outcome", outcome), ("superseded_by", superseded_by), ("duplicate_of", duplicate_of), ("checks", checks), ("left", left)) if v})
	for n, block in zip(numbers, selected):
		if auto_size:
			sz = _write_log_size(n)
			if sz:
				evs_to_add.append({"kind": "t", "id": n, "event": "size", "files": sz[0], "plus": sz[1], "minus": sz[2], "date": d})
		change = dict(ev, id=n)
		if any(v not in (None, "") for v in (quality, complexity, confidence, confidence_note, models)):
			try:
				mq = _load_model_quality(os.path.join(host.up("KIT_DIR"), "model_quality.py"))
				change["_assessment"] = mq.task_outcome(n, resolved_models, complexity, quality, confidence,
				                                       confidence_note, category="", title=entries.q_title(block), note=text)
			except ValueError as exc:
				raise KitError(str(exc)) from exc
		evs_to_add.append(change)
		if _release is not None:
			evs_to_add.append(dict(_release, id=n))
	evs_to_add.extend(_resumes)
	append.ledger_append(evs_to_add, operation="release" if _release is not None else None)
	views.write_view("t")
	for n, e in zip(numbers, selected):
		print(f"T{n} done {d} and moved to Done")
		outcomes.finished(n, entries.q_title(e), d, text, outcome, checks, left)
	for line in agent_report_notes(numbers):
		print(line, file=sys.stderr)
	question_cmds._print_freed({entries.t_num(x) for x in opn if replay.wait_reason(x)})
	for n, e in zip(numbers, selected):
		host.up("plugin_event")("t_done", id=n, title=entries.q_title(e), date=d, text=text, **chat._qt_paths(views.list_path("t", n), "tasks_path"))

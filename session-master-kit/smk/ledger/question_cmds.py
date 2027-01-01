"""Question commands: add, list, ask, answer, review, edit, handled answers."""
import os
import re
import sys
import time
from smk.ledger import access
from smk.base import bounds
from smk.base.errors import KitError
from smk.base import timefmt
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import format
from smk.ledger import item_facts
from smk.ledger import replay
from smk.ledger import seen
from smk.ledger import views
from smk.ledger import append
from smk.ledger import chat
from smk.ledger import merge
from smk.ledger import history
from smk.ledger import field_cmds


def q_picture_split(e, found, events=None):
	"""Split the resolved pictures FOUND [(row, path)] of question block E into (new, earlier, round) by its ledger events."""
	n = replay.q_num(e)
	key = append.entry_project(e) if host.up("PROJECTS") else None
	root = host.up("PROJECTS").folder(key) if host.up("PROJECTS") and key in host.up("PROJECTS").rows else host.up("PROJECT")
	evs = append._question_events(store.ledger_events(False) if events is None else events, n)
	from smk.ledger import question_pictures
	return access.for_host(question_pictures, host).split(root, found, evs, format._epoch)


def q_add_pictures(n, pictures):
	"""Validate and append pictures for q-picture and q-note without advancing the conversation or notifying the master."""
	head, opn, ans = views.q_load()
	block = append.q_find(n, opn)
	paths = chat._validate_pictures(pictures, append.entry_project(block))
	if places.ledger_mode():
		append.ledger_append([{"kind": "q", "id": n, "event": "picture", "pictures": paths}])
	else:
		opn[opn.index(block)] = replay._with_pictures(block, paths)
	views.q_save(head, opn, ans)
	print("Q%d pictures: %s" % (n, ", ".join(os.path.basename(p) for p in paths)))


def q_edit(n, title=None, default=None, project=None, text=None, pictures=(), add_pictures=(), no_answer=False, also=()):
	"""Edit an open question through one guarded ledger event without posting to the inbox.
	PICTURES replace the attached pictures (together with ADD_PICTURES, which are validated like q-add --picture); ADD_PICTURES alone add.
	ALSO: further events of question N for the same write."""
	if not places.ledger_mode():
		raise KitError("q-edit needs the ledger. Run master.py ledger-import first.")
	fields = {key: value if key == "text" else value.strip() for key, value in (("title", title), ("default", default),
	          ("project", project), ("text", text)) if value is not None}
	if not fields and not pictures and not add_pictures:
		raise KitError("q-edit needs at least one field.")
	for key, value in fields.items():
		if "\0" in value or (key != "text" and len(value.splitlines()) > 1) or (key != "default" and not value.strip()):
			raise KitError(f"Invalid value for --{key}.")
	block = next((e for es in views.q_load()[1:] for e in es if e.startswith("### Q%d " % n)), None)	# open or answered
	for key, limit, saved in (("title", bounds.QUESTION_TITLE_MAX, entries.q_title), ("text", bounds.TEXT_MAX, entries._question_text)):
		if key in fields:
			try:
				bounds.check_length("question " + key, fields[key], limit, saved(block) if block else "")
			except ValueError as ex:
				raise KitError(str(ex)) from ex
	if "project" in fields:
		fields["project"] = chat._project_arg(fields["project"])
	extra = {}
	if pictures or add_pictures:
		extra = {"pictures": chat._event_pictures(n, list(pictures) + list(add_pictures))}
		if pictures:
			extra["replace_pictures"] = True
	if no_answer:	# a pending default ends with the question
		extra.update(no_answer=True, default="")
	append.ledger_append([{"kind": "q", "id": n, "event": "edit", **fields, **extra}, *also])
	views.write_view("q")
	print(f"Q{n} edited")


def _script_buttons(scripts, key):
	"""The checked buttons of SCRIPTS = (specs, validate) for a question of project KEY, before anything is written."""
	from smk.ledger import script_actions
	specs, validate = scripts
	script_actions.refuse_others()
	return validate(script_actions.parse(specs), key)


def q_scripts(n, specs, validate):
	"""q-action: replace the script buttons of question N by SPECS = [[LABEL, SCRIPT, ARG, ...]]; an empty list removes them.
	VALIDATE(specs, key) is the session layer's check (script_runs.validate)."""
	from smk.ledger import script_actions
	script_actions.refuse_others()
	key = store.project_ids(store.ledger_events(False)).get(("q", str(n)), "home") if host.up("PROJECTS") else "home"
	script_actions.attach(n, _script_buttons((specs, validate), key) if specs else [])


def q_write(n, text, ask=False, default=None, pictures=(), project=None, scripts=None, replace=False, no_answer=False, clear=False):
	"""Write TEXT into question N with the one action its turn allows: reply when the author wrote last, reopen when it is answered
	or closed, edit (replace the open message; the old text stays in q-history) while it waits for the author. REPLACE: without
	it that edit is refused, so that no message is replaced unnoticed. SCRIPTS: the buttons which replace those of the question, CLEAR
	removes them; both in the same write as the message."""
	buttons = [] if clear else None
	if scripts:	# checked first: a refused button leaves the question as it was
		from smk.ledger import script_actions
		key = chat._project_arg(project) if project is not None else None
		if host.up("PROJECTS"):
			key = entries.label_key(key) if key else store.project_ids(store.ledger_events(False)).get(("q", str(n)), "home")
		buttons = _script_buttons(scripts, key or "home")
	if buttons is not None:
		from smk.ledger import script_actions
		_write_turn(n, text, ask, default, pictures, project, replace, no_answer, [script_actions.event(n, buttons)])
		script_actions.attached(n, buttons)
		return
	_write_turn(n, text, ask, default, pictures, project, replace, no_answer)


def _write_turn(n, text, ask, default, pictures, project, replace, no_answer, also=()):
	"""The one action of q_write(), with the events ALSO in the same write."""
	if not places.ledger_mode():
		raise KitError("q-write needs the ledger. Run master.py ledger-import first.")
	merge.refuse(n)
	seen.refuse([n])	# before the turn picks the action: a newer author message changes it
	thread = replay.question_threads(store.ledger_events(False)).get(n)
	if not thread:
		raise KitError(f"Q{n} not found")
	turn = thread["turn"]
	if turn == "master" and thread["chat"]:
		print(f"Q{n}: reply (the author wrote last)")
		return chat.chat_write("reply", n, text, project, ask=ask or default is not None, default=default, pictures=pictures, no_answer=no_answer, also=also)
	if project is not None:
		raise KitError(f"--project applies to a reply only; change the project of Q{n} in the dashboard.")
	if turn in ("answered", "closed"):
		if not no_answer:
			print(f"WARNING: Q{n} is {turn}: this message reopens it and asks the author again.")
		print(f"Q{n}: reopen (it is {turn})")
		return field_cmds.item_reopen("q", n, text=text, default=default, pictures=pictures, no_answer=no_answer, also=also)
	if turn == "author":
		if not replace:
			raise KitError(f"Q{n} waits for the author: q-write would replace your open message (the old text stays only in q-history {n}). "
			               "Give --replace to replace it, or --note to add a message beside it.")
		print(f"Q{n}: edit (it waits for the author; the old text stays in q-history {n})")
		return q_edit(n, text=text, default=default, add_pictures=pictures, no_answer=no_answer, also=also)
	raise KitError(f"Q{n} cannot take a message now (turn {turn}). Read it with master.py q-show {n}.")


def say_no_answer(n):
	"""After a write which wants no answer: say so, and which tasks go on waiting for question N."""
	print(f"Q{n}: for information, it does not wait for the author")
	dependencies = {}
	views.t_load(dependencies=dependencies)
	for task, wait in sorted(dependencies.items()):
		if "Q%d" % n in wait["remaining"]:
			print(f"T{task} waits for Q{n}: no answer will come, the task stays blocked (change its wait with t-block {task} --on ...)")


def q_unlabelled_default(text):
	"""9.9.0: True when the text labels option b (or later) but has no option a: the default option must be labelled too."""
	t = text or ""
	later = re.search(r"\([b-e]\)|(?<![\w(])[b-e]\s*=", t)
	first = re.search(r"\(a\)|(?<![\w(])a\s*=", t)
	return bool(later and not first)


def q_add(question, board="-", where="-", title=None, asked=None, default=None, supersedes=None, prov=None, batch=None, project=None, pictures=(), question_block=None, topic=None, new_topic=None, approval=False, all_pictures=False, scripts=None, no_answer=False, proposed_answers=None):
	"""prov (10.2.0): provenance flags {task, agent, session_name, model, source, category, blocks}; the session name (master lock) and
	the model (env MASTER_MODEL / config master_model) are filled in when not given.
	NEW_TOPIC (command line only) checks TOPIC against the project's topics; True allows a new one.
	project (10.9.0): target project label with the same default as `t_add`.
	QUESTION_BLOCK is an optional t-block event written atomically with this question.
	APPROVAL assigns letters to the supplied pictures in attachment order."""
	owner = entries._named_home_owner(project)
	if host.up("PROJECTS") and not project and prov:
		project = host.up("project_for_tasks")(entries.task_ids(prov.get("task")) or prov.get("blocks") or ())
		owner = {}
		name = host.up("P").configured_project_name(host.up("CONFIG"))
		if project == "home" and name:
			project = os.environ.get("MASTER_TASK_PROJECT") or name
			if not os.environ.get("MASTER_TASK_PROJECT"):
				owner = {"project_id": "home"}
	project = chat._project_arg(project)
	from smk.ledger import question_topics
	topic = access.for_host(question_topics, host).topic_arg(topic) if topic is not None else ""
	key = entries.label_key(project) if host.up("PROJECTS") else "home"
	pictures = chat._validate_pictures(pictures, key) if pictures else []
	if all_pictures and not approval:
		raise KitError("--all-pictures requires --approval.")
	if approval and (not 1 <= len(pictures) <= 3 or default):
		raise KitError("--approval needs one to three distinct --picture paths and no --default.")
	if (topic or approval) and not places.ledger_mode():
		raise KitError("Topics and approvals need the ledger. Run master.py ledger-import first.")
	if topic and new_topic is not None:	# given on the command line: reuse the project's topics
		topic = access.for_host(question_topics, host).reuse(topic, owner.get("project_id"), project, new_topic, warn=True)
	_, opn, _ = views.q_load()
	prov = {k: v for k, v in (prov or {}).items() if v not in (None, "", [])}
	extra = {}
	if places.ledger_mode():
		extra = dict(prov, **owner)
		if proposed_answers is not None:
			extra["proposed_answers"] = proposed_answers
		if no_answer:
			extra["no_answer"] = True
		if pictures:
			extra["pictures"] = pictures
		if topic:
			extra["topic"] = topic
		if approval:
			extra["approval"] = len(pictures)
			if all_pictures:
				extra["all_pictures"] = True
		if prov:
			extra["prov_flags"] = True
		if not extra.get("session_name"):
			try:
				nm = (host.up("read_lock")() or {}).get("name")
			except Exception:
				nm = None
			if nm:
				extra["session_name"] = nm
		if not extra.get("model") and (os.environ.get("MASTER_MODEL") or host.up("CONFIG").get("master_model")):
			extra["model"] = os.environ.get("MASTER_MODEL") or host.up("CONFIG").get("master_model")
		if not asked:
			extra["asked_at"] = store.ts_now()
		if batch:
			extra["batch"] = batch
		if prov.get("blocks"):
			known = {int(e["id"]) for e in store.ledger_events(False) if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
			bad = [t for t in prov["blocks"] if t not in known]
			if bad:
				raise KitError("--blocks: no such task %s (see t-list --all); nothing added" % ", ".join("T%d" % t for t in bad))
	if q_unlabelled_default(question):
		print("WARNING: the question labels option (b) or later but no option (a): label EVERY option, also the default "
		      '("(a) keep ... (b) ..."), so a reply "a" is never ambiguous', file=sys.stderr)
	d = asked or timefmt.format_local(fmt="%Y-%m-%d")
	title = title or (board + ": " + " ".join(question.split())[:50]).strip(": ")
	for key, value in (("title", title), ("board", board), ("where", where), ("asked", d), ("default", default)):
		if value and len((value + "\n").splitlines()) > 1:
			raise KitError(f"Use a single line for --{key}")
	opts = ({a["id"]: a["text"] for a in proposed_answers} if proposed_answers is not None else host.up("q_options")(question))
	dval = None
	if default:	# 9.6.0: what a bare "OK" means; a letter picks that option
		k = default.strip().strip("()").lower()
		dval = default.strip() if proposed_answers is not None else ("(%s) %s" % (k, opts[k]) if k in opts else default.strip())
	changes = [dict({"kind": "q", "id": None, "event": "add", "title": title, "board": board, "where": where, "asked": d,
	                 "text": question, "default": dval, "project": project}, **extra)]
	buttons = None
	if scripts:
		key = owner.get("project_id") or (entries.label_key(project) if host.up("PROJECTS") and project else "home")
		buttons = _script_buttons(scripts, key)
	old = None
	waiting = _waiting_tasks() if supersedes else ()
	if supersedes:	# 9.9.0: the old question moves to Answered as superseded
		old = next((e for e in opn if replay.q_num(e) == supersedes), None)
		if old is None:
			print(f"WARNING: --supersedes Q{supersedes}: not an open question (nothing superseded)", file=sys.stderr)
		else:
			changes.append({"kind": "q", "id": supersedes, "event": "superseded", "date": d})
	if buttons:
		from smk.ledger import script_actions
		changes.append(script_actions.event(None, buttons))
	n = append.ledger_append(changes, new_kind="q", question_block=question_block)
	if not default and opts and not approval:
		print("WARNING: Q%d has options %s but no --default: a bare OK will be ambiguous (q-add --default a|TEXT)" % (n, "/".join(sorted(opts))), file=sys.stderr)
	views._write_views(("t", "q") if prov.get("blocks") else ("q",))
	print(f"added Q{n}: {title}" + (f" (Q{supersedes} superseded)" if supersedes and old is not None else ""))
	if buttons:
		script_actions.attached(n, buttons)
	if approval:
		print("Approval: all pictures together" if all_pictures else "Approval: choose one picture (" + "/".join("ABC"[:len(pictures)]) + ")")
	_print_freed(waiting)
	host.up("plugin_event")("q_add", id=n, title=title, board=board, where=where, asked=d, text=question, default=dval, project=project,
	             supersedes=supersedes if old is not None else None, **chat._qt_paths(views.list_path("q", n)))
	if question_block is not None:
		chat._item_event_saved(question_block)
	return n


def q_list(show_all=False, full=False, project=None, unassigned=False, master=False):
	"""List the author queue, pending master replies or all conversations, optionally filtering by project."""
	views.ledger_hint()
	head, opn, ans = views.q_load()
	if master or show_all:
		threads, author = history.conversations()
		hits = 0
		for n, block in author.items():
			if (unassigned and not field_cmds.is_unassigned(block)) or (project and append.entry_label(block) != project):
				continue
			if master and threads[n]["turn"] != "master":
				continue
			hits += 1
			print(block if full else f"Q{n} [{entries.q_field(block, 'Status')}] {entries.q_title(block)} · {append.entry_label(block)}")
			if threads[n]["turn"] == "master":
				print(chat.reply_hint(n, threads[n], threads))
		if master:
			if not hits:
				print("No questions waiting for master")
			print_unhandled_answers(project, unassigned)
			return
	if unassigned:
		opn = [e for e in opn if field_cmds.is_unassigned(e)]
		ans = [e for e in ans if field_cmds.is_unassigned(e)]
	if project is not None:
		opn = [e for e in opn if append.entry_label(e) == project]
		ans = [e for e in ans if append.entry_label(e) == project]
	if not opn:
		print("no open questions")
	for e in sorted(opn, key=lambda e: (chat.q_asked_dates(e)[1], replay.q_num(e))):
		a, l = chat.q_asked_dates(e)
		names = history._picture_names(e)
		if full:
			print(e)
			if names:
				print("  Pictures: " + names)
		else:
			ok = host.up("q_ok")(e)
			print(f"Q{replay.q_num(e)} [asked {a}, last {l}] {entries.q_title(e)} | board {entries.q_field(e, 'Board')} | where {entries.q_field(e, 'Where')}" + (f" | tasks {entries.q_field(e, 'Tasks')}" if entries.q_field(e, "Tasks") else "") + f" | {entries.q_field(e, 'Question')[:110]}" + (f" | {ok}" if ok else "") + (f" | pictures: {names}" if names else ""))
	if opn:
		nxt = min(opn, key=lambda e: (chat.q_asked_dates(e)[1], replay.q_num(e)))
		print(f"ASK NEXT: Q{replay.q_num(nxt)} {entries.q_title(nxt)}  (then: master.py q-asked {replay.q_num(nxt)})")
	if show_all:
		for e in ans:
			names = history._picture_names(e)
			print(f"Q{replay.q_num(e)} ANSWERED {entries.q_field(e, 'Status')}: {entries.q_title(e)} -> {entries.q_field(e, 'Answer')[:110]}" + (f" | pictures: {names}" if names else ""))
	print_unhandled_answers(project, unassigned)


CLOSE_AFTER_DAYS = 7
_warned_fraction = False


def close_after_days():
	"""Setting questions.close_after_days: after so many days a finished question closes by itself; 0 = never."""
	global _warned_fraction
	section = host.up("CONFIG").get("questions")
	value = section.get("close_after_days", CLOSE_AFTER_DAYS) if isinstance(section, dict) else CLOSE_AFTER_DAYS
	if type(value) is float and value >= 0:
		if not value.is_integer():
			if not _warned_fraction:
				print("WARNING: questions.close_after_days needs whole days. Auto-close disabled.", file=sys.stderr)
				_warned_fraction = True
			return 0
		return int(value)
	return value if type(value) is int and value >= 0 else CLOSE_AFTER_DAYS


def q_close_idle(now=None):
	"""Close the questions that are finished: the last message is the master's and that old, nothing is open for the author,
	it is no approval, the author has read it and no linked task is unfinished. Return the closed numbers."""
	days = close_after_days()
	if not days or not places.ledger_mode():
		return []
	now = time.time() if now is None else now
	threads = chat.question_snapshot()[3]
	open_tasks = {entries.t_num(e) for e in views.t_load()[1] if not replay.is_prerelease(e)}
	busy = {str(q) for t, facts in item_facts.task_facts(store.ledger_events(False)).items() if t in open_tasks for q in facts["q"]}
	def eligible(n):
		thread = threads[n]
		if thread.get("local_turn", thread["turn"]) != "answered" or thread["approval"] or thread["read"] is not True or str(n) in busy:
			return False
		last = thread["messages"][-1]
		at = max(filter(None, (format._epoch(last["time"]), format._epoch(thread.get("edited_at")))), default=None)
		return last["side"] == "master" and at is not None and now - at >= days * 86400

	closed = []
	for n, thread in sorted(threads.items()):
		if thread.get("merged_into") or not all(eligible(q) for q in (n, *thread.get("merged", ()))):
			continue
		ev = {"kind": "q", "id": n, "event": "close", "closure": "auto", "days": days, "_revision": thread["revision"]}
		try:
			append.ledger_append([ev])
		except KitError as ex:	# the question changed meanwhile: the next round looks again
			print(f"Q{n} not closed: {ex}", file=sys.stderr)
			continue
		chat._item_event_saved(ev)
		closed.append(n)
	return closed


def q_asked(n, reason=None):
	"""reason (10.2.0): why the question is asked again (shown as re-asked N (reasons))."""
	head, opn, ans = views.q_load()
	e = append.q_find(n, opn)
	d = timefmt.format_local(fmt="%Y-%m-%d")
	if places.ledger_mode():
		ev = {"kind": "q", "id": n, "event": "asked", "date": d, "asked_at": store.ts_now()}
		if reason:
			ev["reason"] = reason
		append.ledger_append([ev])
	opn[opn.index(e)] = re.sub(r"(?m)^- Asked: (\S+) \(last: \S+\)$", lambda m: f"- Asked: {m.group(1)} (last: {d})", e)
	views.q_save(head, opn, ans)
	ok = host.up("q_ok")(e)
	print(f"Q{n}: last asked {d}" + (f" | {ok}" if ok else ""))
	host.up("plugin_event")("q_asked", id=n, title=entries.q_title(e), date=d, **chat._qt_paths(views.list_path("q", n)))	# 10.1.0


def answer_type(text, default=None):
	"""default-ok (a bare OK/yes when the question has a default), option (a single option letter), else free-text."""
	t = str(text or "").strip().lower().rstrip(".!")
	if t in ("ok", "okay", "yes", "default", "ok default", "fine", "go", "go ahead") and default:
		return "default-ok"
	if re.fullmatch(r"\(?[a-e]\)?", t):
		return "option"
	return "free-text"


def unhandled_answers(events=None):
	"""Outstanding answers, newest ledger event first."""
	if events is None:
		events = store.ledger_events(False)
	return [ev for ev in reversed(list(replay._answer_records(events).values())) if not ev.get("handled_by") and not ev.get("reopened")]


def answer_warning(ev):
	"""Format an outstanding answer warning with linked tasks and a compact excerpt."""
	tasks = entries.tasks_text(ev.get("answer_tasks"))
	linked = f" ({tasks})" if tasks else ""
	return f"ANSWERED, NOT HANDLED: Q{ev['id']}{linked} {ev['answer_title']}: " + " ".join(ev["text"].split())[:80]


def print_unhandled_answers(project=None, unassigned=False):
	"""Print up to ten outstanding answer warnings in scope and count any remaining."""
	events = store.ledger_events(False)
	pending = unhandled_answers(events)
	if pending and (project is not None or unassigned):
		author = {}
		opened, closed = replay.ledger_replay("q", events, author=author)
		visible = {replay.q_num(b) for b in opened + closed + list(author.values()) if (field_cmds.is_unassigned(b) if unassigned else append.entry_label(b) == project)}
		pending = [ev for ev in pending if ev["id"] in visible]
	for ev in pending[:10]:
		print(answer_warning(ev))
	if len(pending) > 10:
		print(f"ANSWERED, NOT HANDLED: {len(pending) - 10} more")


def q_handled(numbers, note=""):
	"""Acknowledge the outstanding answers to one or more questions."""
	if not places.ledger_mode():
		raise KitError("q-handled needs the ledger. Run master.py ledger-import first.")
	seen.refuse(list(numbers))	# also when there is nothing left to receipt
	outcome = {}	# filled by the locked write: which questions got a receipt and which had nothing to receipt
	append.ledger_append([dict(kind="q", id=n, event="handled", note=note) for n in numbers], outcome=outcome)
	if outcome.get("handled"):
		print("Answers handled: " + ", ".join(f"Q{n}" for n in outcome["handled"]))
	if outcome.get("already"):
		print("Already handled, unchanged" + (" (note not recorded)" if note else "") + ": " + ", ".join(f"Q{n}" for n in outcome["already"]))


def q_answer(n, text, date=None, atype=None, revision=None, decision=None, *, dashboard=False, track=True, closure=None, prompt=None, chosen=None, root=None, root_revision=None, said=None):
	"""Record an answer or a structured picture decision through the regular closing and task-release flow.
	CLOSURE "master" (q-done) or "author" (Close in the dashboard), with track=False, is stored as the event key `closure`: the explicit marker of
	a close without an answer."""
	with host.one_post():
		_q_answer(n, text, date, atype, revision, decision, dashboard=dashboard, track=track, closure=closure, prompt=prompt, chosen=chosen, root=root, root_revision=root_revision, said=said)
		if closure == "master":
			_print_held(n)


def _print_held(n):
	"""Say which tasks stay blocked because Q N was closed without an answer."""
	if places.ledger_mode():
		for prompt in merge.pending_members(chat.question_snapshot(only=int(n))[3], int(n)):
			print(f"{prompt} is still open. Answer it through Q{n}. Its tasks still wait.")
	for e in views.t_load()[1]:
		if re.search(r"\bQ%d\b[^;()]*closed without an answer" % int(n), e):
			t = entries.t_num(e)
			print("T%d stays blocked: Q%s was closed without an answer (after a yes of the author: `t-set %d --after none`)" % (t, n, t))


def _q_answer(n, text, date=None, atype=None, revision=None, decision=None, *, dashboard=False, track=True, closure=None, prompt=None, chosen=None, root=None, root_revision=None, said=None):
	"""q_answer inside its one-post scope."""
	if not text.strip():
		raise KitError("Answer cannot be empty")
	read = store._AnswerRead()
	if closure == "master" and places.ledger_mode():
		seen.refuse([n])	# also when the question left the open list with that message
	if not track and places.ledger_mode():	# a conversation, or a question the plain prompt has left behind, takes a close event
		thread = replay.question_threads(merge.near(read.events(), [n])).get(n)
		if thread and thread["turn"] != "closed" and (thread["chat"] or thread["turn"] != "author"):
			chat.chat_write("close", n, text, revision=thread["revision"] if revision is None else revision, closure=closure)
			return
	if root is not None:
		opn = replay.ledger_replay("q", [ev for ev in merge.near(read.events(), [n]) if not ev.get("_edge")])[0]
	elif places.ledger_mode():
		views.view_check("q")
		opn = replay.ledger_replay("q", merge.near(read.events(), [n]))[0]
	else:
		_, opn, _ = views.q_load(_read=read)
	e = append.q_find(n, opn)
	waiting = _waiting_tasks(read) if merge.may_wait(read.events(), [n]) else set()
	d = date or timefmt.format_local(fmt="%Y-%m-%d")
	answer = {"kind": "q", "id": n, "event": "answer", "date": d, "text": text, "answered_at": store.ts_now(),
	          "answer_type": atype or answer_type(text, host.up("q_default")(e))}
	if said is not None:	# typed in chat: SOURCE says so, RAW keeps the words where TEXT is the chosen option
		answer.update(source="chat", raw=said)
	author_chat = False
	blocked = []
	owner = None	# read before the save: afterwards the whole ledger would be read again for it
	if places.ledger_mode():
		evs = read.events()
		thread = replay.question_threads(merge.near(evs, [n])).get(n)
		author_chat = thread and thread["chat"]
		if author_chat:
			revision = thread["revision"] if revision is None else revision
		if closure and not track:
			answer["closure"] = closure
		if decision is not None:
			answer["decision"] = decision
		if revision is not None:
			answer["_revision"] = revision
		if track:
			if root is not None:
				answer.update(_root=root, _root_revision=root_revision)
			answer.update(answer_id=os.urandom(16).hex(), chosen=chosen, _prompt=prompt)
			answer["stays"] = True	# an answer leaves the question open, it waits for the master
		blocked = merge.wait_tasks(evs, n) if track and (decision or {}).get("action") != "redo" else []
		ends = [{"kind": "t", "id": t, "event": "wait", "action": "end", "reason": "question", "q": n, "date": d} for t in blocked]
		owner = store.project_ids(evs).get(("q", str(n)))
		append.ledger_append([answer, *ends], dashboard_answer=dashboard, _read=read)
	print(f"Q{n} answered {d}" + (" and is waiting for master" if author_chat or answer.get("stays") else " and moved to Answered"))
	_print_freed(waiting, read)
	if track and (dashboard or answer.get("answer_id")):
		_notice_answer(n, text, answer, decision, dashboard, owner)
	host.settled()
	views._write_views(("t", "q") if blocked else ("q",), _read=read)	# 10.2.0: the tasks this question blocked stop waiting
	host.up("plugin_event")("q_answer", id=n, title=entries.q_title(e), date=d, text=text, **chat._qt_paths(views.list_path("q", n)))


def _notice_answer(n, text, answer, decision, dashboard, project=None):
	"""Post saved author input, for PROJECT when the caller knows it, without relying on a particular master fence."""
	project = project or store.project_ids(store.ledger_events(False)).get(("q", str(n)))
	notice = (f"Picture review for Q{n}: {decision['action']}. See master.py q-show {n}." if decision
	          else f"Answer for Q{n}: " + " ".join(text.split())[:200] + f". See master.py q-show {n}.")
	try:
		host.up("post")("dashboard" if dashboard else "question-answer", notice, quiet=True, project_id=project, answer_id=answer.get("answer_id"))
	except (OSError, KitError) as ex:
		print(f"Q{n} saved. Inbox unavailable: {ex}", file=sys.stderr)


def q_review(n, action, option=None, note="", revision=None, *, dashboard=False, root=None, root_revision=None, prompt=None, said=None):
	"""Validate an approval decision and save a readable answer with the choice and note."""
	opened, _, _, threads = chat.question_snapshot()
	if root is not None:
		opened = replay.ledger_replay("q", [ev for ev in store.ledger_events(False) if not ev.get("_edge")])[0]
	block = append.q_find(n, opened)
	options = append.approval_options(block)
	if not options:
		raise KitError(f"Q{n} has no approval options.")
	if not isinstance(note, str) or len(note) > 4000 or "\0" in note:
		raise KitError("A review note can have up to 4000 characters.")
	note = note.strip()
	decision = {"action": action, "note": note}
	if action == "approve" and entries.q_field(block, "All pictures") == "yes":
		if option is not None:
			raise KitError("Approve all pictures together without a letter.")
		available = {row.get("option") for row, _ in history.q_picture_entries(block) if row["available"]}
		if not options.keys() <= available:
			raise KitError("A picture is unavailable.")
		names = [os.path.basename(path) for path in options.values()]
		text = "Approved all pictures (" + ", ".join(names) + ")"
		decision["pictures"] = names
	elif action == "approve" and isinstance(option, str) and option in options:
		if not any(row.get("option") == option and row["available"] for row, _ in history.q_picture_entries(block)):
			raise KitError(f"Picture {option} is unavailable.")
		name = os.path.basename(options[option])
		text = f"Approved {option} ({name})"
		decision.update(option=option, picture=name)
	elif action == "redo" and option is None and note:
		text = "Redo requested"
	else:
		raise KitError("Approve a picture by letter or request a redo with a note.")
	if note:
		text += "\n" + note
	q_answer(n, text, revision=threads[n]["revision"] if revision is None else revision, decision=decision, dashboard=dashboard,
	         root=root, root_revision=root_revision, prompt=prompt, said=said)


def _waiting_tasks(read=None):
	"""Return the numbers of the open tasks that are BLOCKED by t-block now."""
	return {entries.t_num(e) for e in views.t_load(_read=read)[1] if replay.wait_reason(e)}


def _print_freed(before, read=None):
	"""Print which of the tasks BEFORE (numbers that were BLOCKED by t-block) are free now."""
	free = sorted(entries.t_num(e) for e in views.t_load(_read=read)[1] if entries.t_num(e) in before and not replay.is_held(e)) if before else []
	if free:
		print("no longer blocked: " + ", ".join(f"T{n}" for n in free))

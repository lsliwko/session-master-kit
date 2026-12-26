"""Question conversations: replies, bookmarks, read receipts, pictures of follow-ups, snapshots."""
import json
import re
import sys
from smk.base.errors import KitError
from smk.ledger import items
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import replay
from smk.ledger import views
from smk.ledger import archive
from smk.ledger import append
from smk.ledger import outcomes

TITLE_MAX = 120


def reply_hint(n, thread, threads=None):
	"""Keep message and project text out of hook commands, including when the master must choose a project."""
	choose = " --project NAME" if thread["project"] == entries.PROJECT_UNDECIDED else ""
	topic = ""
	if not thread.get("topic"):
		known = host.submod("question_topics").hint(threads or {}, thread)
		topic = (' No topic: q-topic %d "LABEL" sets one; REUSE one of %s.' % (n, known) if known
		         else ' No topic: master.py q-topic lists them, q-topic N "LABEL" sets one.')
	return (f"Author question Q{n} (revision {thread['revision']}): read master.py q-show {n}, "
	        f'reply with python3 -I {host.up("KIT_REL")}/master.py q-reply {n}{choose} "response"{topic}')


def pending_questions():
	"""Pending master turns survive inbox acknowledgement and a change of master."""
	events = store.ledger_events(False)
	hints = []
	threads = replay.question_threads(events)
	for n, thread in threads.items():
		if thread["turn"] != "master":
			continue
		latest = next((m["text"] for m in reversed(thread["messages"]) if m["side"] == "author"), "")
		preview = " ".join(latest.split())
		if len(preview) > 400:
			preview = preview[:397] + "..."
		hints.append(reply_hint(n, thread, threads) + f" — author: {preview}")
	return hints + host.message_reminders(events)


def chat_write(action, n=None, text="", project=None, revision=None, topic=None, *, ask=False, default=None, pictures=(), closure=None, bookmark=False):
	"""Write a message, close or change a project or topic. Notify the master of conversation and project updates.
	CLOSURE "master" marks a close written by q-done (stored as the event key `closure`)."""
	if not places.ledger_mode():
		raise KitError("Conversations need the ledger. Run master.py ledger-import first.")
	ev = {"kind": "q", "event": action, "id": n}
	if action not in ("close", "set"):
		if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\0" in text:
			raise KitError("A message needs 1 to 4000 characters.")
		ev["text"] = text
	elif action == "close" and text:
		ev["text"] = text
	if closure and action == "close":
		ev["closure"] = closure
	if ask:
		ev["ask"] = True
		replay._set_prompt_default(ev, default)
	if pictures and action in ("reply", "followup"):
		ev["pictures"] = _event_pictures(n, pictures)
	if revision is not None:
		ev["_revision"] = revision
	if topic is not None:
		ev["topic"] = host.submod("question_topics").topic_arg(topic)
	if action == "ask":
		ev.update(entries._named_home_owner(project))
		ev.update(title=text.strip().splitlines()[0][:90], project=entries.dashboard_task_project() if project is None else _project_arg(project))
		n = append.ledger_append([ev], new_kind="q", bookmark_new=bookmark)
		ev["id"] = n
	else:
		if (action == "set" and topic is None) or (action == "reply" and project is not None):
			ev["project"] = _project_arg(project)
		append.ledger_append([ev])
	_item_event_saved(ev)
	if topic is not None and action == "set":	# linked tasks may have taken the new topic
		views.write_view("t")
	if action in ("ask", "followup") or (action == "set" and "project" in ev):
		try:
			if action == "set":
				notice = f"Q{n} project changed to {ev['project']} in the dashboard."
				if ev["project"] == entries.PROJECT_UNDECIDED:
					notice += f" Choose a project with master.py q-reply {n} --project NAME."
			else:
				threads = replay.question_threads(store.ledger_events(False))
				turn = threads[n]
				notice = reply_hint(n, turn, threads) + f" (project: {turn['project']})"
			host.up("post")("dashboard", notice, quiet=True, project_id=store.project_ids(store.ledger_events(False)).get(("q", str(n))))
		except OSError as ex:
			print(f"Q{n} saved. Inbox unavailable: {ex}", file=sys.stderr)
	print(f"Q{n} saved")
	if action == "reply" and not ask:
		tail = re.split(r"\n[ \t]*\n", ev["text"].rstrip())[-1]
		options = host.up("q_options")(tail)
		if "a" in options and "b" in options and re.search(r"\([b-e]\)\s*\S", tail.splitlines()[-1]):
			print(f"Hint: use q-reply {n} --ask to request a decision, or q-reopen {n} to ask with this reply.")
	return n


def question_bookmarks(events, kind="q"):
	"""Replay bookmark flags independently of the conversation turns."""
	bookmarked = set()
	for ev in events:
		if ev["kind"] == kind and ev["event"] == "bookmark" and str(ev["id"]).isdigit():
			if ev.get("bookmarked") is True:
				bookmarked.add(int(ev["id"]))
			else:
				bookmarked.discard(int(ev["id"]))
	return bookmarked


def task_bookmarks(events):
	"""Numbers of the bookmarked tasks."""
	return question_bookmarks(events, "t")


def set_question_bookmark(n, bookmarked, kind="q"):
	"""Set the durable bookmark without changing the revision, views or master inbox."""
	if not places.ledger_mode():
		raise KitError("Bookmarks need the ledger. Run master.py ledger-import first.")
	if type(bookmarked) is not bool:
		raise KitError("Bookmarked must be true or false.")
	append.ledger_append([{"kind": kind, "id": n, "event": "bookmark", "bookmarked": bookmarked}])


def set_task_bookmark(n, bookmarked):
	"""Set the durable bookmark of a task."""
	set_question_bookmark(n, bookmarked, "t")


def set_question_title(n, title, revision):
	"""Rename question N in any turn through one revision-guarded event; the number, messages, turn and read receipt stay as they are."""
	if not places.ledger_mode():
		raise KitError("Titles need the ledger. Run master.py ledger-import first.")
	title = title.strip() if isinstance(title, str) else ""
	if not 1 <= len(title) <= TITLE_MAX or any(not ch.isprintable() for ch in title):
		raise KitError(f"A title needs 1 to {TITLE_MAX} printable characters on one line.")
	ev = {"kind": "q", "id": n, "event": "set", "title": title, "_revision": revision}
	append.ledger_append([ev])
	_item_event_saved(ev)
	print(f"Q{n} saved")


def set_question_read(n, read, revision=None):
	"""Mark the displayed master message revision as read, or clear its receipt."""
	if not places.ledger_mode():
		raise KitError("Read receipts need the ledger. Run master.py ledger-import first.")
	if type(read) is not bool:
		raise KitError("Read must be true or false.")
	if revision is None:
		thread = question_snapshot(archive_ids=(n,))[3].get(n)
		if not thread:
			raise KitError(f"Q{n} not found")
		revision = thread["revision"]
	append.ledger_append([{"kind": "q", "id": n, "event": "read", "_read": read, "_revision": revision}])


def _item_event_saved(ev):
	"""Regenerate the item's view, notify plugins and bring the outcome file of a task along after an item event was appended."""
	kind, n, event = ev["kind"], ev["id"], ev["event"]
	views.write_view(kind)
	host.up("plugin_event")("ledger_event", kind=kind, id=n, type=event, fields=json.dumps({k: v for k, v in ev.items() if k not in ("kind", "id", "event")}),
	             **_qt_paths(views.list_path(kind, n), "tasks_path" if kind == "t" else "questions_path"))
	if kind == "t" and "project" in ev:
		outcomes.moved(n)


def _project_arg(value):
	"""Return the validated project label for VALUE (default label when empty); exit 2 with usage when it is invalid."""
	try:
		return entries.task_project(value)
	except ValueError as ex:
		raise KitError(f"usage: {ex}", code=2)


def question_snapshot(archive_ids=(), include_bookmarked_archives=False, include_exports=False, only=None):
	"""Read conversation blocks and turns, optionally including requested or bookmarked archives. ONLY = one question number: read
	just that conversation, from its own records."""
	events = store.ledger_events() if only is None else items.events(["Q%d" % only])
	author = {}
	threads = replay.question_threads(events)
	opened, answered = replay.ledger_replay("q", events, author=author, threads=threads)
	bookmarks = question_bookmarks(events)
	receipts = {int(ev["id"]): ev.get("master_revision") for ev in events
	            if ev["kind"] == "q" and ev["event"] == "read" and str(ev["id"]).isdigit()}
	wanted = set(archive_ids) | (bookmarks if include_bookmarked_archives else set())
	archived = archive.archived_questions(wanted - threads.keys(), threads)
	answered.extend(archived.values())
	for n in archived:
		threads[n]["archived"] = True
	exports = {}
	if include_exports:	# the file of a topic is named after its lowest question, so ONLY needs the labels of all of them
		exports = host.submod("question_topics").statuses(threads, items.question_labels() if only is not None else None)
	for n, thread in threads.items():
		if n in exports:
			thread["decision_export"] = exports[n]
		thread["bookmarked"] = n in bookmarks
		thread["read"] = receipts.get(n) == thread["master_revision"] if "master_revision" in thread else None
		handled = [m["handled"] for m in thread["messages"] if "handled" in m and not m.get("reopened")]
		# Conversation follow-ups have no answer ID. They wait for a reply independently of earlier receipts.
		if thread["turn"] == "master" and len(thread["messages"]) > 1 and "handled" not in thread["messages"][-1]:
			handled.append(False)
		thread["answer_handled"] = all(handled) if handled else None
		# The user wrote in this conversation; a close by the master is no message of the user.
		thread["author_wrote"] = any(m["side"] == "author" and "closure" not in m for m in thread["messages"])
		thread["exchange_count"] = sum(m["side"] == thread["starter"] and not m.get("superseded")
		                               for m in thread["messages"])
	return opened, answered, author, threads


def _validate_pictures(pictures, project):
	"""Report attachment errors before any question is written."""
	try:
		root = host.up("PROJECTS").folder(project) if host.up("PROJECTS") else host.up("PROJECT")
		return host.submod("question_pictures").validate(root, pictures)
	except ValueError as ex:
		raise KitError(str(ex))


def _event_pictures(n, pictures):
	"""Validate the pictures named by a follow-up message of question N before anything is written."""
	if not pictures:
		return []
	return _validate_pictures(pictures, store.project_ids(store.ledger_events(False)).get(("q", str(n)), "home"))


def q_asked_dates(e):
	"""Return (first asked, last asked) dates of the question entry E, or ('?', '?')."""
	m = re.match(r"(\S+) \(last: (\S+)\)", entries.q_field(e, "Asked"))
	return (m.group(1), m.group(2)) if m else ("?", "?")


def _qt_paths(view, key="questions_path"):
	"""10.1.0 payload paths of a question/task event: the view file and, in ledger mode, the ledger."""
	out = {key: view}
	try:
		if places.ledger_mode():
			out["ledger_path"] = places.ledger_path()
	except Exception:
		pass
	return out

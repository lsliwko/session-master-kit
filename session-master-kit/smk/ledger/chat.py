"""Question conversations: replies, bookmarks, read receipts, pictures of follow-ups, snapshots."""
import json
import operator
import re
import sys
from smk.ledger import access
from smk.base import reuse
from smk.base.errors import KitError
from smk.ledger import items
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import item_facts
from smk.ledger import replay
from smk.ledger import views
from smk.ledger import archive
from smk.ledger import append
from smk.ledger import outcomes
from smk.ledger import merge

TITLE_MAX = 120


def reply_hint(n, thread, threads=None):
	"""Keep message and project text out of hook commands, including when the master must choose a project."""
	choose = " --project NAME" if thread["project"] == entries.PROJECT_UNDECIDED else ""
	topic = ""
	if not thread.get("topic"):
		from smk.ledger import question_topics
		known = access.for_host(question_topics, host).hint(threads or {}, thread)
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


def chat_write(action, n=None, text="", project=None, revision=None, topic=None, *, ask=False, default=None, pictures=(), closure=None, bookmark=False, no_answer=False, also=()):
	"""Write a message, close or change a project or topic. Notify the master of conversation and project updates. ALSO: further events of
	question N for the same write.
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
	if action == "close":
		ev["closure"] = closure or "author"
	if no_answer:
		ev["no_answer"] = True
	if ask:
		ev["ask"] = True
		replay._set_prompt_default(ev, default)
	if pictures and action in ("reply", "followup"):
		ev["pictures"] = _event_pictures(n, pictures)
	if revision is not None:
		ev["_revision"] = revision
	if topic is not None:
		from smk.ledger import question_topics
		ev["topic"] = access.for_host(question_topics, host).topic_arg(topic)
	if action == "ask":
		ev.update(entries._named_home_owner(project))
		ev.update(title=text.strip().splitlines()[0][:90], project=entries.dashboard_task_project() if project is None else _project_arg(project))
		n = append.ledger_append([ev], new_kind="q", bookmark_new=bookmark)
		ev["id"] = n
	else:
		if (action == "set" and topic is None) or (action == "reply" and project is not None):
			ev["project"] = _project_arg(project)
		append.ledger_append([ev, *also])
	if action in ("ask", "followup") or (action == "set" and "project" in ev):
		try:
			if action == "set":
				notice = f"Q{n} project changed to {ev['project']} in the dashboard."
				if ev["project"] == entries.PROJECT_UNDECIDED:
					notice += f" Choose a project with master.py q-reply {n} --project NAME."
			else:
				threads = replay.question_threads(items.events(["Q%d" % q for q in merge.component(n)]))
				turn = threads[n]
				if not turn.get("topic"):	# the hint names the topics of the others
					threads = replay.question_threads(store.ledger_events(False))
				notice = reply_hint(n, turn, threads) + f" (project: {turn['project']})"
			host.up("post")("dashboard", notice, quiet=True, project_id=store.project_ids(items.events(["Q%d" % n])).get(("q", str(n))))
		except (OSError, KitError) as ex:
			print(f"Q{n} saved. Inbox unavailable: {ex}", file=sys.stderr)
	print(f"Q{n} saved")
	host.settled()
	_item_event_saved(ev)
	if topic is not None and action == "set":	# linked tasks may have taken the new topic
		views.write_view("t")
	if action == "reply" and not ask:
		tail = re.split(r"\n[ \t]*\n", ev["text"].rstrip())[-1]
		options = host.up("q_options")(tail)
		if "a" in options and "b" in options and re.search(r"\([b-e]\)\s*\S", tail.splitlines()[-1]):
			print(f"Hint: use q-reply {n} --ask to request a decision, or q-reopen {n} to ask with this reply.")
	return n


def question_bookmarks(events, kind="q"):
	"""Replay bookmark flags independently of the conversation turns. The bookmark of a merged question is one of the question it
	was merged into."""
	bookmarked, links = set(), {}
	cancelled = {e["merge"] for e in events if e.get("kind") == "q" and e.get("event") == "unmerge"}
	for ev in events:
		if ev["kind"] != kind or not str(ev["id"]).isdigit():
			continue
		n = int(ev["id"])
		if kind == "q" and ev["event"] == "merge":
			if ev.get("_edge") in cancelled:
				continue
			merge.link(links, n, int(ev["into"]))
			if n in bookmarked:
				bookmarked.remove(n)
				bookmarked.add(merge.root(links, n))
		elif ev["event"] == "bookmark":
			if ev.get("bookmarked") is True:
				bookmarked.add(merge.root(links, n))
			else:
				bookmarked.discard(merge.root(links, n))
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
	print(f"Q{n} saved")
	host.settled()
	_item_event_saved(ev)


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
	events = store.ledger_events() if only is None else items.events(["Q%d" % q for q in merge.component(only)])
	opened, answered, author, threads = (_kept_questions if only is None and reuse.active() else _replayed)(events)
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
		from smk.ledger import question_topics
		exports = access.for_host(question_topics, host).statuses(threads, items.question_labels() if only is not None else None)
	for n, thread in threads.items():
		if n in exports:
			thread["decision_export"] = exports[n]
		thread["bookmarked"] = n in bookmarks
		thread["read"] = receipts.get(n) == thread["master_revision"] if "master_revision" in thread else None
		if "merged_into" in thread and not thread.get("merge"):	# historical transfer
			thread["read"] = None
		handled = [m["handled"] for m in thread["messages"] if "handled" in m and not m.get("reopened")]
		# Conversation follow-ups have no answer ID. They wait for a reply independently of earlier receipts.
		# A merge closes the question, its unanswered follow-up waits on until the master writes in the question it went into;
		# the result of a finished task is not written by the master.
		merged = thread.get("merge") and thread.get("local_turn") == "master"
		if thread["turn"] == "master" or merged or thread.get("closure") == "author":
			turns = item_facts.turns(thread)
			last = turns[-1]
			if len(turns) > 1 and last["side"] == "author" and "handled" not in last and not last.get("closure"):
				if not thread.get("replied"):
					handled.append(False)
		thread["answer_handled"] = all(handled) if handled and ("merged_into" not in thread or thread.get("merge")) else None
		# The user wrote in this conversation; a close by the master is no message of the user.
		thread["author_wrote"] = any(m["side"] == "author" and "closure" not in m for m in thread["messages"])
		thread["exchange_count"] = sum(m["side"] == thread["starter"] and not m.get("superseded") and not m.get("copied")
		                               for m in item_facts.turns(thread))
	return opened, answered, author, threads


def _replayed(events, closings=None):
	"""(open blocks, answered blocks, author conversations, threads) of the replay of EVENTS."""
	author, threads = {}, replay.question_threads(events)
	return *replay._replay("q", events, author=author, threads=threads, closings=closings), author, threads


_CONVERSATIONS = {}	# ledger path -> {lowest number: (events, their replay)} of the last read by the dashboard


def _kept_questions(events):
	"""_replayed(EVENTS) for a long-running reader: a conversation, with those merged with it, is replayed again only when one of its
	events is another object. The orders that go across conversations are taken from the places of the events now."""
	own, place, group = {}, {}, {}

	def lowest(n):
		"""The lowest number of the conversations tied to N."""
		while group.get(n, n) != n:
			n = group[n]
		return n

	for at, ev in enumerate(events):
		if ev["kind"] != "q" or ev["event"] == "watermark" or not str(ev["id"]).isdigit():
			continue
		n = int(ev["id"])
		own.setdefault(n, []).append(ev)
		place[id(ev)] = at
		if ev["event"] == "merge":
			low, high = sorted((lowest(n), lowest(int(ev["into"]))))
			group[high] = low
	parts = {}
	for n, evs in own.items():
		parts.setdefault(lowest(n), []).extend(evs)
	path = places.ledger_path()
	kept, new = _CONVERSATIONS.get(path, {}), {}
	opened, closed, author, threads = [], [], {}, {}
	for first, evs in parts.items():
		if group:
			evs.sort(key=lambda ev: place[id(ev)])
		hit = kept.get(first)
		if not hit or len(hit[0]) != len(evs) or not all(map(operator.is_, hit[0], evs)):
			closings = {}
			hit = evs, _replayed(evs, closings), closings
		new[first] = hit
		(opn, answered, wrote, found), closings = hit[1:]
		opened += opn
		for block in answered:
			n = replay.q_num(block)	# one that a merge closed comes last
			closed.append(((0, place[id(closings[n])]) if closings[n] else (1, place[id(own[n][0])]), block))
		author.update(wrote)
		for n, thread in found.items():
			threads[n] = dict(thread, **({"reply_order": place[id(evs[thread["reply_order"]])]} if "reply_order" in thread else {}))
	_CONVERSATIONS[path] = new
	return sorted(opened, key=replay.q_num), [block for _, block in sorted(closed, key=operator.itemgetter(0))], author, threads


def picture_root(project):
	"""Resolve attachments only within the question's registered project."""
	projects = host.up("PROJECTS")
	if projects and project not in projects.rows:
		raise KitError("Unknown picture project: " + str(project))
	return projects.folder(project) if projects else host.up("PROJECT")


def _validate_pictures(pictures, project):
	"""Report attachment errors before any question is written."""
	try:
		root = picture_root(project)
		from smk.ledger import question_pictures
		return access.for_host(question_pictures, host).validate(root, pictures)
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

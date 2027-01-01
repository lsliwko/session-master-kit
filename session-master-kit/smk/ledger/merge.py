"""Merged and split questions. A merge is one stored event on the merged question (`into`); nothing is copied or deleted, and it
can be undone by cancelling that exact edge. A split copies the conversation into the new question's first event and notes the new number on the old one."""
import re
import sys
from contextvars import ContextVar

from smk.base import choices
from smk.base.errors import KitError
from smk.base import timefmt
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries

# Writes which change a conversation: a merged question takes none of them. Read receipts, bookmarks, handling receipts of an earlier
# answer and the last line of a running script stay possible.
CLOSED_TO = ("add", "ask", "reply", "followup", "answer", "reopen", "close", "superseded", "edit", "set", "picture", "asked",
             "continuous", "notice", "script", "split", "merge")
_INDEX = {}	# ledger path -> (state, links) of the last restore


def direct(events):
	"""{merged question: the question it was merged into}, in the order of the merges. A record which would close a circle or merge
	a question twice is not followed."""
	links = {}
	cancelled = {e["merge"] for e in events if e.get("kind") == "q" and e.get("event") == "unmerge"}
	for ev in events:
		if ev.get("event") == "merge" and ev.get("kind") == "q" and ev.get("_edge") not in cancelled:
			link(links, int(ev["id"]), int(ev["into"]))
	return links


def link(links, source, into):
	if source not in links and root(links, into) != source:
		links[source] = into


def root(links, n):
	"""The question in which N is read and written now: N itself when it is not merged."""
	while n in links:
		n = links[n]
	return n


def members(links, n):
	"""The questions merged into N, directly or through another, in the order of the merges."""
	return [source for source in links if root(links, source) == n]


def stored():
	"""The links of the ledger as it is now, read from the merge records alone."""
	from smk.ledger import revisions
	path = places.ledger_path()
	state = revisions.load(path)
	hit = _INDEX.get(path)
	if hit is None or hit[0] is not state:
		hit = _INDEX[path] = (state, recorded(state.values))
	return hit[1]


def recorded(values):
	"""The links of the merge records among the ledger values VALUES."""
	cancelled = {v["merge"] for k, v in values.items() if "/unmerge/" in k and re.match(r"Q\d+/unmerge/", k)}
	found = [(value.get("order", [0, 0]), int(match[1]), int(value["into"]))
	         for key, value in values.items() if "/merge/" in key for match in [re.match(r"Q(\d+)/merge/", key)] if match and key not in cancelled]
	links = {}
	for _, source, into in sorted(found):
		link(links, source, into)
	return links


def component(n):
	"""N and every question whose records are needed to show it: what was merged with it, in either direction."""
	links = stored()
	top = root(links, n)
	return [n] if not links else sorted({n, top, *members(links, top)})


def gone(n, into):
	"""The message for a command on the merged number N."""
	return f"Q{n} was merged into Q{into}: write there (master.py q-show {into})."


def pending_members(threads, n):
	"""Members whose prompts are still open independently of the root."""
	for other in threads.get(n, {}).get("merged", ()):
		member = threads.get(other, {})
		if member.get("merge") and member.get("local_turn") == "author":
			yield member.get("prompt") or f"Q{other}"


def refuse(n):
	"""Refuse a command on a merged number before it reports anything else about it."""
	links = stored() if places.ledger_mode() else {}
	if n in links:
		raise KitError(gone(n, root(links, n)))


def project_of(thread):
	"""The project a question belongs to, None while it has none."""
	label = thread.get("project")
	if label == entries.PROJECT_UNDECIDED:
		return None
	if host.up("PROJECTS"):
		return thread.get("project_id", "home")
	names = entries.project_names()
	return names.read(label, thread.get("project_id")) if names else label or entries.task_project(None)


def refusal(links, threads, open_n, other):
	"""Why question OTHER cannot be merged into question OPEN_N, "" when it can."""
	if open_n == other:
		return f"Q{open_n} cannot be merged into itself."
	for n in (open_n, other):
		if n not in threads:
			return f"Q{n} is not found in the current ledger (archived questions cannot be merged)."
		if n in links:
			return gone(n, root(links, n))
	first, second = project_of(threads[open_n]), project_of(threads[other])
	if first is not None and second is not None and first != second:
		return f"Q{other} and Q{open_n} belong to different projects: questions are merged only inside one project."
	return ""


def check_write(evs, old):
	"""Under the ledger lock: validate merges and splits, and keep writes off merged questions."""
	from smk.ledger import replay
	links = direct(old)
	threads = None
	for ev in evs:
		if ev.get("imported"):
			continue
		if ev["kind"] == "t" and ev.get("on") and links:
			for ref in ev["on"]:
				if ref.startswith("Q") and ref[1:].isdigit() and int(ref[1:]) in links:
					raise KitError(gone(int(ref[1:]), root(links, int(ref[1:]))))
		if ev["kind"] != "q" or ev.get("id") is None:
			continue
		n, action = int(ev["id"]), ev["event"]
		if action == "unmerge":
			active = {x["_edge"]: x for x in old if x.get("_edge")}
			edge = active.get(ev["merge"])
			if not edge or edge["id"] != n or any(x.get("merge") == ev["merge"] for x in old):
				raise KitError("No such active merge edge")
			ev["_target"] = root(links, n)
		if ev.get("_root"):
			if n not in links or root(links, n) != ev["_root"] or action != "answer":
				raise KitError("Question membership changed")
			threads = replay.question_threads(old)
			if not threads[n].get("merge") or "_revision" not in ev or not ev.get("_prompt"):
				raise KitError("Answer a current merged prompt with both revisions")
			if threads[ev["_root"]]["revision"] != ev.pop("_root_revision", None):
				raise KitError("Question root changed")
			continue
		if n in links and action in CLOSED_TO and not ev.get("topic_merge"):
			raise KitError(gone(n, root(links, n)))
		if ("project" in ev or "project_id" in ev) and action in ("set", "edit", "reply") and n in links.values():
			threads = replay.question_threads(old) if threads is None else threads
			current = threads[n]
			changed = dict(current, **ev)
			if host.up("PROJECTS") and "project" in ev and "project_id" not in ev:
				changed["project_id"] = entries.label_key(ev["project"])
			if project_of(changed) != project_of(current) or changed.get("project_id", "home") != current.get("project_id", "home"):
				raise KitError(f"Q{n} has merged questions. Undo the merges before changing its project.")
		if action not in ("merge", "split", "unmerge"):
			continue
		threads = replay.question_threads(old) if threads is None else threads
		why = refusal(links, threads, ev["into"], n) if action == "merge" else "" if n in threads else f"Q{n} not found"
		if why:
			raise KitError(why)
		if action == "merge":
			target = threads[ev["into"]]
			_check_waits(ev, old, links, target)
			if threads[n]["turn"] == "author" and target["turn"] == "closed":
				raise KitError("Reopen the destination before merging an open prompt")
		for number, seen in ev.pop("_revisions", {}).items():
			if threads[int(number)]["revision"] != seen:
				raise KitError(f"Q{number} changed. Read its latest messages (master.py q-show {number}), then try again.")


def _check_waits(ev, events, links, target):
	"""Require an active destination while task waits stay with their original questions."""
	other, open_n = int(ev["id"]), ev["into"]
	tasks = wait_tasks(events, other)
	if (target["turn"] == "closed" or target["turn"] == "answered" and target.get("info")) and (tasks or _waited_for(events, {other, *members(links, other)})):
		raise KitError(f"Tasks wait for Q{other} and Q{open_n} is closed: reopen Q{open_n} first, or merge Q{open_n} into Q{other}.")


def _asks_choice(events, n, thread):
	"""True when the open question N asks the author for something: it was never answered, or the message which asked last offers
	a choice. A later message which only reports (q-write into an answered question reopens it) asks nothing."""
	last = None
	for ev in events:
		if ev.get("kind") == "q" and str(ev.get("id")) == str(n) and (ev["event"] in ("add", "reopen") or ev.get("ask")):
			last = ev
	if not thread["author_wrote"] or thread["approval"] or last is None or last.get("ask") or last.get("default") or not last.get("text"):
		return True
	if "proposed_answers" in last:
		return bool(last.get("proposed_answers"))
	return bool(choices.BUTTON.search(re.split(r"\n[ \t]*\n", last["text"].rstrip())[-1]))


def waiting_choice(thread, asks):
	"""What of a merged question still asks for somebody: "" when nothing does. ASKS: it is open and asks a choice."""
	if thread["turn"] == "author" and asks:
		return "still asks the author for a choice. Answer its own prompt or repeat it in"
	if thread["turn"] == "master" or thread.get("answer_handled") is False:
		return "has a message of the author which is not dealt with: act on it in"
	return ""


def merge(open_n, other, revisions=None, *, dashboard=False):
	"""Merge question OTHER into question OPEN_N. REVISIONS {number: revision}: what the caller was shown (default: OTHER as read here)."""
	from smk.ledger import append, chat, replay, seen, views
	if not places.ledger_mode():
		raise KitError("Merging needs the ledger. Run master.py ledger-import first.")
	seen.refuse([other])	# the master does not put away a message it was not shown
	events = store.ledger_events(False)
	opened, _, _, threads = chat.question_snapshot()
	why = refusal(direct(events), threads, open_n, other)
	if why:
		raise KitError(why)
	target, source = threads[open_n], threads[other]
	asks = any(replay.q_num(block) == other for block in opened) and _asks_choice(events, other, source)
	pending = waiting_choice(source, asks)
	changes = [{"kind": "q", "id": other, "event": "merge", "into": open_n, "date": timefmt.format_local(fmt="%Y-%m-%d"),
	            "_revisions": dict(revisions or {other: source["revision"], open_n: target["revision"]})}]
	for n, mine, theirs in ((open_n, target, source), (other, source, target)):
		if project_of(mine) is None and project_of(theirs) is not None:	# one without a project takes that of the other
			changes.append({"kind": "q", "id": n, "event": "set", "project": theirs.get("project") or entries.task_project(None)})
	append.ledger_append(changes)
	views._write_views(("t", "q"))
	note = f"Q{other} was merged into Q{open_n}."
	if pending:
		note += f" Q{other} {pending} Q{open_n} (master.py q-show {other})."
	try:
		host.up("post")("dashboard" if dashboard else "question-merge", note, quiet=True,
		                project_id=store.project_ids(store.ledger_events(False)).get(("q", str(open_n))))
	except OSError as ex:
		print(f"Q{other} saved. Inbox unavailable: {ex}", file=sys.stderr)
	print(note)


def undo(edge):
	"""Cancel one active edge, leaving its descendants and original turns intact."""
	from smk.ledger import append, chat, views
	match = re.fullmatch(r"Q([1-9]\d*)/merge/[1-9]\d*\.\d+", edge)
	if not match:
		raise KitError("Expected Qn/merge/N.i")
	n = int(match[1])
	threads = chat.question_snapshot()[3]
	if n not in threads or "merged_into" not in threads[n]:
		raise KitError("No such active merge")
	top = threads[n]["merged_into"]
	append.ledger_append([dict(kind="q", id=n, event="unmerge", merge=edge,
	                           _revisions={k: threads[k]["revision"] for k in (n, top)})])
	views._write_views(("t", "q"))


def wait_tasks(events, n):
	"""The tasks with a wait record on question N which has not ended (q-add --blocks, or moved here by a merge)."""
	last = {}
	for ev in events:
		if ev.get("kind") == "t" and ev.get("event") == "wait" and ev.get("q") == n:
			last[ev["id"]] = ev.get("action")
	return [t for t, action in last.items() if action == "start"]


def _tied(events, numbers):
	"""The questions NUMBERS with all which a merge, also one taken back, or a successor ties to them."""
	tied = [{int(ev["id"]), int(ev[field])} for ev in events for event, field in (("merge", "into"), ("superseded", "by"))
	        if ev["event"] == event and ev["kind"] == "q" and str(ev.get(field)).isdigit()]
	group = set(map(int, numbers))
	while more := [pair for pair in tied if pair & group and not pair <= group]:
		group.update(*more)
	return group


def near(events, numbers):
	"""The question events among EVENTS which the conversations and blocks of the questions NUMBERS are made of."""
	group = {str(n) for n in _tied(events, numbers)}
	return [ev for ev in events if ev["kind"] == "q" and str(ev["id"]) in group]


def may_wait(events, numbers):
	"""True when a task ever waited for one of the questions NUMBERS, or for one which a merge or a successor ties to it."""
	refs = {f"Q{n}" for n in _tied(events, numbers)}
	return any(ev["kind"] == "t" and refs.intersection(map(str, ev.get("on") or ())) for ev in events)


def _waited_for(events, numbers):
	"""True when an open task waits for one of the questions NUMBERS."""
	from smk.ledger import replay
	waits = {}
	replay.ledger_replay("t", events, waits)
	refs = {f"Q{n}" for n in numbers}
	return any(refs.intersection(on) for on, _, _ in waits.values())


TITLE_LINE = 90


def split(n, text, title=None, revision=None, *, author=False, project=None):
	"""A new question with the conversation of question N up to now and TEXT as its newest message; N stays as it is. AUTHOR: the
	text is the author's and waits for the master; else it is a question of the master."""
	from smk.ledger import append, chat, replay, views
	if not places.ledger_mode():
		raise KitError("Splitting needs the ledger. Run master.py ledger-import first.")
	refuse(n)
	if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\0" in text:
		raise KitError("A message needs 1 to 4000 characters.")
	title = (title or "").strip() or text.strip().splitlines()[0][:TITLE_LINE]
	if len(title) > chat.TITLE_MAX or any(not ch.isprintable() for ch in title):
		raise KitError(f"A title needs 1 to {chat.TITLE_MAX} printable characters on one line.")
	threads = chat.question_snapshot()[3]
	thread = threads.get(n)
	if not thread:
		raise KitError(f"Q{n} is not found in the current ledger (archived questions cannot be split).")
	history = [{"side": m["side"], "time": m["time"], "text": m["text"] + "".join(
	               "\n(" + a["id"] + ") " + a["text"] for a in m.get("proposed_answers", [])), "from": m.get("from", n)}
	           for m in thread["messages"] if not m.get("notice")]
	first = {"kind": "q", "id": None, "event": "ask" if author else "add", "title": title, "text": text,
	         "project": thread.get("project") or entries.task_project(None), "topic": thread.get("topic", ""),
	         "history": history, "split_from": n}
	if host.up("PROJECTS"):
		first["project_id"] = thread.get("project_id", "home")
	if not author:
		first.update(asked=timefmt.format_local(fmt="%Y-%m-%d"), board="-", where="-")
	link = {"kind": "q", "id": n, "event": "split", "new": None}
	link["_revisions"] = {n: thread["revision"] if revision is None else revision}
	new = append.ledger_append([first, link], new_kind="q")
	views.write_view("q")
	if author:
		try:
			turn = replay.question_threads(store.ledger_events(False))[new]
			host.up("post")("dashboard", chat.reply_hint(new, turn) + f" (split from Q{n})", quiet=True,
			                project_id=store.project_ids(store.ledger_events(False)).get(("q", str(new))))
		except OSError as ex:
			print(f"Q{new} saved. Inbox unavailable: {ex}", file=sys.stderr)
	print(f"Q{new} split from Q{n}")
	return new


def check_waits_for_information(w):
	"""No task may wait for a question for information: no answer comes to it."""
	refs = {int(ref[1:]) for ev in w.wait_changes for ref in ev.get("on") or () if ref.startswith("Q") and ref[1:].isdigit()}
	if not refs:
		return
	from smk.ledger import replay	# imports this module
	threads = replay.question_threads(w.old)
	for n in sorted(refs):
		thread = threads.get(n)
		if thread and thread.get("info") and thread["turn"] == "answered":
			raise KitError(f"Q{n} is for information: no answer will come, so no task can wait for it. Ask a question with two real choices.")

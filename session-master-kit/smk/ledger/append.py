"""Appending events to the ledger under the write lock, with the checks that belong to a write."""
from smk.ledger import records, revisions
import os
import re
import time
from contextvars import ContextVar
from smk.base.errors import KitError
from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store

_REQUEST = re.compile(r"[0-9a-f]{32}")
_SAVED_HERE = set()	# server request ids this process has checked: its own later writes are parts of the same command
from smk.ledger import entries
from smk.ledger import format
from smk.ledger import item_facts
from smk.ledger import replay
from smk.ledger import archive
open = PC.text_open  # text files are UTF-8 on every OS
question_published = ContextVar("question_published", default=None)


class _Write:
	"""State of one ledger write: the arguments of `ledger_append` and what the steps work out under the lock."""

	def __init__(self, evs, new_kind, question_block, require_question, automatic_receipt, reuse_brief_task, dashboard_answer, before_add, recurring_owner=None):
		"""Keep the arguments and the checks that need no lock."""
		self.evs, self.new_kind, self.question_block, self.require_question = evs, new_kind, question_block, require_question
		self.automatic_receipt, self.reuse_brief_task, self.dashboard_answer, self.before_add = automatic_receipt, reuse_brief_task, dashboard_answer, before_add
		self.author_read = len(evs) == 1 and (evs[0]["kind"], evs[0]["event"]) == ("q", "read")
		self.author_write = dashboard_answer or self.author_read
		self.recurring_owner = recurring_owner
		self.me = None if automatic_receipt or self.author_write or recurring_owner is not None else store.master_only_write(places.rel_repo(places.ledger_path()))
		self.lp = places.ledger_path()
		self.closing = [ev for ev in evs if not ev.get("imported") and (ev["kind"], ev["event"]) in
		                (("q", "answer"), ("q", "superseded"), ("q", "followup"), ("q", "close"), ("t", "done"), ("t", "prerelease"))]
		self.releases, self.release_time = {}, None
		self.session = self.actor = self.cur_fence = self.old = self.receipts = self.nid = self.prior_count = None
		self.turns = self.wait_changes = self.bookmarks = self.edits = self.handled = None
		self.outcome = None


def ledger_append(evs, new_kind=None, question_block=None, require_question=None, automatic_receipt=False, reuse_brief_task=False, dashboard_answer=False, before_add=None, recurring_owner=None, outcome=None, *, operation=None, _read=None, bookmark_new=False, continuous_new=False):
	"""OUTCOME (a dict, optional) receives {"handled": [Q numbers newly receipted], "already": [Q numbers that had nothing to receipt]} for q handled
	events, worked out under the lock. Atomically append events under GUARD + co-located ledger flock (temp file + fsync + os.replace).
	With new_kind the first event gets the next free id of that kind, which is returned. QUESTION_BLOCK is a task block event
	to append in the same write as a new question, with its assigned Q number. REQUIRE_QUESTION must still be open at the write.
	Automatic receipts are restricted to the foreground launcher and its own completed run. A reusable brief task is looked up
	under the same locks as allocation. BEFORE_ADD receives its selected task ID under those locks, before any ledger write."""
	store.kit_checkout_guard(places.ledger_path())
	if not all(ev.get("imported") for ev in evs):
		places.ledger_mode()
	if recurring_owner is not None and (new_kind != "t" or len(evs) != 1 or evs[0].get("kind") != "t"
	        or evs[0].get("event") != "add" or not evs[0].get("source", "").startswith("recurring:")):
		raise ValueError("A recurring owner fence can only add one recurring task")
	if automatic_receipt and any(ev["kind"] != "agent_message" or ev["event"] not in ("forwarded", "failed") for ev in evs):
		raise ValueError("Only agent message receipts can be written by a foreground launcher")
	if dashboard_answer and ((evs[0]["kind"], evs[0]["event"]) != ("q", "answer") or any(
	        (ev["kind"], ev["event"], ev.get("action"), ev.get("q")) != ("t", "wait", "end", evs[0]["id"]) for ev in evs[1:])):
		raise ValueError("A dashboard answer can only answer one question")
	w = _Write(evs, new_kind, question_block, require_question, automatic_receipt, reuse_brief_task, dashboard_answer, before_add, recurring_owner)
	w.outcome = outcome
	w.read = _read
	w.bookmark_new = bookmark_new
	w.continuous_new = continuous_new
	os.makedirs(os.path.dirname(w.lp) or ".", exist_ok=True)
	if not _read:
		_warm()
	with open(host.up("GUARD"), "a+") as g:
		host.up("lock_ex")(g)
		nid = store._with_ledger_lock(lambda: _do_append(w, operation))
	if w.releases:
		archive._finish_question_releases(w.releases, w.release_time)
	return nid


def _warm():
	"""Read the ledger into the cache of this process before the locks are taken: the reads under them stay short unless another
	writer was faster. Problems are reported by the read under the locks."""
	try:
		store.ledger_events(False)
	except Exception:
		pass


def request_saved(rid):
	"""True when an event of the SMK server request RID is in the active ledger file (written first) or in the ledger database."""
	import io
	path = places.ledger_path()
	try:
		with io.open(path, "rb") as f:
			if rid.encode("ascii") in f.read():
				return True
	except OSError:
		pass
	from smk.ledger import database
	db = store._database_for(path)
	return bool(db and os.path.exists(db)) and database.has_request(db, rid)


def _check_request(w):
	"""Refuse (exit 0) a write of a server request that is saved already: the child of a killed server can still finish
	its write after the retry was checked, so the check runs again here, under the ledger lock."""
	rid = os.environ.get("SMK_REQUEST_ID", "")
	if not _REQUEST.fullmatch(rid) or rid in _SAVED_HERE:	# a later write of the same command saves its next part
		return
	if not all(ev.get("imported") for ev in w.evs) and request_saved(rid):
		raise KitError("SMK server: request %s was saved earlier; not saved again" % rid, code=0)
	_SAVED_HERE.add(rid)


def _do_append(w, operation=None):
	"""Append the events with the lock held: assign the next id and batch id, stamp the metadata, rewrite the file atomically."""
	_check_request(w)
	_check_owner(w)
	_check_stale_edits(w)
	_collect(w)
	# Another completion can record the same run after the caller's initial lookup.
	if len(w.evs) == 1 and w.evs[0].get("run_id") and w.evs[0].get("event") == "size":
		size = w.evs[0]
		if size["kind"] == "t" and not size.get("imported") and any(
			e.get("kind") == "t" and e.get("event") == "size" and e.get("run_id") == size["run_id"]
			and all(e.get(k, 0) == size.get(k, 0) for k in ("files", "plus", "minus", "assets"))
			for e in w.old or store.ledger_events(False)):
			return False
	if w.evs and w.evs[0].get("run_id") and all(
		(e["kind"], e["event"]) == ("t", "tokens") and e.get("run_id") == w.evs[0]["run_id"]
		and not e.get("imported") and not e.get("correction") for e in w.evs):
		first = w.evs[0]
		prior = [e for e in w.old or store.ledger_events(False) if e.get("kind") == "t" and e.get("event") == "tokens"
		         and e.get("run_id") == first["run_id"] and not e.get("correction")]
		for field, total in (("tokens", "total"), ("seconds", "total_seconds")):
			if field in first and any(e.get(field) is not None for e in prior):
				for ev in w.evs:
					ev.pop(field, None)
					ev.pop(total, None)
		if "tokens" not in first and "seconds" not in first:
			return False
	for ev in w.wait_changes:
		_check_task_wait(ev, w.old)
	archive.check_bookmarks(w.old, w.bookmarks, entry_project if host.up("PROJECTS") else None)
	_check_author_read(w)
	_check_continuous(w)
	if w.reuse_brief_task:
		match = _brief_task_number(replay.ledger_replay("t", w.old)[0], w.evs[0]["title"], w.evs[0]["project"])
		if match is not None:
			if w.before_add:
				w.before_add(match)
			return match
	_check_blocks(w)
	_prepare_answers_and_edits(w)
	_check_turns(w)
	_next_id(w)
	if w.new_kind == "q":
		for ev in w.closing:
			if ev["event"] == "superseded":
				q_find(ev["id"], replay.ledger_replay("q", w.old)[0])
				w.evs[0]["id"] = ev["by"] = w.nid
	_plan_releases(w)
	_assign_batch(w)
	changes, saved_questions = _compose(w)
	if not changes:
		return w.nid
	state = w.read.take_state(w.lp) if w.read else revisions.load(w.lp, fresh=True)
	first = changes[0]
	if first["kind"] == "t" and first["event"] in ("add", "set", "block"):
		from smk.ledger.progress import pending
		first.update(pending() or {})
	row = records.command(state, changes)
	if operation:
		row["op"] = operation
	plugin = host.progress_plugin()
	if callable(getattr(plugin, "ledger_changes", None)):
		plugin.ledger_changes(state, changes, row["put"])
	for ref, value in row["put"].items():
		if re.fullmatch(r"T\d+", ref):
			only, pref = value.get("only_provider"), value.get("pref_provider")
			if only and only != "none" and pref and only != pref:
				raise KitError(f"{ref} prefers provider {pref} but may only run on {only}")
	if w.before_add:
		reservation = w.before_add(w.nid)
		if w.reuse_brief_task and reservation:
			# The newly allocated task and its run reservation are one brief command.
			reservation.update(run_id=os.urandom(12).hex(), tasks=[w.nid], project_id=row["project"])
			row["put"]["R:" + reservation["run_id"]] = reservation
	revisions.publish(w.lp, row, base=state)
	# Acknowledge the assigned number before any secondary work can fail or block.
	notify = question_published.get()
	if notify and (first["kind"] == "q" or first["event"] == "bookmark"):
		notify(first["id"])
	if w.me and host.has("ack_matching"):
		for ev in w.evs:
			if not ev.get("imported") and (ev["kind"], ev["event"]) in (("q", "reply"), ("t", "done"), ("t", "prerelease")):
				host.up("ack_matching")("dashboard" if ev["kind"] == "q" else "task-loop", ev["kind"].upper() + str(ev["id"]), locked=True)
	if saved_questions:
		host.submod("question_topics").refresh(w.old[:w.prior_count], saved_questions)
	if w.reuse_brief_task:
		w.evs[0]["id"] = w.nid
	return w.nid


def _check_owner(w):
	"""Check who may write (the master lock) and work out the session name and the acting master."""
	if w.author_write:
		# An author answer or read receipt is checked against the question revision without borrowing a session fence.
		if host.up("owner_state")(host.up("read_lock")()) == "unknown":
			raise KitError("BLOCKED (master lock): cannot verify the current owner. Retry after claim.")
	elif w.recurring_owner is not None:
		host.up("verify_owner_fence")(w.recurring_owner)
	elif not w.automatic_receipt:
		store.master_only_write(places.rel_repo(w.lp), locked=True, me=w.me)
	lock = host.up("read_lock")() or {}
	w.session = "dashboard" if w.dashboard_answer else "author" if w.author_read else lock.get("name") or "master"
	w.actor = (lock.get("name") if w.me and w.me == lock.get("pid") and not os.environ.get("SESSION_MASTER_DASHBOARD_WRITE")
	           and host.up("owner_state")(lock) == "alive" else None)


def _check_stale_edits(w):
	"""Check under the write lock so a stale dashboard cannot replace work already started."""
	for ev in w.evs:
		if ev["kind"] == "agent_message":
			host.check_message(ev, automatic=w.automatic_receipt)
	for ev in w.evs:
		if ev.get("kind") == "t" and ev.get("event") == "set" and ("title" in ev or "text" in ev):
			if int(ev["id"]) not in entries.editable_task_ids():
				raise KitError("Only open tasks that have never started can be edited")
		if ev.get("kind") == "t" and ev.get("event") == "amend" and int(ev["id"]) not in entries.not_started_task_ids():
			raise KitError(entries._amend_refusal(int(ev["id"])))
		if ev.get("kind") == "q" and ev.get("event") == "picture":
			q_find(int(ev["id"]), replay.ledger_replay("q", store.ledger_events(False))[0])


def _collect(w):
	"""Sort the events into the groups the later steps check, read the ledger when a step needs it and build the receipts."""
	evs = w.evs
	w.cur_fence = host.up("current_fence_token")() if host.has("current_fence_token") else 0
	w.turns = [ev for ev in evs if ev["kind"] == "q" and not ev.get("imported") and
	           ev["event"] in ("reply", "close", "followup", "reopen", "answer", "set", "continuous")]
	w.wait_changes = [ev for ev in evs if ev.get("kind") == "t" and "on" in ev and not ev.get("imported")]
	w.bookmarks = [ev for ev in evs if ev["kind"] in ("q", "t") and ev["event"] == "bookmark"]
	w.edits = [ev for ev in evs if ev["kind"] == "q" and ev["event"] == "edit"]
	w.handled = {ev["id"]: ev for ev in evs if ev["kind"] == "q" and ev["event"] == "handled"}
	check_items = any(ev["kind"] == "q" or ev["event"] == "dep_done" for ev in evs)
	if host.up("PROJECTS") or check_items or w.bookmarks or w.new_kind or w.require_question or w.closing or w.wait_changes or any(
	        ev.get("event") == "add" and not ev.get("imported") and not ev.get("batch") for ev in evs):
		w.old = w.read.events() if w.read else store.ledger_events(False)
	else:
		w.old = []
	w.receipts = _handled_events(w.old, w.handled, w.actor, w.outcome) if w.handled else []


def _check_author_read(w):
	"""A read receipt of the author must name the latest revision of a question that has a master message."""
	if not w.author_read:
		return
	ev = w.evs[0]
	n = ev["id"]
	threads = replay.question_threads(w.old)
	if n not in threads:
		archive.archived_questions({n}, threads)
	thread = threads.get(n)
	if not thread or ev.pop("_revision") != thread["revision"]:
		raise KitError(f"Q{n} changed. Read the latest conversation with master.py q-show {n}.")
	if "master_revision" not in thread:
		raise KitError(f"Q{n} has no master message.")
	ev["master_revision"] = thread["master_revision"] if ev.pop("_read") else None
	if host.up("PROJECTS"):
		ev["project_id"] = thread["project_id"]


def _check_continuous(w):
	"""Only the user changes the Continuous flag, in the dashboard. While it is set, no event may close the question:
	a close, a supersession or an answer without an answer ID (a close without an answer) is refused for every writer."""
	flags = [ev for ev in w.evs if ev["kind"] == "q" and ev["event"] == "continuous"]
	if (flags or w.continuous_new) and not os.environ.get("SESSION_MASTER_DASHBOARD_WRITE"):
		raise KitError("Only the user can change Continuous, in the dashboard.")
	if any(type(ev.get("continuous")) is not bool for ev in flags):
		raise KitError("Continuous must be true or false.")
	closing = [ev for ev in w.evs if ev["kind"] == "q" and not ev.get("imported") and (
		ev["event"] in ("close", "superseded") or (ev["event"] == "answer" and not ev.get("answer_id")))]
	flagged = replay.continuous_questions(w.old) if closing else ()
	for ev in closing:
		if int(ev["id"]) in flagged:
			raise KitError(continuous_refusal(ev["id"]))


def continuous_refusal(n):
	"""The one line every refused close of a continuous question prints."""
	return f"Q{n} is continuous: only the user can untick it in the dashboard"


def _check_blocks(w):
	"""A task block needs a task that can wait; a required question must still be open."""
	closing_tasks = [ev["id"] for ev in w.closing if ev["kind"] == "t" and ev["event"] == "done"]
	if closing_tasks:
		opened = replay.ledger_replay("t", w.old)[0]
		for n in closing_tasks:
			t_find(n, opened)
	for ev in w.evs:
		if ev["kind"] == "t" and ev["event"] == "dep_done":
			waits = {}
			n, key = ev["id"], ev["key"]
			_blockable_task(n, replay.ledger_replay("t", w.old, dependencies=waits)[0])
			if not any(ref.startswith("author ") and ref.split(" ", 2)[1] == key for ref in waits.get(n, {}).get("remaining", ())):
				raise KitError(f"T{n} has no open author action {key}")
	if w.question_block is not None or w.require_question is not None:
		block = w.question_block if w.question_block is not None else w.evs[0]
		_blockable_task(block["id"], replay.ledger_replay("t", w.old)[0])
	if w.require_question is not None:
		q_find(w.require_question, replay.ledger_replay("q", w.old)[0])


def _prepare_answers_and_edits(w):
	"""Link every answer to its tasks; turn the default of an edit into its option text."""
	answers = [ev for ev in w.closing if ev["kind"] == "q" and ev["event"] == "answer"]
	if w.edits or answers:
		opened = replay.ledger_replay("q", w.old)[0]
		for ev in w.edits + answers:
			block = q_find(ev["id"], opened)
			if ev.get("answer_id"):
				_record_answer_links(ev, block, w.old)
				if w.actor:
					ev["recorded_by"] = w.actor
			if ev["event"] == "edit" and ev.get("default"):
				if approval_options(block):
					raise KitError(f"Q{ev['id']} requires an explicit picture choice.")
				letter = ev["default"].strip("()").lower()
				options = host.up("q_options")(ev.get("text", entries._question_text(block)))
				if letter in options:
					ev["default"] = f"({letter}) " + " ".join(options[letter].splitlines())


def _check_turns(w):
	"""Check every conversation turn against the thread and snapshot the tasks that do not wait for an asking turn."""
	if not w.turns:
		return
	threads = replay.question_threads(w.old)
	for ev in w.turns:
		_check_turn(ev, threads)
		if item_facts._asks_author(ev):
			# Snapshot exceptions once. Later progress must not change the result of replay.
			waits = {}
			replay.ledger_replay("t", w.old, waits)
			idle = entries.editable_task_ids()
			ev["skip_tasks"] = [tid for tid, (refs, _, _) in waits.items() if tid not in idle and "Q%d" % ev["id"] in refs]


def _plan_releases(w):
	"""Closing events release the tasks that wait for them."""
	if w.closing and any(ev["kind"] == "t" and "on" in ev for ev in w.old):
		w.releases = archive._question_releases(w.old, w.evs)
		if w.releases:
			w.release_time = time.time()


def _next_id(w):
	"""The next free number of the kind NEW_KIND (also above the watermark of archived items)."""
	w.nid = None
	if w.new_kind:
		wm_ids = [int(e.get("max_id") or 0) for e in w.old if e.get("event") == "watermark" and e.get("kind") == w.new_kind]
		ev_ids = [int(e["id"]) for e in w.old if e.get("kind") == w.new_kind and str(e.get("id")).isdigit()]
		w.nid = max(ev_ids + wm_ids + [0]) + 1
	w.prior_count = len(w.old)


def _assign_batch(w):
	"""10.2.0: batch id of new items: the batch of this session's previous add when it is <= 20 s old, else a new one."""
	for ev in w.evs:
		if ev.get("event") == "add" and not ev.get("imported") and not ev.get("batch"):
			prev = next((e for e in reversed(w.old) if e.get("event") == "add" and e.get("session") == w.session and not e.get("imported")), None)
			pt = format._epoch((prev or {}).get("ts"))
			ev["batch"] = prev["batch"] if prev and prev.get("batch") and pt is not None and time.time() - pt <= store.BATCH_SECONDS \
				else "B" + time.strftime("%Y%m%d-%H%M%S")
			w.old.append(dict(ev, session=w.session, ts=store.ts_now()))


def _compose(w):
	"""Collect all changes of this command, including dependent waits and receipts."""
	changes = []
	if w.question_block is not None:
		w.question_block["on"] = [f"Q{w.nid}"]
	extra = [w.question_block] if w.question_block is not None else []
	if w.bookmark_new:
		extra.append({"kind": "q", "id": w.nid, "event": "bookmark", "bookmarked": True})
	if w.continuous_new:
		extra.append({"kind": "q", "id": w.nid, "event": "continuous", "continuous": True})
	if w.new_kind == "q" and w.evs[0]["event"] == "add":
		question = w.evs[0]
		extra.extend({"kind": "t", "id": t, "event": "wait", "action": "start", "reason": "question", "q": w.nid, "date": question["asked"]}
		             for t in question.get("blocks") or ())
	extra.extend({"kind": "t", "id": n, "event": "wait_release"} for n, wait in w.releases.items() if wait["announce"])
	owners = store.project_ids(w.old)
	saved_questions = []
	for i, ev in enumerate([*(ev for ev in w.evs if ev["event"] != "handled"), *extra, *w.receipts]):
		d = {"ts": store.ts_now(), "session": w.session, "kit": host.up("kit_version")()}	# 10.2.0: ISO time with the UTC offset (+HH:MM); kit version
		if w.cur_fence > 0:
			d["fence"] = w.cur_fence
		if _REQUEST.fullmatch(os.environ.get("SMK_REQUEST_ID", "")):
			d["req"] = os.environ["SMK_REQUEST_ID"]	# the SMK server's request id: a retried request is never saved twice
		d.update(ev)
		if "doc_consolidation" in d:
			if not w.actor:
				raise KitError("Only the active master can record document consolidation")
			d["doc_consolidation"] = dict(d["doc_consolidation"], master=w.actor)
		if w.nid is not None and i == 0:
			d["id"] = w.nid
		ref = (d["kind"], str(d["id"]))
		key = d.get("project_id") or owners.get(ref, "home")
		if host.up("PROJECTS") and not d.get("imported") and "project" in d and not d.get("project_id"):
			key = entries.label_key(d["project"])
		owners[ref] = d["project_id"] = key
		if d["kind"] == "q" and d.get("event") in host.submod("question_pictures").SNAP_EVENTS and not d.get("imported"):
			snap = _picture_snapshot(d, w.old)
			if snap is not None:
				d["snap"] = snap
		changes.append(d)
		if d["kind"] == "q":
			saved_questions.append(d)
	return changes, saved_questions


def _check_turn(ev, threads):
	"""Validate a write against the ledger read inside the append lock, including stale browser submissions."""
	n = ev["id"]
	thread = threads.get(n)
	action = ev["event"]
	author_started = thread and thread["starter"] == "author"
	# A master question reads as answered instead of closed while it is continuous, so it can be reopened from both turns.
	allowed = {"reply": ("master",), "followup": ("master", "author", "answered", "closed"), "close": ("author", "answered"),
	           "reopen": ("answered", "closed"), "answer": ("author",)}
	if (not thread or ev.pop("_revision", thread["revision"]) != thread["revision"]
	        or (action not in ("set", "continuous") and (thread["turn"] not in allowed[action]
	                                 or (not author_started and action in ("reply", "followup", "close"))))):
		raise KitError(f"Q{n} changed or cannot accept {action} now. Read the latest conversation with master.py q-show {n}; "
		               f"master.py q-write {n} \"TEXT\" picks the action the question allows.")
	if action == "reply" or (action == "reopen" and author_started):
		if ev.get("project", thread["project"]) == entries.PROJECT_UNDECIDED:
			raise KitError(f"Choose a project with q-reply {n} --project NAME first.")
		if "project" in ev and thread["project"] not in (None, entries.PROJECT_UNDECIDED, ev["project"]):
			raise KitError(f"Q{n} already has a project. Check q-show {n} and change it in the dashboard.")


def approval_options(block):
	"""Map fixed approval letters to the original explicit attachments."""
	count = entries.q_field(block, "Approval options")
	return dict(zip("ABC"[:int(count)], replay.q_attached_pictures(block))) if count in ("1", "2", "3") else {}


def _question_events(events, n):
	"""The ledger events of question N in order."""
	return [ev for ev in events if ev.get("kind") == "q" and str(ev.get("id")) == str(n)]


def _picture_snapshot(d, old):
	"""Pictures the question has when event D is written (path, size, content hash); None when they cannot be listed."""
	try:
		n = d.get("id")
		if not str(n).isdigit():
			return None
		events = _question_events(old, n) + [d]
		thread = replay.question_threads(events).get(int(n))
		text = "\n".join(m["text"] for m in thread["messages"]) if thread else str(d.get("text") or "")
		attached = []
		for ev in events:
			if ev.get("replace_pictures"):
				attached = []
			attached += [p for p in ev.get("pictures") or () if isinstance(p, str)]
		key = d.get("project_id") or "home"
		if host.up("PROJECTS") and key not in host.up("PROJECTS").rows:
			return None
		root = host.up("PROJECTS").folder(key) if host.up("PROJECTS") else host.up("PROJECT")
		pictures = host.submod("question_pictures")
		return pictures.snapshot(root, text, attached, pictures.recorded(root, events))
	except Exception:
		return None


def entry_project(e):
	"""Project label of a question/task entry (10.9.0); entries without a `- Project:` line belong to the default project."""
	if host.up("PROJECTS"):
		return entries.q_field(e, "Project ID") or "home"
	return entries.q_field(e, "Project") or entries.task_project(None)


def entry_label(e):
	"""What `--project` is compared with: the listed name with a list of project names, else entry_project."""
	lst = entries.project_names()
	return lst.read(entries.q_field(e, "Project"), entries.q_field(e, "Project ID")) if lst else entry_project(e)


def scope_label(e):
	"""Like entry_label; without a list and a registry the stored label, "" for an entry without one."""
	return entry_label(e) if entries.project_names() or host.up("PROJECTS") else entries.q_field(e, "Project")


def q_find(n, opn):
	"""Return the open question entry number N from OPN, or exit when it is not open."""
	for e in opn:
		if replay.q_num(e) == n:
			return e
	raise KitError(f"Q{n} is not open (see q-list)")


def _record_answer_links(ev, block, events):
	"""Record the task links present at the answer, including tasks waiting on it."""
	n = ev["id"]
	tasks = [int(t) for t in re.findall(r"T(\d+)", entries.q_field(block, "Tasks"))]
	tasks.extend(t for t, facts in item_facts.task_facts(events).items() if n in entries.task_ids(facts.get("q")))
	if any(e["kind"] == "t" and "on" in e for e in events):
		waits = {}
		replay.ledger_replay("t", events, waits=waits)
		tasks.extend(t for t, (refs, _, _) in waits.items() if f"Q{n}" in refs)
	ev.update(answer_title=entries.q_title(block), answer_tasks=list(dict.fromkeys(tasks)), answered_at=store.ts_now())


def _handled_event(answer, actor, **fields):
	"""Build a handling receipt with the answer identifiers, actor and extra fields."""
	return dict(kind="q", id=answer["id"], event="handled", answer_id=answer["answer_id"], by=actor, **fields)


def _handled_events(events, requested, actor, outcome=None):
	"""Build explicit answer handling receipts while the ledger is locked.
	Answers withdrawn by a later reopen or ask never get a receipt. A question with only withdrawn answers, or without any tracked answer, refuses
	the whole batch before anything is written. A question whose current answers are all handled needs no receipt and is reported in OUTCOME["already"]."""
	if requested and not actor:
		raise KitError("q-handled needs the claimed master session.")
	answers = replay._answer_records(events)
	unknown = requested.keys() - {ev["id"] for ev in answers.values()}
	if unknown:
		raise KitError("No tracked answer for " + ", ".join(f"Q{n}" for n in sorted(unknown)))
	current = [ev for ev in answers.values() if ev["id"] in requested and not ev.get("reopened")]
	withdrawn = requested.keys() - {ev["id"] for ev in current}
	if withdrawn:
		raise KitError(", ".join(f"Q{n}" for n in sorted(withdrawn)) + ": the answer was reopened, so there is nothing to handle until it is answered again. Nothing recorded.")
	pending = [ev for ev in current if not ev.get("handled_by")]
	if outcome is not None:
		done = {ev["id"] for ev in pending}
		outcome["handled"] = [n for n in requested if n in done]
		outcome["already"] = [n for n in requested if n not in done]
	return [_handled_event(ev, actor, note=requested[ev["id"]].get("note", "")) for ev in pending]


def t_find(n, opn):
	"""Return the open task entry number N from OPN, or exit when it is not open."""
	for e in opn:
		if entries.t_num(e) == n:
			return e
	raise KitError(f"T{n} is not open (see t-list)")


def _brief_task_number(open_tasks, title, project):
	"""Find an open task created for this brief label in the same project."""
	return next((entries.t_num(e) for e in open_tasks if entries.q_field(e, "Source") == "brief" and
	             entries.q_field(e, "Project") == project and (not host.up("PROJECTS") or entry_project(e) == entries.label_key(project))
	             and e.splitlines()[0].partition(" | ")[2] == title), None)


def _blockable_task(n, opened):
	"""Return task N if it can wait for a dependency, else exit."""
	block = t_find(n, opened)
	if replay.is_prerelease(block):
		raise KitError(f"T{n} is {replay.PRERELEASE_STATUS}: t-resume {n} reopens it first")
	return block


def _check_task_wait(ev, events):
	"""Check dependency targets and cycles against the ledger held under the write lock."""
	n, refs, waits = ev["id"], ev["on"], {}
	known = {"%s%s" % (str(e.get("kind")).upper(), e.get("id")) for e in events
	         if e.get("event") == "add" or (e.get("kind") == "q" and item_facts._asks_author(e))}
	if f"T{n}" in refs:
		raise KitError(f"T{n} cannot wait for itself")
	bad = [x for x in refs if not x.startswith(("version ", "agent ", "date ", "author ")) and x not in known]
	if bad:
		raise KitError(f"no such question or task: {', '.join(bad)} (see q-list --all, t-list --all)")
	if ev["event"] != "add":
		_blockable_task(n, replay.ledger_replay("t", events, waits)[0])
		paths, seen = [[x] for x in refs if x.startswith("T")], set()
		while paths:
			path = paths.pop()
			for x in waits.get(int(path[-1][1:]), ((),))[0]:
				if x == f"T{n}":
					raise KitError(f"T{n} cannot wait in a circle: " + " -> ".join([x] + path + [x]))
				if x.startswith("T") and x not in seen:
					seen.add(x)
					paths.append(path + [x])

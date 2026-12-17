#!/usr/bin/env python3
"""Append-only Q<n>/T<n> JSONL ledger, markdown views, and task/question commands (lazy-loaded by master.py)."""
import calendar
import datetime
import json
import os
import re
import shutil
import sys
import threading
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

open = PC.text_open  # text files are UTF-8 on every OS (plain open() off Windows)

M = globals().get("M")


def bind(master_mod):
	"""Store the master module MASTER_MOD that provides the shared state (paths, locks, plugin events) to this part."""
	global M
	M = master_mod


# ---- ledger (9.9.0): append-only JSONL, the source of truth for questions (kind "q") and tasks (kind "t") ----
# One JSON object per line: {"ts", "session", "kind", "id", "event", ...}. Events: add, asked, note, status, answer, superseded, done,
# reopen. The markdown files are VIEWS regenerated from the ledger after every q-*/t-* write (same layout as before). The ledger is
# only ever extended (each write replaces the file atomically with the old content plus the new lines); a partial or corrupt line is skipped with a warning. Without a ledger and with an existing markdown file the
# commands keep working on the markdown (legacy mode); `ledger-import` seeds the ledger from it.
_LEDGER_WARNED = set()


def ledger_path():
	"""Return the ledger file: $MASTER_LEDGER_FILE, else tooling `ledger_file`, else ledger.jsonl next to the questions file."""
	p = os.environ.get("MASTER_LEDGER_FILE")
	if p:
		return p
	rel = M.TOOLING.get("ledger_file")
	if rel:
		return rel if os.path.isabs(rel) else os.path.join(M.REPO, rel)
	return os.path.join(os.path.dirname(q_path()), "ledger.jsonl")


def ledger_mode():
	"""True when the ledger is the source of truth: it exists, or neither markdown file exists yet (new project)."""
	return os.path.exists(ledger_path()) or not (os.path.exists(q_path()) or os.path.exists(t_path()))


def read_jsonl(path, valid=None):
	"""Tolerant JSONL reader: return [(lineno, row, raw)] for the non-empty lines of PATH; each line is decoded and parsed on its own,
	so bad bytes or bad JSON make only that line `row` None (`raw` = the stripped bytes of the line). `valid(row)` false = row None.
	A missing file gives []."""
	return PC.state_files().read_jsonl(path, valid)


def _is_event(ev):
	"""True for a ledger event object (has kind, id and event)."""
	return isinstance(ev, dict) and "kind" in ev and "id" in ev and "event" in ev


def ledger_events(warn=True):
	"""Return the valid events of the ledger file in order; lines that are not JSON events are skipped (reported once when `warn`)."""
	out = []
	for i, ev, raw in read_jsonl(ledger_path(), _is_event):
		if ev is None:
			if warn and i not in _LEDGER_WARNED:
				_LEDGER_WARNED.add(i)
				print(f"WARNING: ledger line {i} is not a valid event (skipped): {raw[:60].decode('utf-8', 'replace')}", file=sys.stderr)
			continue
		ev.setdefault("project_id", "home")
		out.append(ev)
	return out


def project_ids(events):
	"""Latest owner of each global ledger number. Old labels never select a folder."""
	return {(e["kind"], str(e["id"])): e.get("project_id", "home") for e in events}


def ledger_damaged_lines():
	"""Return the raw bytes of the ledger lines that are not valid events, so a rewrite of the file can carry them over."""
	return [raw for _, ev, raw in read_jsonl(ledger_path(), _is_event) if ev is None]


BATCH_SECONDS = 20	# 10.2.0: adds of one session within this many seconds share a batch id


def ts_now():
	"""Local time, ISO 8601 with the UTC offset: 2026-12-10T19:45:00+01:00."""
	lt = time.localtime()
	off = getattr(lt, "tm_gmtoff", None)
	if off is None:
		off = -(time.altzone if lt.tm_isdst > 0 else time.timezone)
	sign = "+" if off >= 0 else "-"
	off = abs(int(off)) // 60
	return time.strftime("%Y-%m-%dT%H:%M:%S", lt) + "%s%02d:%02d" % (sign, off // 60, off % 60)


_LEDGER_LOCK_HELD = [0]
_LEDGER_THREAD_LOCK = threading.RLock()	# threads of one process take the ledger lock one at a time


def _atomic_write_bytes(path, data):
	"""Write bytes to a sibling temp file, fsync, and atomically replace it into place (10.8.1: providers.write_atomic, which retries
	os.replace on Windows sharing violations while a reader such as the dashboard has the file open)."""
	M.P.write_atomic(path, data)


def _open_read(path, mode="r", **kw):
	"""10.8.1: open for reading, retried on Windows sharing violations (a concurrent atomic replace of PATH)."""
	return M.P.open_retry(path, mode, **kw)


def _ledger_flock_path():
	"""Co-located lock file next to ledger.jsonl so writers from different providers/state dirs serialize on the same file."""
	return ledger_path() + ".flock"


def _with_ledger_lock(fn):
	"""Acquire co-located ledger flock (re-entrant within the same process) and run fn(); a lock that stays busy raises state_files.LockTimeout."""
	with _LEDGER_THREAD_LOCK:
		if _LEDGER_LOCK_HELD[0] > 0:
			return fn()
		wait = getattr(M, "LOCK_WAIT", None)	# set in a hook
		with PC.state_files().locked(_ledger_flock_path(), PC.state_files().COMMAND_WAIT if wait is None else wait, suffix=""):
			_LEDGER_LOCK_HELD[0] += 1
			try:
				return fn()
			finally:
				_LEDGER_LOCK_HELD[0] -= 1


def kit_checkout_guard(path):
	"""10.8.1: refuse ledger/view writes into the docs/ of a session-master-kit source checkout (it has tests/test-kit.sh next to
	session-master-kit/master.py): tests and tools run from a checkout must point MASTER_LEDGER_FILE (and the view files) at a temp
	dir. $SESSION_MASTER_KIT_LEDGER_OK=1 or an explicit MASTER_LEDGER_FILE / tooling.ledger_file allows it."""
	if os.environ.get("SESSION_MASTER_KIT_LEDGER_OK") == "1" or os.environ.get("MASTER_LEDGER_FILE") or M.TOOLING.get("ledger_file"):
		return
	proj = M.PROJECT
	if not (os.path.isfile(os.path.join(proj, "tests", "test-kit.sh")) and os.path.isfile(os.path.join(proj, M.KIT_FOLDER, "master.py"))):
		return
	if M._under(os.path.abspath(path), proj):
		sys.exit("refusing to write %s: %s is a session-master-kit source checkout (set MASTER_LEDGER_FILE, MASTER_TASKS_FILE and "
		         "MASTER_QUESTIONS_FILE to a temp dir, or SESSION_MASTER_KIT_LEDGER_OK=1)" % (rel_repo(path), proj))


def ledger_append(evs, new_kind=None, question_block=None, require_question=None, automatic_receipt=False, reuse_brief_task=False, dashboard_answer=False, before_add=None):
	"""Atomically append events under GUARD + co-located ledger flock (temp file + fsync + os.replace).
	With new_kind the first event gets the next free id of that kind, which is returned. QUESTION_BLOCK is a task block event
	to append in the same write as a new question, with its assigned Q number. REQUIRE_QUESTION must still be open at the write.
	Automatic receipts are restricted to the foreground launcher and its own completed run. A reusable brief task is looked up
	under the same locks as allocation. BEFORE_ADD receives its selected task ID under those locks, before any ledger write."""
	kit_checkout_guard(ledger_path())
	if automatic_receipt and any(ev["kind"] != "agent_message" or ev["event"] not in ("forwarded", "failed") for ev in evs):
		raise ValueError("Only agent message receipts can be written by a foreground launcher")
	if dashboard_answer and ((evs[0]["kind"], evs[0]["event"]) != ("q", "answer") or any(
	        (ev["kind"], ev["event"], ev.get("action"), ev.get("q")) != ("t", "wait", "end", evs[0]["id"]) for ev in evs[1:])):
		raise ValueError("A dashboard answer can only answer one question")
	author_read = len(evs) == 1 and (evs[0]["kind"], evs[0]["event"]) == ("q", "read")
	author_write = dashboard_answer or author_read
	me = None if automatic_receipt or author_write else master_only_write(rel_repo(ledger_path()))
	lp = ledger_path()
	os.makedirs(os.path.dirname(lp) or ".", exist_ok=True)
	closing = [ev for ev in evs if not ev.get("imported") and (ev["kind"], ev["event"]) in
	           (("q", "answer"), ("q", "superseded"), ("q", "followup"), ("q", "close"), ("t", "done"), ("t", "prerelease"))]
	releases, release_time = {}, None
	def _do_append():
		"""Append the events with the lock held: assign the next id and batch id, stamp the metadata, rewrite the file atomically."""
		nonlocal releases, release_time
		if author_write:
			# An author answer or read receipt is checked against the question revision without borrowing a session fence.
			if M.owner_state(M.read_lock()) == "unknown":
				sys.exit("BLOCKED (master lock): cannot verify the current owner. Retry after claim.")
		elif not automatic_receipt:
			master_only_write(rel_repo(lp), locked=True, me=me)
		lock = M.read_lock() or {}
		session = "dashboard" if dashboard_answer else "author" if author_read else lock.get("name") or "master"
		actor = (lock.get("name") if me and me == lock.get("pid") and not os.environ.get("SESSION_MASTER_DASHBOARD_WRITE")
		         and M.owner_state(lock) == "alive" else None)
		for ev in evs:
			if ev["kind"] == "agent_message":
				M._submod("agent_messages").check_write(ev, automatic=automatic_receipt)
		# Check under the write lock so a stale dashboard cannot replace work already started.
		for ev in evs:
			if ev.get("kind") == "t" and ev.get("event") == "set" and ("title" in ev or "text" in ev):
				if int(ev["id"]) not in editable_task_ids():
					sys.exit("Only open tasks that have never started can be edited")
			if ev.get("kind") == "t" and ev.get("event") == "amend" and int(ev["id"]) not in not_started_task_ids():
				sys.exit(_amend_refusal(int(ev["id"])))
			if ev.get("kind") == "q" and ev.get("event") == "picture":
				q_find(int(ev["id"]), ledger_replay("q", ledger_events(False))[0])
		cur_fence = M.current_fence_token() if hasattr(M, "current_fence_token") else 0
		turns = [ev for ev in evs if ev["kind"] == "q" and not ev.get("imported") and
		         ev["event"] in ("reply", "close", "followup", "reopen", "answer", "set")]
		wait_changes = [ev for ev in evs if ev.get("kind") == "t" and "on" in ev and not ev.get("imported")]
		bookmarks = [ev for ev in evs if ev["kind"] == "q" and ev["event"] == "bookmark"]
		edits = [ev for ev in evs if ev["kind"] == "q" and ev["event"] == "edit"]
		handled = {ev["id"]: ev for ev in evs if ev["kind"] == "q" and ev["event"] == "handled"}
		touched_tasks = [ev for ev in evs if actor and ev["kind"] == "t" and not ev.get("imported")
		                 and ev["event"] not in ("wait_release", "watermark") and str(ev["id"]).isdigit()
		                 and not (ev["event"] == "wait" and "q" in ev)]
		questions_changed = any(ev["kind"] == "q" for ev in evs)
		old = ledger_events(False) if (M.PROJECTS or questions_changed or new_kind or require_question or closing or wait_changes or touched_tasks or any(ev.get("event") == "add" and not ev.get("imported") and not ev.get("batch") for ev in evs)) else []
		receipts = _handled_events(old, handled, touched_tasks, actor) if handled or touched_tasks else []
		for ev in wait_changes:
			_check_task_wait(ev, old)
		for ev in bookmarks:
			n = ev["id"]
			if not any(row["kind"] == "q" and row["event"] in ("add", "ask") and str(row["id"]) == str(n) for row in old):
				archived = archived_questions({n}).get(n)
				if not archived:
					sys.exit(f"Q{n} not found")
				if M.PROJECTS:
					ev["project_id"] = entry_project(archived)
		if author_read:
			ev = evs[0]
			n = ev["id"]
			threads = question_threads(old)
			if n not in threads:
				archived_questions({n}, threads)
			thread = threads.get(n)
			if not thread or ev.pop("_revision") != thread["revision"]:
				sys.exit(f"Q{n} changed. Read the latest conversation with master.py q-show {n}.")
			if "master_revision" not in thread:
				sys.exit(f"Q{n} has no master message.")
			ev["master_revision"] = thread["master_revision"] if ev.pop("_read") else None
			if M.PROJECTS:
				ev["project_id"] = thread["project_id"]
		if reuse_brief_task:
			match = _brief_task_number(ledger_replay("t", old)[0], evs[0]["title"], evs[0]["project"])
			if match is not None:
				if before_add:
					before_add(match)
				return match
		if question_block is not None or require_question is not None:
			block = question_block if question_block is not None else evs[0]
			_blockable_task(block["id"], ledger_replay("t", old)[0])
		if require_question is not None:
			q_find(require_question, ledger_replay("q", old)[0])
		answers = [ev for ev in closing if ev["kind"] == "q" and ev["event"] == "answer"]
		if edits or answers:
			opened = ledger_replay("q", old)[0]
			for ev in edits + answers:
				block = q_find(ev["id"], opened)
				if ev.get("answer_id"):
					_record_answer_links(ev, block, old)
					if actor:
						ev["recorded_by"] = actor
						receipts.append(_handled_event(ev, actor))
				if ev["event"] == "edit" and ev.get("default"):
					if approval_options(block):
						sys.exit(f"Q{ev['id']} requires an explicit picture choice.")
					letter = ev["default"].strip("()").lower()
					options = M.q_options(ev.get("text", _question_text(block)))
					if letter in options:
						ev["default"] = f"({letter}) " + " ".join(options[letter].splitlines())
		if turns:
			threads = question_threads(old)
			for ev in turns:
				_check_turn(ev, threads)
				if _asks_author(ev):
					# Snapshot exceptions once. Later progress must not change the result of replay.
					waits = {}
					ledger_replay("t", old, waits)
					idle = editable_task_ids()
					ev["skip_tasks"] = [tid for tid, (refs, _, _) in waits.items() if tid not in idle and "Q%d" % ev["id"] in refs]
		if closing and any(ev["kind"] == "t" and "on" in ev for ev in old):
			releases = _question_releases(old, evs)
			if releases:
				release_time = time.time()
		nid = None
		if new_kind:
			wm_ids = [int(e.get("max_id") or 0) for e in old if e.get("event") == "watermark" and e.get("kind") == new_kind]
			ev_ids = [int(e["id"]) for e in old if e.get("kind") == new_kind and str(e.get("id")).isdigit()]
			nid = max(ev_ids + wm_ids + [0]) + 1
		prior_count = len(old)
		for ev in evs:	# 10.2.0: batch id of new items: the batch of this session's previous add when it is <= 20 s old, else a new one
			if ev.get("event") == "add" and not ev.get("imported") and not ev.get("batch"):
				prev = next((e for e in reversed(old) if e.get("event") == "add" and e.get("session") == session and not e.get("imported")), None)
				pt = _epoch((prev or {}).get("ts"))
				ev["batch"] = prev["batch"] if prev and prev.get("batch") and pt is not None and time.time() - pt <= BATCH_SECONDS \
					else "B" + time.strftime("%Y%m%d-%H%M%S")
				old.append(dict(ev, session=session, ts=ts_now()))
		try:
			with _open_read(lp, "rb") as rf:
				existing = rf.read()
		except FileNotFoundError:
			existing = b""
		prefix = b"\n" if (existing and not existing.endswith(b"\n")) else b""
		chunks = [existing, prefix]
		if question_block is not None:
			question_block["on"] = [f"Q{nid}"]
		extra = [question_block] if question_block is not None else []
		extra.extend({"kind": "t", "id": n, "event": "wait_release"} for n, wait in releases.items() if wait["announce"])
		owners = project_ids(old)
		saved_questions = []
		for i, ev in enumerate([*(ev for ev in evs if ev["event"] != "handled"), *extra, *receipts]):
			d = {"ts": ts_now(), "session": session, "kit": M.kit_version()}	# 10.2.0: ISO time with the UTC offset (+HH:MM); kit version
			if cur_fence > 0:
				d["fence"] = cur_fence
			d.update(ev)
			if nid is not None and i == 0:
				d["id"] = nid
			ref = (d["kind"], str(d["id"]))
			key = d.get("project_id") or owners.get(ref, "home")
			if M.PROJECTS and not d.get("imported") and "project" in d and not d.get("project_id"):
				key = d["project"] if d["project"] in M.PROJECTS.rows else "home"
			owners[ref] = d["project_id"] = key
			if d["kind"] == "q" and d.get("event") in M._submod("question_pictures").SNAP_EVENTS and not d.get("imported"):
				snap = _picture_snapshot(d, old)
				if snap is not None:
					d["snap"] = snap
			chunks.append((json.dumps(d, ensure_ascii=False) + "\n").encode("utf-8"))
			if d["kind"] == "q":
				saved_questions.append(d)
		if before_add:
			before_add(nid)
		_atomic_write_bytes(lp, b"".join(chunks))
		if saved_questions:
			M._submod("question_topics").refresh(old[:prior_count], saved_questions)
		if reuse_brief_task:
			evs[0]["id"] = nid
		return nid
	with open(M.GUARD, "a+") as g:
		M.lock_ex(g)
		nid = _with_ledger_lock(_do_append)
	if releases:
		_finish_question_releases(releases, release_time)
	return nid


def _q_block(n, title, asked, board, where, question, default, project=None, tasks=None, pictures=None, topic="", approval=0):
	"""Markdown entry of an open question; `project` (10.9.0) adds the `- Project:` line below the header like a task entry,
	`tasks` (10.10.0) the `- Tasks: T1, T2` line of the tasks the question comes from."""
	dline = ("- Default (OK =): %s\n" % default) if default else ""
	pline = ("- Project: %s\n" % project) if project else ""
	pline += ("- Tasks: %s\n" % tasks_text(tasks)) if tasks else ""
	pline += ("- Pictures: %s\n" % json.dumps(pictures)) if pictures else ""
	pline += ("- Approval options: %d\n" % approval) if approval else ""
	pline += ("- Topic: %s\n" % topic) if topic else ""
	return f"### Q{n} | {title}\n{pline}- Asked: {asked} (last: {asked})\n- Board: {board}\n- Where: {where}\n- Question: {_task_text(question)}\n{dline}- Status: open\n"


def task_ids(value):
	"""Return the task numbers of a stored `task` field (None, one number or a list of numbers) as a list of ints, order kept."""
	if value in (None, "", []):
		return []
	out = []
	for x in (value if isinstance(value, (list, tuple)) else [value]):
		try:
			if int(x) not in out:
				out.append(int(x))
		except (TypeError, ValueError):
			continue
	return out


def tasks_text(value):
	"""Return 'T1, T2' for the task numbers of VALUE (see task_ids); '' when there are none."""
	return ", ".join("T%d" % n for n in task_ids(value))


def _with_tasks(block, tasks):
	"""Return the question entry `block` with a `- Tasks: T1, T2` line (replaced in place, else below the Project line or the header)."""
	line = "- Tasks: " + tasks_text(tasks)
	if q_field(block, "Tasks"):
		return re.sub(r"(?m)^- Tasks: .*$", lambda m: line, block, count=1)
	if q_field(block, "Project"):
		return re.sub(r"(?m)^(- Project: .*)$", lambda m: m.group(1) + "\n" + line, block, count=1)
	return re.sub(r"(?m)^### [TQ]\d+ .*?$", lambda m: m.group(0) + "\n" + line, block, count=1)


PROJECT_UNDECIDED = "(master decides)"	# label of a task or question added without a project: the master sets the real one


def task_project(value=None):
	"""Target label only. Never use a task project as a checkout path."""
	if value is None:
		key = M.PROJECTS.current() if M.PROJECTS else "home"
		name = M.P.configured_project_name(M.CONFIG) if key == "home" else None
		value = os.environ.get("MASTER_TASK_PROJECT") or name or (key if M.PROJECTS else os.path.basename(M.PROJECT))
	if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120 or len(value.strip().splitlines()) != 1 or "\0" in value:
		raise ValueError("project must be a single line of 1 to 120 characters")
	return value.strip()


def _named_home_owner(value):
	"""Give an implicit home label the home ID even if that label is also another project's ID."""
	if (value is None and M.PROJECTS and M.PROJECTS.current() == "home"
	        and not os.environ.get("MASTER_TASK_PROJECT") and M.P.configured_project_name(M.CONFIG)):
		return {"project_id": "home"}
	return {}


def dashboard_task_project():
	"""Keep the unassigned choice as the dashboard default until a home name is configured."""
	return task_project() if M.P.configured_project_name(M.CONFIG) else PROJECT_UNDECIDED


def _with_project(block, project):
	"""Return the task or question entry `block` with its `- Project:` line set to `project` (replaced in place, else below the header)."""
	line = "- Project: " + project
	# A verbatim import can already have the field. Keep its original position.
	if q_field(block, "Project"):
		return re.sub(r"(?m)^- Project: .*$", lambda m: line, block, count=1)
	# Keep Status, Tokens, Ledger and Result contiguous for existing readers.
	return re.sub(r"(?m)^### [TQ]\d+ .*?$", lambda m: m.group(0) + "\n" + line, block, count=1)


def _load_model_quality(path):
	"""Load model_quality.py from PATH without writing bytecode into the kit folder."""
	import importlib.util
	prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	try:
		spec = _KL.spec("smk_model_quality", path)
		mq = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mq)
		return mq
	finally:
		sys.dont_write_bytecode = prev


def _task_text(text):
	"""Indent continuations so multiline descriptions stay inside the Task field."""
	return "\n  ".join(text.splitlines())


def _t_block(n, title, added, source, task):
	"""Return the markdown entry of a new open task."""
	return f"### T{n} | {title}\n- Added: {added}\n- Source: {source}\n- Task: {_task_text(task)}\n- Status: open ({added})\n"


AMEND_KEY = "Extra instructions"	# field of the text appended by t-amend; the Task field keeps the original text


def _with_amendment(block, date, text):
	"""Task block with one more `- Extra instructions:` line above the Status line."""
	line = f"- {AMEND_KEY}: ({date}) {_task_text(text)}\n"
	return re.sub(r"(?m)^- Status: ", lambda m: line + m.group(0), block, count=1)


def amendment_count(block):
	"""Number of t-amend additions in a task block."""
	return len(re.findall(r"(?m)^- " + AMEND_KEY + ": ", block))


_SIMILAR_SKIP = frozenset("add and are bug but can fix for from has have into new not now one should task that the then this use when will with".split())


def _words(text):
	"""Set of lower-case words of 3 or more characters, without filler words."""
	return set(re.findall(r"\w{3,}", str(text).lower())) - _SIMILAR_SKIP


def similar_tasks(title, task, entries, limit=3):
	"""[(number, title)] of the task blocks ENTRIES whose words overlap the new TITLE or TITLE + TASK text, best first.

	Similar: at least 2 shared title words that are half of the shorter title, or at least 3 shared words of title and
	text that are half of the shorter text."""
	new_title, new_all = _words(title), _words(title + " " + task)
	plain = lambda s: re.findall(r"\w+", s.lower())
	found = []
	for e in entries:
		old_title = _words(q_title(e))
		old_all = old_title | _words(_question_text(e, "Task"))
		best = 1.0 if plain(title) and plain(title) == plain(q_title(e)) else 0.0	# the same title, also a single word
		for a, b, need in ((new_title, old_title, 2), (new_all, old_all, 3)):
			shared = len(a & b)
			if shared >= need and shared * 2 >= min(len(a), len(b)):
				best = max(best, shared / min(len(a), len(b)))
		if best:
			found.append((-best, t_num(e), q_title(e)))
	return [(n, t) for _, n, t in sorted(found)[:limit]]


def editable_task_ids(imported_paused=False):
	"""Exclude previous work even after a task is paused, marked idle or reopened. With imported_paused a task that
	ledger-import read as PAUSED counts as not started."""
	ids = set()
	idle = ("open", "idle")
	for ev in ledger_events(False):
		if ev.get("kind") != "t" or not str(ev.get("id")).isdigit():
			continue
		n, event = int(ev["id"]), ev.get("event")
		if event == "add":
			status = q_field(ev.get("raw") or "", "Status")
			if not status or status.lower().startswith(idle + (("paused",) if imported_paused and ev.get("imported") else ())):
				ids.add(n)
		elif event in ("done", "prerelease", "reopen", "tokens", "spend", "check", "size") or (
			event == "status" and not str(ev.get("text")).lower().startswith(
				idle + (("paused",) if imported_paused and ev.get("imported") else ()))):
			ids.discard(n)
	# Progress-only starts do not emit a ledger status. Check the full history, not the UI's recent slice.
	db = os.path.join(M.STATE, "plugins", "task_progress", "task_progress.db")
	if ids and os.path.isfile(db):
		import sqlite3
		from contextlib import closing
		try:
			with closing(sqlite3.connect(M.P.sqlite_ro_uri(db), uri=True, timeout=2)) as conn:	# 10.8.1: encoded URI
				ids.difference_update(row[0] for row in conn.execute(
					"SELECT task_id FROM task_progress WHERE state != 'idle' OR progress_pct > 0 OR accumulated_seconds > 0 "
					"UNION SELECT task_id FROM task_progress_history WHERE state != 'idle' OR progress_pct > 0"))
		except sqlite3.Error:
			return set()
	return ids


def not_started_task_ids():
	"""Open or paused tasks without any recorded work: editable_task_ids() minus the tasks of a registered agent."""
	return editable_task_ids(imported_paused=True) - _agent_task_ids()


def _agent_task_ids():
	"""Task numbers that have an agent in the process registry or its archives."""
	return {int(str(t).lstrip("Tt")) for e in M._submod("task_trace")._all_procs() for t in e.get("tasks") or []
	        if str(t).lstrip("Tt").isdigit()}


def _amend_refusal(n):
	"""Message for a task that t-amend must not change."""
	return f"T{n} has already started or finished: t-amend only changes a task that is not started; add a new task with t-add"


def progress_states(include_terminal=False):
	"""{task id: state} for in_progress, review and blocked tasks, plus done and failed when requested."""
	db = os.path.join(M.STATE, "plugins", "task_progress", "task_progress.db")
	if not os.path.isfile(db):
		return {}
	import sqlite3
	from contextlib import closing
	try:
		with closing(sqlite3.connect(M.P.sqlite_ro_uri(db), uri=True, timeout=2)) as conn:
			return dict(conn.execute("SELECT task_id, state FROM task_progress WHERE state IN ('in_progress', 'review', 'blocked') "
			                         "OR (? AND state IN ('done', 'failed'))", (include_terminal,)))
	except sqlite3.Error:
		return {}


def _asks_author(ev):
	"""A fresh master prompt, including a reply that explicitly asks for a decision."""
	return bool(ev.get("text") and (ev["event"] == "reopen" or (ev["event"] == "reply" and ev.get("ask"))))


def question_threads(events):
	"""Return messages, topic and turn by Q number. Edits advance the revision without adding a message."""
	threads, raw_answers = {}, {}
	answers = _answer_records(events)
	for ev in events:
		if ev.get("kind") != "q" or not str(ev.get("id")).isdigit():
			continue
		n, action = int(ev["id"]), ev.get("event")
		if action in ("add", "ask") and n not in threads:
			if ev.get("raw_closed") and ev.get("raw"):
				raw_answers[n] = _question_text(ev["raw"], "Answer")
			threads[n] = {"starter": "author" if action == "ask" else "master", "messages": [],
			              "title": ev.get("title", ""), "project": ev.get("project"), "topic": ev.get("topic", ""), "revision": 0}
		elif n not in threads:
			continue
		elif action not in ("set", "edit", "reply", "followup", "answer", "superseded", "reopen", "close"):
			continue
		thread = threads[n]
		if M.PROJECTS:
			thread["project_id"] = ev.get("project_id", "home")
		if action in ("reply", "set", "edit") and ev.get("project"):
			thread["project"] = ev["project"]
		if action == "set" and "topic" in ev:
			thread["topic"] = ev["topic"]
		thread["revision"] += 1
		if action == "edit":
			if "title" in ev:
				thread["title"] = ev["title"]
			if "text" in ev:
				thread["messages"][-1]["text"] = ev["text"]
				if thread["messages"][-1]["side"] == "master":
					thread["master_revision"] = thread["revision"]
			continue
		if action == "set":
			continue
		if action == "close":
			thread["turn"] = "closed"
			continue
		side = "master" if action in ("add", "reply", "reopen", "superseded") else "author"
		text = ev.get("text", "")
		if action == "answer" and n in raw_answers:
			text = raw_answers.pop(n) or text
		elif action == "reopen" and not text:
			text = thread["messages"][-2]["text"] if len(thread["messages"]) >= 2 else thread["messages"][0]["text"]
		elif action == "superseded":
			text = "Superseded by Q%s" % ev.get("by")
		stamp = ev.get("ts") if not ev.get("imported") else None
		message = {"side": side, "time": stamp or ev.get("asked") or ev.get("date") or "", "text": text}
		if action == "answer" and ev.get("answer_id") in answers:
			state = answers[ev["answer_id"]]
			message["handled"] = bool(state.get("handled_by"))
			if message["handled"]:
				message.update(handled_by=state["handled_by"], handled_at=state["handled_at"])
		if ev.get("decision"):
			message["decision"] = ev["decision"]
		if action == "superseded":
			message["superseded"] = True
		thread["messages"].append(message)
		if side == "master" and action != "superseded":
			thread["master_revision"] = thread["revision"]
		if _asks_author(ev) or action in ("add", "reopen"):
			thread["turn"] = "author"
		elif action in ("ask", "followup") or (action == "answer" and thread["starter"] == "author"):
			thread["turn"] = "master"
		else:
			thread["turn"] = "answered" if action == "reply" else "closed"
	return threads


def _transcript(thread):
	"""Indent even field-like message lines so they cannot change the Markdown structure."""
	return "- Conversation:\n" + "".join("  %s %s\n    %s\n" % (
		m["side"].title(), m["time"], "\n    ".join(m["text"].splitlines())) for m in thread["messages"])


def _check_turn(ev, threads):
	"""Validate a write against the ledger read inside the append lock, including stale browser submissions."""
	n = ev["id"]
	thread = threads.get(n)
	action = ev["event"]
	author_started = thread and thread["starter"] == "author"
	allowed = {"reply": ("master",), "followup": ("author", "answered", "closed"), "close": ("author", "answered"),
	           "reopen": ("closed",), "answer": ("author",)}
	if author_started:
		allowed["reopen"] = ("answered", "closed")
	if (not thread or ev.pop("_revision", thread["revision"]) != thread["revision"]
	        or (action != "set" and (thread["turn"] not in allowed[action]
	                                 or (not author_started and action in ("reply", "followup", "close"))))):
		sys.exit(f"Q{n} changed or cannot accept {action} now. Read the latest conversation with master.py q-show {n}.")
	if action == "reply" or (action == "reopen" and author_started):
		if ev.get("project", thread["project"]) == PROJECT_UNDECIDED:
			sys.exit(f"Choose a project with q-reply {n} --project NAME or q-project {n} NAME first.")
		if "project" in ev and thread["project"] not in (None, PROJECT_UNDECIDED, ev["project"]):
			sys.exit(f"Q{n} already has a project. Check q-show {n} and use q-project {n} NAME to change it.")


def reply_hint(n, thread):
	"""Keep message and project text out of hook commands, including when the master must choose a project."""
	choose = " --project NAME" if thread["project"] == PROJECT_UNDECIDED else ""
	return (f"Author question Q{n} (revision {thread['revision']}): read master.py q-show {n}, "
	        f'reply with python3 -I {M.KIT_REL}/master.py q-reply {n}{choose} "response"')


def pending_questions():
	"""Pending master turns survive inbox acknowledgement and a change of master."""
	events = ledger_events(False)
	hints = [reply_hint(n, t) for n, t in question_threads(events).items() if t["turn"] == "master"]
	return hints + M._submod("agent_messages").reminders(events)


def chat_write(action, n=None, text="", project=None, revision=None, topic=None, *, ask=False, default=None, pictures=()):
	"""Write a message, close or change a project or topic. Notify the master of conversation and project updates."""
	if not ledger_mode():
		sys.exit("Conversations need the ledger. Run master.py ledger-import first.")
	ev = {"kind": "q", "event": action, "id": n}
	if action not in ("close", "set"):
		if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\0" in text:
			sys.exit("A message needs 1 to 4000 characters.")
		ev["text"] = text.strip()
	elif action == "close" and text:
		ev["text"] = text
	if ask:
		ev["ask"] = True
		_set_prompt_default(ev, default)
	if pictures and action in ("reply", "followup"):
		ev["pictures"] = _event_pictures(n, pictures)
	if revision is not None:
		ev["_revision"] = revision
	if topic is not None:
		ev["topic"] = M._submod("question_topics").topic_arg(topic)
	if action == "ask":
		ev.update(_named_home_owner(project))
		ev.update(title=ev["text"].splitlines()[0][:90], project=dashboard_task_project() if project is None else _project_arg(project))
		n = ledger_append([ev], new_kind="q")
		ev["id"] = n
	else:
		if (action == "set" and topic is None) or (action == "reply" and project is not None):
			ev["project"] = _project_arg(project)
		ledger_append([ev])
	_item_event_saved(ev)
	if action in ("ask", "followup") or (action == "set" and "project" in ev):
		try:
			if action == "set":
				notice = f"Q{n} project changed to {ev['project']} in the dashboard."
				if ev["project"] == PROJECT_UNDECIDED:
					notice += f" Choose a project with master.py q-project {n} NAME."
			else:
				turn = question_threads(ledger_events(False))[n]
				notice = reply_hint(n, turn) + f" (project: {turn['project']})"
			M.post("dashboard", notice, quiet=True, project_id=project_ids(ledger_events(False)).get(("q", str(n))))
		except OSError as ex:
			print(f"Q{n} saved. Inbox unavailable: {ex}", file=sys.stderr)
	print(f"Q{n} saved")
	if action == "reply" and not ask:
		tail = re.split(r"\n[ \t]*\n", ev["text"])[-1]
		options = M.q_options(tail)
		if "a" in options and "b" in options and re.search(r"\([b-e]\)\s*\S", tail.splitlines()[-1]):
			print(f"Hint: use q-reply {n} --ask to request a decision, or q-reopen {n} to ask with this reply.")
	return n


def question_bookmarks(events):
	"""Replay question bookmark flags independently of the conversation turns."""
	bookmarked = set()
	for ev in events:
		if ev["kind"] == "q" and ev["event"] == "bookmark" and str(ev["id"]).isdigit():
			if ev.get("bookmarked") is True:
				bookmarked.add(int(ev["id"]))
			else:
				bookmarked.discard(int(ev["id"]))
	return bookmarked


def set_question_bookmark(n, bookmarked):
	"""Set the durable bookmark without changing the revision, views or master inbox."""
	if not ledger_mode():
		sys.exit("Bookmarks need the ledger. Run master.py ledger-import first.")
	if type(bookmarked) is not bool:
		sys.exit("Bookmarked must be true or false.")
	ledger_append([{"kind": "q", "id": n, "event": "bookmark", "bookmarked": bookmarked}])


def set_question_read(n, read, revision=None):
	"""Mark the displayed master message revision as read, or clear its receipt."""
	if not ledger_mode():
		sys.exit("Read receipts need the ledger. Run master.py ledger-import first.")
	if type(read) is not bool:
		sys.exit("Read must be true or false.")
	if revision is None:
		thread = question_snapshot(archive_ids=(n,))[3].get(n)
		if not thread:
			sys.exit(f"Q{n} not found")
		revision = thread["revision"]
	ledger_append([{"kind": "q", "id": n, "event": "read", "_read": read, "_revision": revision}])


def _with_question_fields(block, fields):
	"""Apply only supplied title, project, prompt and default fields to a question view."""
	if "title" in fields:
		block = f"### Q{q_num(block)} | {fields['title']}\n" + block.partition("\n")[2]
	if "project" in fields:
		block = _with_project(block, fields["project"])
	if "text" in fields:
		line = "- Question: " + _task_text(fields["text"])
		block, replaced = re.subn(r"(?m)^- Question:.*(?:\n[ \t].*)*", lambda m: line, block, count=1)
		if not replaced:
			block = _insert_after_status(block, [line])
	if "default" in fields:
		line = f"- Default (OK =): {fields['default']}\n" if fields["default"] else ""
		block, replaced = re.subn(r"(?m)^- Default \(OK =\):.*\n?", lambda m: line, block, count=1)
		if line and not replaced:
			with_default = block.replace("\n- Status:", "\n" + line + "- Status:", 1)
			block = with_default if with_default != block else block + line
	return block


def _set_prompt_default(ev, default):
	"""Save a single-line default, expanding an option letter against the new prompt."""
	if default:
		default = default.strip()
		if len(default.splitlines()) > 1 or "\0" in default:
			sys.exit("Use a single line for --default")
		key = default.strip("()").lower()
		options = M.q_options(ev["text"])
		ev["default"] = f"({key}) " + " ".join(options[key].splitlines()) if key in options else default


def _new_prompt(block, ev, date):
	"""Apply the reopened prompt and default and update when it was last asked."""
	if not ev.get("text"):
		return block
	block = _with_question_fields(block, {"text": ev["text"], "default": ev.get("default")})
	return re.sub(r"(?m)^- Asked: (\S+) \(last: \S+\)$", lambda m: f"- Asked: {m[1]} (last: {date})", block)


def ledger_replay(kind, events, waits=None, active_waits=None, dependencies=None, announced=None, author=None, threads=None):
	"""(open blocks by id, closed blocks in closing order) of one kind, the same markdown entries the commands used to write.
	WAITS (a dict) receives {task number: (numbers it waits for, note, date)} of the open tasks with a t-block wait, free or not.
	ACTIVE_WAITS receives the unmet references and open questions for each task the wait currently blocks.
	DEPENDENCIES receives the current stored waits, including paused and satisfied waits. ANNOUNCED receives their released task IDs.
	AUTHOR receives the author-started conversations outside the open queue."""
	blocks, base, state, closed, rawc = {}, {}, {}, [], set()
	author_ids = set()
	waits = {} if waits is None else waits
	for ev in events:
		if kind == "t" and ev.get("kind") == "q" and _asks_author(ev):
			ref = "Q%s" % ev.get("id")
			for tid, (refs, _, _) in waits.items():
				if ref in refs:
					if tid in ev.get("skip_tasks", ()):
						refs.remove(ref)
					elif announced is not None:
						announced.discard(tid)
		if ev.get("event") == "watermark" or ev.get("kind") != kind:
			continue
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		d = ev.get("date") or str(ev.get("ts", ""))[:10]
		if kind == "q" and e == "ask" and n not in blocks:
			author_ids.add(n)
			state[n] = "chat"
			blocks[n] = _q_block(n, ev.get("title", ""), d, "-", "-", ev.get("text", ""), None, ev.get("project"), topic=ev.get("topic"))
		elif e == "add":
			if n in blocks:
				continue
			if kind == "q":
				blocks[n] = _q_block(n, ev.get("title", ""), ev.get("asked") or d, ev.get("board", "-"), ev.get("where", "-"), ev.get("text", ""), ev.get("default"), ev.get("project"), ev.get("task"), ev.get("pictures"), ev.get("topic"), ev.get("approval"))
			else:
				blocks[n] = _t_block(n, ev.get("title", ""), ev.get("added") or d, ev.get("source", "user"), ev.get("text", ""))
				if ev.get("on"):
					waits[n] = (list(ev["on"]), "", d)
			state[n] = "open"
			if ev.get("raw"):	# imported entry kept verbatim (ledger_import)
				blocks[n] = ev["raw"]
				if ev.get("raw_closed"):
					rawc.add(n)
		elif n not in blocks or e == "tokens":	# 10.2.0: tokens events are summed below (open and closed tasks)
			continue
		elif kind == "q" and e == "set":
			for state_blocks in (blocks, base):
				if n not in state_blocks:
					continue
				if ev.get("project"):
					state_blocks[n] = _with_project(state_blocks[n], ev["project"])
				if "topic" in ev:
					state_blocks[n] = _with_topic(state_blocks[n], ev["topic"])
		elif n in author_ids and e in ("reply", "reopen"):
			if ev.get("project"):
				blocks[n] = _with_project(blocks[n], ev["project"])
			if _asks_author(ev):
				blocks[n] = _new_prompt(blocks[n], ev, d)
				state[n] = "open"
		elif n in author_ids and e in ("followup", "answer", "close", "superseded"):
			state[n] = "chat"
		elif state[n] == "open":
			b = blocks[n]
			if kind == "q" and e == "asked":
				blocks[n] = re.sub(r"(?m)^- Asked: (\S+) \(last: \S+\)$", lambda m: f"- Asked: {m.group(1)} (last: {d})", b)
			elif kind == "q" and e == "edit":
				blocks[n] = _with_question_fields(b, ev)
			elif kind == "q" and e == "picture":
				blocks[n] = _with_pictures(b, ev.get("pictures") or [])
			elif kind == "t" and e == "status":
				waits.pop(n, None)
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {ev.get('text', '')} ({d})", b)
			elif kind == "t" and e == "block":
				if announced is not None:
					announced.discard(n)
				waits[n] = ([str(x) for x in ev.get("on") or []], str(ev.get("reason") or ""), d)
				if not is_held(b):	# a paused task stays paused; the wait shows when it is resumed
					blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: open ({d})", b)
			elif kind == "t" and e == "wait_release" and announced is not None:
				announced.add(n)
			elif kind == "t" and e in ("pause", "resume", "prerelease", "postrelease"):
				if e == "prerelease" or (e == "resume" and not is_held(b)):	# finished, or resumed by hand: the wait ends
					waits.pop(n, None)
				# A paused task stays open: its Status line reads PAUSED (+ reason); a pre-release task reads
				# "DONE, PRE-RELEASE" (+ note); resume restores "open".
				if e == "pause":
					note = "PAUSED" + (": " + str(ev["reason"]) if ev.get("reason") else "")
				elif e == "prerelease":
					note = PRERELEASE_STATUS + (": " + str(ev["reason"]) if ev.get("reason") else "")
				elif e == "postrelease":
					note = POSTRELEASE_STATUS + (": " + str(ev["reason"]) if ev.get("reason") else "")
				else:
					note = "open"
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {note} ({d})", b)
			elif kind == "t" and e == "amend":
				blocks[n] = _with_amendment(b, d, ev.get("text", ""))
			elif kind == "t" and e == "set":
				if "on" in ev:
					if announced is not None:
						announced.discard(n)
					waits.pop(n, None)
					if ev["on"]:
						waits[n] = (list(ev["on"]), "", d)
				if "title" in ev:
					b = f"### T{n} | {ev['title']}\n" + b.partition("\n")[2]
				if "text" in ev:
					b = re.sub(r"(?m)^- Task: .*(?:\n[ \t].*)*", lambda m: "- Task: " + _task_text(ev["text"]), b, count=1)
				blocks[n] = b
			elif n in rawc and e in ("answer", "superseded", "done"):	# verbatim closed entry: close it unchanged
				rawc.discard(n)
				base[n] = _raw_open_form(kind, b)
				state[n] = "closed"
				closed.append(n)
			elif kind == "q" and e in ("answer", "superseded"):
				text = ev.get("text", "") if e == "answer" else f"superseded by Q{ev.get('by')}"
				base[n] = b
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: answered {d}", b).rstrip("\n") + f"\n- Answer: {_task_text(text)}\n"
				state[n] = "closed"
				closed.append(n)
			elif kind == "t" and e == "done":
				waits.pop(n, None)
				base[n] = b
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: done {d}", b).rstrip("\n") + f"\n- Result: {ev.get('text', '')}\n"
				state[n] = "closed"
				closed.append(n)
		elif e == "reopen" and n in base:
			# A task returns to the queue, not to a prior "doing" or "review" status.
			blocks[n] = _raw_open_form(kind, base[n]) if kind == "t" else _new_prompt(base[n], ev, d)
			state[n] = "open"
			closed.remove(n)
	if waits:	# BLOCKED is derived from unmet dependencies
		busy, open_questions = _open_numbers(events, blocks, state, waits)
		owners = project_ids(events) if M.PROJECTS else {}
		for n, (on, note, d) in waits.items():
			left = [x for x in on if busy(x)]
			questions = [int(ref[1:]) for ref in left if ref in open_questions]
			if dependencies is not None:
				dependencies[n] = {"on": on, "remaining": left, "questions": questions,
				                   "answered": [int(ref[1:]) for ref in on if ref not in left and re.fullmatch(r"Q[0-9]+", ref)],
				                   "paused": is_paused(blocks[n]) or is_postrelease(blocks[n])}
				if M.PROJECTS:
					dependencies[n]["project_id"] = owners.get(("t", str(n)), "home")
			if left and not is_held(blocks[n]):
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {WAIT_STATUS}{', '.join(left)}{': ' + note if note else ''} ({d})", blocks[n])
				if active_waits is not None:
					active_waits[n] = {"remaining": left, "questions": questions}
	# 10.2.0: "- Tokens:" / "- Created:" / "- Ledger:" lines after the Status line, only for items with such data (others byte-identical)
	if kind == "t":
		spans, summ, facts = task_spans(events), task_token_summary(events), task_facts(events)
		for n in blocks:
			lines = (["- Tokens: " + tokens_note(summ[n], span_text(spans.get(n), view=True))] if n in summ else [])
			if n in waits and waits[n][0]:
				lines.append("- After: " + ", ".join(waits[n][0]))
			project = facts.get(n, {}).get("project")
			if project:
				blocks[n] = _with_project(blocks[n], project)
			if facts.get(n, {}).get("only_provider"):
				lines.append("- Only provider: " + facts[n]["only_provider"])
			ft = task_facts_text(facts[n]) if n in facts else ""
			blocks[n] = _insert_after_status(blocks[n], lines + (["- Ledger: " + ft] if ft else []))
	else:
		for ev in events:	# pictures named by a reply, reopen, edit or follow-up belong to the question like q-picture ones
			if ev.get("kind") == "q" and ev.get("event") in ("reply", "reopen", "edit", "followup") and ev.get("pictures"):
				n = int(ev["id"]) if str(ev.get("id")).isdigit() else None
				if n in blocks:
					blocks[n] = _with_pictures(blocks[n], ev["pictures"], ev.get("replace_pictures"))
		facts = q_facts(events)
		if threads is None:
			threads = question_threads(events) if author is not None or any(
				ev.get("kind") == "q" and (ev["event"] == "reopen" or _asks_author(ev)) for ev in events) else {}
		for n in blocks:
			if n in author_ids:
				if state[n] == "chat":
					if author is None:
						continue
					thread = threads[n]
					status = {"master": "Waiting for master", "answered": "Answered", "closed": "Closed"}[thread["turn"]]
					blocks[n] = _with_question_fields(blocks[n], {"text": thread["messages"][0]["text"], "default": None})
					blocks[n] = blocks[n].replace("\n- Status: open\n", f"\n- Status: {status}\n")
				blocks[n] += _transcript(threads[n])
			elif n in threads and len(threads[n]["messages"]) > 2:
				blocks[n] += _transcript(threads[n])
			if n in facts and facts[n]["prov"].get("task") and not q_field(blocks[n], "Tasks"):
				blocks[n] = _with_tasks(blocks[n], facts[n]["prov"]["task"])
			if n in facts:
				ct, ft = q_created_text(facts[n]), q_facts_text(facts[n])
				blocks[n] = _insert_after_status(blocks[n], (["- Created: " + ct] if ct else []) + (["- Ledger: " + ft] if ft else []))
	if M.PROJECTS:
		owners = project_ids(events)
		for n in blocks:
			blocks[n] = _with_project_id(blocks[n], owners.get((kind, str(n)), "home"))
	if author is not None:
		author.update({n: block for n, block in blocks.items() if state[n] == "chat"})
	return [blocks[n] for n in sorted(blocks) if state[n] == "open"], [blocks[n] for n in closed]


def _with_project_id(block, key):
	"""Expose routing separately from any display label in a generated view."""
	return block.replace("\n", "\n- Project ID: " + key + "\n", 1)


def _open_numbers(events, blocks, state, waits):
	"""Return the dependency predicate and open question references. A task dependency lasts until pre-release or closure.
	A number without events counts as closed when it was archived (watermark), else as open."""
	questions = {"Q%d" % q_num(b) for b in ledger_replay("q", events)[0]}
	known = {"%s%s" % (str(ev.get("kind")).upper(), ev.get("id")) for ev in events if ev.get("event") in ("add", "ask")}
	marks = {str(ev.get("kind")).upper(): int(_num(ev.get("max_id"))) for ev in events if ev.get("event") == "watermark"}
	version = _release_version(M.kit_version()) if any(ref.startswith("version ") for refs, _, _ in waits.values() for ref in refs) else None

	def is_open(ref):
		"""True while REF is open or its minimum kit version is unmet."""
		if ref.startswith("version "):
			target = _release_version(ref[8:])
			return target is None or version is None or version < target
		n = int(ref[1:]) if ref[1:].isdigit() else 0
		if ref not in known:
			return n > marks.get(ref[:1], 0)
		return ref in questions if ref[0] == "Q" else state.get(n) == "open" and not is_prerelease(blocks[n])
	return is_open, questions


def question_task_waits(dependencies=None):
	"""Map each open question to its waiting tasks and the dependencies that would remain after answering it."""
	if dependencies is None:
		dependencies = {}
		t_load(dependencies=dependencies)
	result = {}
	for n, wait in sorted(dependencies.items()):
		for q in wait["questions"]:
			result.setdefault(q, []).append({"task_id": n, "remaining": [ref for ref in wait["remaining"] if ref != f"Q{q}"],
			                                "paused": wait["paused"], **({"project_id": wait["project_id"]} if "project_id" in wait else {})})
	return result


def archived_question_paths():
	"""Return the monthly ledger archive paths in replay order."""
	import glob
	pattern = os.path.join(os.path.dirname(ledger_path()), "archive", "ledger-*.jsonl")
	return sorted(glob.glob(pattern))


def archived_question_events(ids=None):
	"""Read archived question events, optionally limited to the given IDs."""
	return [ev for path in archived_question_paths() for _, ev, _ in read_jsonl(path, _is_event)
	        if ev is not None and ev.get("kind") == "q" and str(ev["id"]).isdigit()
	        and (ids is None or int(ev["id"]) in ids)]


def archived_questions(ids, threads=None):
	"""Read the requested closed question blocks from the monthly ledger archives."""
	if not ids:
		return {}
	events = archived_question_events(ids)
	if threads is not None:
		threads.update(question_threads(events))
	return {q_num(block): block for block in ledger_replay("q", events)[1]}


def _question_releases(old, closing):
	"""Find open tasks whose wait includes questions and becomes fully satisfied by this ledger write."""
	before, after, announced = {}, {}, set()
	ledger_replay("t", old, dependencies=before, announced=announced)
	if not before:
		return {}
	events = old + closing
	ledger_replay("t", events, dependencies=after)
	releases = {n: dict(wait, announce=n not in announced) for n, wait in after.items()
	            if n in before and before[n]["remaining"] and not wait["remaining"] and wait["answered"]}
	if releases:
		questions = {q_num(block): block for block in ledger_replay("q", events)[1]}
		replies = {ev["id"]: ev.get("text") for ev in closing if ev["kind"] == "q" and ev["id"] not in questions}
		missing = {q for wait in releases.values() for q in wait["answered"] if q not in questions}
		questions.update(archived_questions(missing))
		for wait in releases.values():
			wait["answers"] = {}
			for q in wait["answered"]:
				match = re.search(r"(?m)^- Answer: (.*(?:\n[ \t].*)*)", questions.get(q, ""))
				wait["answers"][q] = " ".join((match[1] if match else replies.get(q) or "closed").split())
	return releases


def _finish_question_releases(releases, released_at):
	"""Clear stale progress blocks and post the answers for each newly released wait."""
	import sqlite3
	from contextlib import closing
	path = os.path.join(M.STATE, "plugins", "task_progress", "task_progress.db")
	if os.path.isfile(path):
		try:
			with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
				conn.executemany("UPDATE task_progress SET state='idle' WHERE task_id=? AND state='blocked' AND updated_at<=?",
				                 [(n, released_at) for n in releases])
		except sqlite3.Error as ex:
			print(f"WARNING: could not clear released task progress: {ex}", file=sys.stderr)
	states = progress_states(include_terminal=True)
	providers = task_only_providers()
	for n, wait in sorted(releases.items()):
		if not wait["announce"]:
			continue
		answers = ", ".join(f"Q{q} -> {answer or 'closed'}" for q, answer in wait["answers"].items())
		if wait["paused"]:
			next_step = "stays paused"
		elif n in states:
			next_step = "progress is " + states[n].replace("_", " ")
		elif providers.get(n) and task_block_reason(providers[n], n):
			next_step = f"waits for provider {providers[n]}"
		else:
			next_step = "start it"
		try:
			M.post("task-wait", f"T{n} is free: {answers}; {next_step}", quiet=True, project_id=wait.get("project_id", "home"))
		except OSError as ex:
			print(f"WARNING: could not post release of T{n}: {ex}", file=sys.stderr)


def _raw_open_form(kind, b):
	"""The open form of a verbatim closed entry (for reopen): result line dropped, status open."""
	if kind == "q":
		b = re.sub(r"(?m)^- Answer: .*(?:\n[ \t].*)*\n?", "", b)
		return re.sub(r"(?m)^- Status: .*$", "- Status: open", b)
	b = re.sub(r"(?m)^- Result: .*\n?", "", b)
	m = re.search(r"(?m)^- Added: (\S+)", b)
	return re.sub(r"(?m)^- Status: .*$", lambda mm: "- Status: open (%s)" % (m.group(1) if m else time.strftime("%Y-%m-%d")), b)


def _read_markdown(path):
	"""Return the text of a questions/tasks markdown file with CRLF line ends (an editor or a checkout on Windows) turned into LF."""
	with _open_read(path, newline="", encoding="utf-8") as f:
		return f.read().replace("\r\n", "\n")


def _view_head(path, default):
	"""Return the part of a markdown view above its "## Open" heading (`default` when the view does not exist)."""
	try:
		return _read_markdown(path).partition("\n## Open\n")[0].rstrip("\n") + "\n"
	except FileNotFoundError:
		return default


def _sha_file(path):
	"""Return the SHA-256 hex digest of a file's bytes, or None when the file does not exist."""
	import hashlib
	try:
		with _open_read(path, "rb") as f:
			return hashlib.sha256(f.read()).hexdigest()
	except FileNotFoundError:
		return None


def _views_file():
	"""Return the file that stores the hashes of the generated markdown views."""
	return ledger_path() + ".views.json"


def view_check(kind):
	"""Warn (once per command) when a markdown view was edited by hand since it was last generated."""
	path = q_path() if kind == "q" else t_path()
	known = M._read_json(_views_file(), {}).get(os.path.abspath(path))
	cur = _sha_file(path)
	if known and cur and cur != known and ("view", path) not in _LEDGER_WARNED:
		_LEDGER_WARNED.add(("view", path))
		print(f"WARNING: {rel_repo(path)} was edited by hand; it is a view of the ledger and the next q-*/t-* write regenerates it "
		      f"(your copy is kept as {os.path.basename(path)}.hand-edit.bak). Use the q-*/t-* commands, not the editor.", file=sys.stderr)


def write_view(kind):
	"""Atomically regenerate the markdown view from the ledger under the co-located ledger flock."""
	def _do_write():
		"""Regenerate the view file of KIND from the ledger (keeps a backup copy when the file was edited by hand)."""
		path, headdef, tail = (q_path(), Q_HEAD, "Answered") if kind == "q" else (t_path(), T_HEAD, "Done")
		events = ledger_events()
		author = {} if kind == "q" else None
		opn, closed = ledger_replay(kind, events, author=author)
		text = _view_head(path, headdef) + "\n## Open\n\n" + "\n".join(opn) + f"\n## {tail}\n\n" + "\n".join(closed)
		if author:
			text += "\n## From author\n\n" + "\n".join(author.values())
		views = M._read_json(_views_file(), {})
		key = os.path.abspath(path)
		cur = _sha_file(path)
		if views.get(key) and cur and cur != views[key]:
			view_check(kind)
			shutil.copyfile(path, path + ".hand-edit.bak")
		_atomic_write_bytes(path, text.encode("utf-8"))
		views[key] = _sha_file(path)
		_atomic_write_bytes(_views_file(), (json.dumps(views, indent=1) + "\n").encode("utf-8"))
	_with_ledger_lock(_do_write)
	if kind == "q" and any(ev.get("kind") == "t" and ev.get("on") for ev in ledger_events(False)):	# tasks wait for questions: their Status follows
		write_view("t")


def ledger_hint():
	"""Markdown present, ledger missing: one hint line."""
	if not os.path.exists(ledger_path()) and (os.path.exists(q_path()) or os.path.exists(t_path())):
		print("LEDGER: questions/tasks markdown exists but there is no ledger (%s): run `master.py ledger-import` once "
		      "(keeps backups; until then the markdown files are edited directly)" % rel_repo(ledger_path()), file=sys.stderr)


def _field_date(e, name):
	"""Return the first YYYY-MM-DD date in the field NAME of the entry E, or None."""
	m = re.search(r"(\d{4}-\d{2}-\d{2})", q_field(e, name))
	return m.group(1) if m else None


def ledger_import():
	"""Seed the ledger from the existing markdown files (one add + the state events per item, "imported": true). No-op when the
	ledger already has events. Backups: <file>.pre-ledger.bak."""
	if ledger_events(False):
		print("ledger already has events: nothing imported")
		return
	if not (os.path.exists(q_path()) or os.path.exists(t_path())):
		print("no questions/tasks markdown to import")
		return
	evs = []
	files = [p for p in (q_path(), t_path()) if os.path.exists(p)]
	for p in files:
		if not os.path.exists(p + ".pre-ledger.bak"):
			shutil.copyfile(p, p + ".pre-ledger.bak")
	_, qo, qa = _legacy_q_load()
	for e in sorted(qo + qa, key=q_num):
		n = q_num(e)
		a, l = q_asked_dates(e)
		evs.append({"kind": "q", "id": n, "event": "add", "title": q_title(e), "board": q_field(e, "Board"), "where": q_field(e, "Where"),
		            "asked": a if a != "?" else None, "text": _question_text(e), "default": M.q_default(e) or None, "imported": True})
		if q_attached_pictures(e):
			evs[-1]["pictures"] = q_attached_pictures(e)
		if q_field(e, "Topic"):
			evs[-1]["topic"] = q_field(e, "Topic")
		if a != "?" and l != a:
			evs.append({"kind": "q", "id": n, "event": "asked", "date": l, "imported": True})
	for e in qa:	# closing events in the order of the Answered section, so the regenerated view keeps that order
		evs.append({"kind": "q", "id": q_num(e), "event": "answer", "date": _field_date(e, "Status"), "text": q_field(e, "Answer"), "imported": True})
	_, to, td = _legacy_t_load()
	for e in sorted(to + td, key=t_num):
		n = t_num(e)
		evs.append({"kind": "t", "id": n, "event": "add", "title": q_title(e), "added": _field_date(e, "Added"), "source": q_field(e, "Source"),
		            "text": q_field(e, "Task"), "project": q_field(e, "Project") or None, "imported": True})
		st = q_field(e, "Status")
		if e not in td:
			m = re.match(r"(.*) \((\d{4}-\d{2}-\d{2})\)$", st)
			if m and not (m.group(1) == "open" and m.group(2) == _field_date(e, "Added")):
				evs.append({"kind": "t", "id": n, "event": "status", "date": m.group(2), "text": m.group(1), "imported": True})
	for e in td:
		evs.append({"kind": "t", "id": t_num(e), "event": "done", "date": _field_date(e, "Status"), "text": q_field(e, "Result"), "imported": True})
	# an entry the add/state events cannot rebuild byte for byte (sub-bullet lines, trailing blank lines) keeps its text verbatim in the add event
	orig = {("q", q_num(e)): (e, e in qa) for e in qo + qa}
	orig.update({("t", t_num(e)): (e, e in td) for e in to + td})
	for key, (e, is_closed) in orig.items():
		mine = [x for x in evs if (x["kind"], x["id"]) == key]
		o, c = ledger_replay(key[0], mine)
		if (o + c + [""])[0] != e:
			mine[0]["raw"] = e
			if is_closed:
				mine[0]["raw_closed"] = True
	before = {p: _read_markdown(p) for p in files}
	if evs:
		ledger_append(evs)
	else:
		master_only_write(rel_repo(ledger_path()))
		os.makedirs(os.path.dirname(ledger_path()) or ".", exist_ok=True)
		open(ledger_path(), "ab").close()	# an empty ledger switches the project to ledger mode
	for k in ("q", "t"):
		p = q_path() if k == "q" else t_path()
		if p in before:
			write_view(k)
			if _read_markdown(p) != before[p]:
				print(f"WARNING: {rel_repo(p)} differs from the old file after the import "
				      f"(the entries could not be rebuilt exactly); the old file is {os.path.basename(p)}.pre-ledger.bak", file=sys.stderr)
	print(f"imported {len(evs)} event(s) into {rel_repo(ledger_path())}; backups: *.pre-ledger.bak")


def item_history(kind, n):
	"""Print every ledger event of the question or task N of KIND."""
	evs = [e for e in ledger_events() if e.get("kind") == kind and str(e.get("id")) == str(n)]
	if not evs:
		print(f"no events for {kind.upper()}{n}")
		return
	for e in evs:
		rest = " ".join(f"{k}={str(v)[:120]}" for k, v in e.items() if k not in ("ts", "session", "kind", "id", "event"))
		print(f"{e.get('ts')} [{e.get('session')}] {kind.upper()}{n} {e.get('event')} {rest}".rstrip())
	if kind == "t":	# 10.2.0: token/time total of the task (when it has tokens events) and its open time
		s = task_token_summary(evs).get(int(n))
		sp = span_text(task_spans(evs).get(int(n)))
		if s:
			print(f"T{n} tokens: {tokens_note(s, sp)}")
		elif sp:
			print(f"T{n} {sp}")
	if kind == "q":	# 10.2.0: provenance of the question (only when recorded)
		pv = q_provenance(evs)
		if pv:
			print(f"Q{n} created: {pv}")


def item_show(kind, n):
	"""t-show / q-show: one task or question in full (open or done) plus its last 3 ledger events."""
	active_waits = {}
	head, opn, done = (t_load(active_waits) if kind == "t" else q_load())
	num = t_num if kind == "t" else q_num
	found = [e for e in list(opn) + list(done) if num(e) == int(n)]
	if kind == "q" and not found:
		block = conversations()[1].get(int(n)) or archived_questions({int(n)}).get(int(n))
		if block:
			found.append(block)
	if not found:
		sys.exit(f"{kind.upper()}{n} not found (see {kind}-list --all)")
	block = _display_task_block(found[0], active_waits.get(int(n))) if kind == "t" else found[0]
	print(block.rstrip("\n"))
	if kind == "q":
		names = _picture_names(found[0])
		if names:
			print("  Pictures: " + names)
		if ledger_mode():
			thread = question_snapshot(archive_ids=(int(n),))[3][int(n)]
			print("  Read status: " + {True: "Read", False: "Unread", None: "No master message"}[thread["read"]])
		if ledger_mode() and q_field(block, "Topic"):
			export = M._submod("question_topics").show(int(n))
			if export:
				print("  " + export)
	if kind == "t":	# 10.10.0: open questions that come from or block this task
		qids = set(task_facts(ledger_events(False)).get(int(n), {}).get("q", [])) if ledger_mode() else set()
		_h, qopen, _a = q_load()
		for e in qopen:
			if int(n) in [int(x) for x in re.findall(r"T(\d+)", q_field(e, "Tasks") or "")]:
				qids.add(q_num(e))
		openq = sorted(q_num(e) for e in qopen if q_num(e) in qids)
		if openq:
			print("  Open questions: " + ", ".join("Q%d" % x for x in openq))
	if ledger_mode():
		evs = [e for e in ledger_events(False) if e.get("kind") == kind and str(e.get("id")) == str(n)]
		for e in evs[-3:]:
			rest = " ".join(f"{k}={str(v)[:80]}" for k, v in e.items() if k not in ("ts", "session", "kind", "id", "event"))
			print(f"  {e.get('ts')} {e.get('event')} {rest}".rstrip())


# ---- task tokens (10.2.0) ----
# Tokens spent on a task are "tokens" events of kind "t" in the ledger: {"kind": "t", "id": N, "event": "tokens", "tokens": share,
# "date", "agent"?, "model"?, "agent_kind"?, "note"?, "total"? + "split"? (when one count was split over several tasks)}. Written by
# `agent-done` (tasks linked with `brief/agent-add --task` or `agent-done --task`) and `t-tokens`. One count over K tasks is split
# evenly (integer shares, the remainder to the first task), so the task totals add up to the agent totals. Views show
# `- Tokens: 1.2M (3 agents)` after the Status line of a task with tokens; entries without tokens events are unchanged.
def parse_tasks(s):
	"""'3,T5 7' -> [3, 5, 7] (order kept, duplicates dropped); exits 2 on a bad item."""
	out = []
	for x in re.split(r"[,\s]+", str(s or "").strip()):
		if not x:
			continue
		v = x[1:] if x[:1] in "Tt" else x
		if not v.isdigit() or int(v) < 1:
			sys.stderr.write(f"usage: --task N[,N] (task numbers, e.g. 3 or T3,T5)\n  missing or wrong: {x}\n")
			sys.exit(2)
		if int(v) not in out:
			out.append(int(v))
	return out


def parse_count(v, allow_negative=False):
	"""Token count: 1200, 1,200, 1_200, 340k, 1.2M -> int; exits 2 otherwise. ALLOW_NEGATIVE (10.8.1, t-tokens corrections): -150k."""
	s = str(v).strip().replace(",", "").replace("_", "")
	m = re.match(r"^(-?)(\d+(?:\.\d+)?)([kKmM]?)$", s)
	if not m or (m.group(1) and not allow_negative):
		sys.stderr.write(f"usage: token count as a number (1200, 340k, 1.2M)\n  missing or wrong: {v}\n")
		sys.exit(2)
	n = int(round(float(m.group(2)) * {"": 1, "k": 1000, "m": 1000000}[m.group(3).lower()]))
	return -n if m.group(1) else n


def agent_key(name):
	"""10.8.1: agent/job name without a trailing -YYYYMMDD date, lower case: 't81-kit-fix-20261214' and 't81-kit-fix' are the same agent."""
	return re.sub(r"-\d{8}$", "", str(name or "").strip().lower())


def tasks_with_agent_tokens(tasks, agent, events=None):
	"""10.8.1: the TASKS that already hold a (non-correction) "tokens" event of AGENT (dated/undated job names match)."""
	key = agent_key(agent)
	if not key:
		return []
	evs = ledger_events(False) if events is None else events
	have = {int(e["id"]) for e in evs if e.get("kind") == "t" and e.get("event") == "tokens" and str(e.get("id")).isdigit()
	        and not e.get("correction") and e.get("tokens") is not None and agent_key(e.get("agent")) == key}
	return [n for n in tasks if n in have]


def fmt_tokens(n):
	"""Format a token count compactly (`1.2M`, `340k`, `999`)."""
	n = int(n)
	if n >= 999500:
		return "%.1fM" % (n / 1e6)
	if n >= 1000:
		return "%dk" % int(n / 1000.0 + 0.5)	# half up (2500 -> 3k)
	return str(n)


def parse_seconds(v):
	"""Duration: 90 (seconds), 45s, 30m, 1.5h, 2h10m, 1d4h -> int seconds; exits 2 otherwise."""
	s = str(v).strip().lower()
	if re.match(r"^\d+(\.\d+)?$", s):
		return int(round(float(s)))
	parts = re.findall(r"(\d+(?:\.\d+)?)([dhms])", s)
	if not parts or "".join(a + b for a, b in parts) != s:
		sys.stderr.write(f"usage: duration as seconds or 45s / 30m / 1.5h / 2h10m / 1d4h\n  missing or wrong: {v}\n")
		sys.exit(2)
	return int(round(sum(float(a) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[b] for a, b in parts)))


def fmt_dur(sec):
	"""45s, 12m, 2h10m, 1d4h."""
	sec = max(int(sec), 0)
	if sec < 60:
		return f"{sec}s"
	m = sec // 60
	if m < 60:
		return f"{m}m"
	h, m = divmod(m, 60)
	if h < 24:
		return f"{h}h{m}m" if m else f"{h}h"
	d, h = divmod(h, 24)
	return f"{d}d{h}h" if h else f"{d}d"


def _epoch(s):
	"""'YYYY-MM-DDTHH:MM:SS', 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD' -> epoch seconds, else None; local time unless a UTC offset (+HH:MM) follows."""
	s = str(s or "").strip().replace("T", " ")
	m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)([+-])(\d\d):(\d\d)$", s)
	if m:
		try:
			off = (int(m.group(3)) * 60 + int(m.group(4))) * 60
			return float(calendar.timegm(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")) - (off if m.group(2) == "+" else -off))
		except ValueError:
			return None
	for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
		try:
			return time.mktime(time.strptime(s[:len(time.strftime(f, time.localtime(0)))], f))
		except Exception:
			continue
	return None


def task_spans(events):
	"""{task number: {"start", "end" (None while open), "since" (date)}} from add/done/reopen events of kind "t". Real timestamps
	(`ts`) for live events, the recorded dates for imported ones."""
	sp = {}
	for ev in events:
		if ev.get("kind") != "t":
			continue
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		if e == "add" and n not in sp:
			t = None if ev.get("imported") else _epoch(ev.get("ts"))
			t = t if t is not None else _epoch(ev.get("added") or str(ev.get("ts", ""))[:10])
			if t is not None:
				sp[n] = {"start": t, "end": None, "since": time.strftime("%Y-%m-%d", time.localtime(t))}
		elif n in sp and e == "done":
			t = None if ev.get("imported") else _epoch(ev.get("ts"))
			sp[n]["end"] = t if t is not None else _epoch(ev.get("date") or str(ev.get("ts", ""))[:10])
		elif n in sp and e == "reopen":
			sp[n]["end"] = None
	return sp


def span_text(sp, view=False, now=None):
	"""'open 1d4h' (open -> done, or open so far), 'open since YYYY-MM-DD' (view of an open task: no text that changes by itself)."""
	if not sp:
		return ""
	if sp.get("end") is not None:
		return "open " + fmt_dur(sp["end"] - sp["start"])
	return ("open since " + sp["since"]) if view else ("open " + fmt_dur((now or time.time()) - sp["start"]))


def tokens_note(s, span=""):
	"""'1.2M, agent time: 2h10m (3 agents, 1 manual), open 1d4h; models: claude-opus-5-5 1.1M, ? 100k' from one task_token_summary
	entry (the models part only when an event names a model; '?' = events without one)."""
	ag, man = s["agents"], s["manual"]
	parts = ([f"{len(ag)} agent{'s' if len(ag) != 1 else ''}"] if ag else []) + ([f"{man} manual"] if man else [])
	atime = ", agent time: " + fmt_dur(s["seconds"]) if s["seconds"] else ""
	if s.get("elapsed") and s.get("active") is not None and s["active"] < s["elapsed"]:
		atime += f" [elapsed {fmt_dur(s['elapsed'])}, active {fmt_dur(s['active'])}]"	# union of overlapping agents; idle gaps removed
	head = fmt_tokens(s["tokens"]) + atime
	models = s.get("models") or {}
	mtxt = ("; models: " + ", ".join(f"{m} {fmt_tokens(t)}" for m, t in sorted(models.items(), key=lambda kv: (-kv[1], kv[0])))
	        if any(m != "?" for m in models) else "")
	return f"{head} ({', '.join(parts)})" + (", " + span if span else "") + mtxt


IDLE_GAP_SECONDS = 600	# 10.7.2: a gap without activity longer than this is idle (not active) time


def merge_intervals(iv):
	"""Union of [start, end] epoch pairs (overlapping agents are counted once)."""
	out = []
	for a, b in sorted(x for x in iv if x[1] > x[0]):
		if out and a <= out[-1][1]:
			out[-1][1] = max(out[-1][1], b)
		else:
			out.append([a, b])
	return out


def active_seconds(interval, activity, idle=IDLE_GAP_SECONDS):
	"""Active seconds of one [start, end] interval: gaps between consecutive activity points (start, end included) longer than IDLE
	are dropped. None when no activity point lies inside (nothing to measure from; never estimated)."""
	a, b = interval
	pts = sorted(t for t in activity if a < t < b)
	if not pts:
		return None
	pts = [a] + pts + [b]
	return int(sum(y - x for x, y in zip(pts, pts[1:]) if y - x <= idle))


def status_activity(agent):
	"""Epoch times of the '- YYYY-MM-DD HH:MM' milestone lines in the agent's status file (best effort, [] when missing).
	10.8.1: the status file registered for the agent (procs.json "status", e.g. docs/agent-status/<job>-YYYYMMDD.md) first, then
	<status_dir>/<agent>.md."""
	for path in _status_paths(agent):
		try:
			with open(path) as f:
				return [t for t in (_epoch(m.group(1)) for m in re.finditer(r"^- (\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?)", f.read(), re.M)) if t]
		except Exception:
			continue
	return []


_STATUS_PATHS = {}


def _status_paths(agent):
	"""Candidate status files of AGENT (registry lookups cached for 60 s per agent name)."""
	key = str(agent)
	hit = _STATUS_PATHS.get(key)
	if hit and time.time() - hit[0] < 60:
		return hit[1]
	out = []
	try:
		for e in reversed(M.read_procs()):
			if e.get("kind") == "agent" and key in (e.get("agent"), e.get("agent_id")) and e.get("status"):
				p = e["status"]
				p = p if os.path.isabs(p) else os.path.join(M.REPO, p)
				if p not in out:
					out.append(p)
	except Exception:
		pass
	out.append(os.path.join(M.REPO, M.TOOLING.get("status_dir", "docs/agent-status"), key + ".md"))
	_STATUS_PATHS[key] = (time.time(), out)
	return out


def task_token_summary(events, cut=None):
	"""{task number: {"tokens", "seconds", "agents" (set of names), "manual" (entries without an agent)}} from the "tokens" events of
	kind "t". cut: 'YYYY-MM-DD HH:MM:SS', only events from then on."""
	out = {}
	for ev in events:
		if ev.get("kind") != "t" or ev.get("event") != "tokens":
			continue
		if cut and str(ev.get("ts", "")).replace("T", " ") < cut:
			continue
		try:
			n, t, sec = int(ev["id"]), int(ev.get("tokens") or 0), int(ev.get("seconds") or 0)
		except Exception:
			continue
		s = out.setdefault(n, {"tokens": 0, "seconds": 0, "agents": set(), "manual": 0, "models": {}})
		s["tokens"] += t
		s["seconds"] += sec
		mk = ev.get("model_id") or ev.get("model") or "?"
		s["models"][mk] = s["models"].get(mk, 0) + t
		if ev.get("agent"):
			s["agents"].add(ev["agent"])
		else:
			s["manual"] += 1
		end = _epoch(ev.get("ts"))
		if end and sec > 0:
			s.setdefault("intervals", []).append([end - sec, end])
			s.setdefault("activity", [])
			if ev.get("agent"):	# only real activity (status-file milestones) counts; a token event end is not activity
				s["activity"].extend(status_activity(ev["agent"]))
	for s in out.values():
		union = merge_intervals(s.get("intervals", []))
		if union:
			s["elapsed"] = int(sum(b - a for a, b in union))
			act = [active_seconds(u, s.get("activity", [])) for u in union]
			if all(x is not None for x in act):
				s["active"] = sum(act)
	return out


def task_token_rows(cut=None, metric="tokens", project_id=None):
	"""[(task number, value, note, title)] by METRIC (tokens | time = agent seconds), biggest first; [] without tokens events."""
	try:
		if not os.path.exists(ledger_path()):
			return []
		evs = ledger_events(False)
	except Exception:
		return []
	titles = {int(e["id"]): e.get("title", "") for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	if project_id:
		evs = [e for e in evs if e.get("project_id", "home") == project_id]
	sp = task_spans(evs)
	key = "seconds" if metric == "time" else "tokens"
	s = task_token_summary(evs, cut)
	return sorted(((n, v[key], tokens_note(v, span_text(sp.get(n))), titles.get(n, "")) for n, v in s.items()), key=lambda r: (-r[1], r[0]))


def task_token_lines(rows, limit=10):
	"""Return up to LIMIT formatted rows (task number, note, title) of the token table ROWS."""
	return [f"T{n:<4d} {note:40s} {title}".rstrip() for n, _, note, title in rows[:limit]]


def task_tokens_add(tasks, tokens, agent=None, model=None, agent_kind=None, note=None, strict=True, seconds=None, skip_recorded=False):
	"""Append "tokens" events for TASKS (tokens and seconds split evenly), regenerate the tasks view, fire t_tokens per task. tokens
	or seconds may be None (not known). strict (t-tokens): refusals exit; not strict (agent-done): a warning line and nothing written.
	10.8.1: a negative TOKENS is a correction record (needs NOTE; event field "correction"). skip_recorded (agent-done): when any of
	TASKS already holds a tokens record of the same agent (t-tokens --agent, dated or undated job name), nothing is added again."""
	def refuse(text):
		"""Exit with TEXT in strict mode, otherwise print it as a warning."""
		if strict:
			sys.exit(text)
		print("WARNING: " + text, file=sys.stderr)
	hint = "`master.py t-tokens %s %d%s%s`" % (",".join(str(n) for n in tasks), tokens or 0, f" --seconds {seconds}" if seconds else "",
	                                           f" --agent {agent}" if agent else "")
	if not ledger_mode():
		return refuse(f"task tokens need the ledger: run `master.py ledger-import` once, then {hint}")
	if not strict:
		try:
			owner = M.master_blocks(M.session_pid())
		except Exception:
			owner = None
		if owner:
			return refuse(f"tasks ledger is written only by the master session ({owner}); the master runs {hint}")
	evs = ledger_events(False)
	correction = tokens is not None and tokens < 0
	if correction and not (note or "").strip():
		return refuse("a negative token count is a correction: give --note with the reason")
	if skip_recorded and tokens is not None and agent:
		dup = tasks_with_agent_tokens(tasks, agent, evs)
		if dup:
			print("NOTE: %s already hold a tokens record of agent %s (t-tokens/agent-done): %d tokens not added again; correct a wrong "
			      "record with `master.py t-tokens N -- -TOKENS --note REASON`" % (",".join("T%d" % n for n in dup), agent, tokens))
			return None
	known = {int(e["id"]) for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	bad = [n for n in tasks if n not in known]
	if bad:
		if strict:
			sys.exit("no such task: %s (see t-list --all)" % ", ".join("T%d" % n for n in bad))
		print("WARNING: no such task %s: its share is not recorded" % ", ".join("T%d" % n for n in bad), file=sys.stderr)
		tasks = [n for n in tasks if n in known]
		if not tasks:
			return None
	k = len(tasks)
	d = time.strftime("%Y-%m-%d")
	share = lambda v, i: None if v is None else v // k + (v % k if i == 0 else 0)
	model_id = resolve_model_id(agent, model)
	new = []
	for i, n in enumerate(tasks):
		ev = {"kind": "t", "id": n, "event": "tokens", "date": d}
		for key, v in (("tokens", share(tokens, i)), ("seconds", share(seconds, i)), ("agent", agent), ("model", model),
		               ("model_id", model_id if model_id and model_id != model else None), ("agent_kind", agent_kind), ("note", note)):
			if v is not None and v != "":
				ev[key] = v
		if correction:
			ev["correction"] = True
		if k > 1:
			ev["split"] = k
			if tokens is not None:
				ev["total"] = tokens
			if seconds is not None:
				ev["total_seconds"] = seconds
		new.append(ev)
	ledger_append(new)
	write_view("t")
	summ = task_token_summary(ledger_events(False))
	titles = {int(e["id"]): e.get("title", "") for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	for ev in new:
		n = ev["id"]
		s = summ.get(n) or {"tokens": 0, "seconds": 0, "agents": set(), "manual": 0, "models": {}}
		got = ([f"{ev['tokens']:+,} tokens"] if "tokens" in ev else []) + ([f"+{fmt_dur(ev['seconds'])} agent time"] if "seconds" in ev else [])
		print(f"T{n}: " + ", ".join(got or ["+0 tokens"]) + (f" (1/{k} share)" if k > 1 else "") + f"; total {tokens_note(s)}")
		M.plugin_event("t_tokens", id=n, title=titles.get(n, ""), tokens=ev.get("tokens"), seconds=ev.get("seconds"), total=s["tokens"],
		             total_seconds=s["seconds"], agents=len(s["agents"]), split=k, agent=agent, model=model, model_id=model_id or model,
		             kind=agent_kind, note=note, **_qt_paths(t_path(), "tasks_path"))
	return [ev["id"] for ev in new]


def resolve_model_id(agent=None, model=None):
	"""Exact model id: MODEL when it already is one (contains a digit, e.g. claude-opus-5-5), else the model of AGENT's transcript in the
	stats ledger (session-stats.py agent-tokens; best effort, off with MASTER_NO_STATS=1), else None."""
	if model and re.search(r"\d", model):
		return model
	if agent and os.environ.get("MASTER_NO_STATS") != "1":
		try:
			out = M.run_stats(["agent-tokens", str(agent)], quiet=True).split()
			if len(out) >= 2 and re.search(r"\d", out[1]):
				return out[1]
		except Exception:
			pass
	return None


# ---- ledger fields (10.2.0) ----
# Optional fields of tasks and questions, each an event of the item (or a field of its add/asked/answer/done/reopen event). Views show
# a `- Ledger:` line (tasks, questions) and a `- Created:` line (questions with explicit provenance flags) after the Status line only
# when the item has such data; auto-filled fields (batch, kit, asked_at, answered_at, answer_type, session name) are kept in the ledger
# for history and `report` and never change a view.
T_CATEGORIES = tuple(M.CONFIG.get("task_categories") or ("art", "board", "code", "ui", "story", "voice", "video", "kit", "test", "docs", "ops"))
if "master" not in T_CATEGORIES:
	T_CATEGORIES += ("master",)
Q_CATEGORIES = tuple(M.CONFIG.get("question_categories") or ("taste", "story", "technical", "rules", "spend", "release"))
T_OUTCOMES = ("done", "failed", "superseded", "cancelled", "duplicate")
REWORK_REASONS = ("markup", "taste", "bug", "misread", "other")
WAIT_REASONS = ("question", "demo", "review", "other")
Q_SOURCES = ("chat", "demo", "review", "agent-report")
ANSWER_TYPES = ("default-ok", "option", "free-text", "superseded")
KIND_ALIASES = {"paint": "art", "icon": "art", "portrait": "art", "sprite": "art", "terrain": "art", "picture": "art", "map": "board",
                "voiceover": "voice", "audio": "voice", "interlude": "video", "trailer": "video", "review": "test", "check": "test",
                "doc": "docs", "document": "docs", "text": "story", "dialog": "ui", "gui": "ui", "build": "ops", "release": "ops", "deploy": "ops"}


def check_choice(value, allowed, flag):
	"""Return VALUE when it is None or in ALLOWED, else print a usage line for FLAG and exit 2."""
	if value is not None and value not in allowed:
		sys.stderr.write(f"usage: {flag} one of {'|'.join(allowed)}\n  missing or wrong: {value}\n")
		sys.exit(2)
	return value


def kind_category(kind):
	"""Task category of a free agent kind (board-fix -> board): config `kind_categories` (exact kind), then the first category or alias
	(KIND_ALIASES, config `kind_aliases`) that starts a word of the kind (up to 3 letters: is the whole word), else None."""
	if not kind or kind == "?":
		return None
	k = str(kind).lower()
	exact = M.CONFIG.get("kind_categories") or {}
	if k in exact:
		return exact[k]
	# "ui" is not in "build", "test" not in "latest"; a name of up to 3 letters must be the whole word ("gui" is not in "guide")
	starts = lambda w: re.search(r"(?<![^\W_])" + re.escape(str(w).lower()) + (r"s?(?![^\W_])" if len(str(w)) <= 3 else ""), k)
	for c in T_CATEGORIES:
		if starts(c):
			return c
	for a, c in sorted(dict(KIND_ALIASES, **(M.CONFIG.get("kind_aliases") or {})).items(), key=lambda kv: -len(kv[0])):
		if starts(a):
			return c
	return None


def _num(v, default=0.0):
	"""Return float(V), or DEFAULT when V is not a number."""
	try:
		return float(v)
	except (TypeError, ValueError):
		return default


def task_facts(events, now=None):
	"""{task number: dict} of the optional task fields: project, category, outcome (+ by/of), rework [reasons], spend {provider: [usd, requests,
	redos]}, waits (closed seconds per reason), waiting (open reasons), links (Q ids, demos, reviews), size [files, plus, minus, assets],
	checks [run, passed, failed, recheck, count], questions (Q ids with task/blocks = N), kit, batch."""
	out = {}
	get = lambda n: out.setdefault(n, {"rework": [], "spend": {}, "waits": {}, "open_waits": {}, "q": [], "demos": [], "reviews": [],
	                                   "size": [0, 0, 0, 0], "sized": False, "checks": None, "nchecks": 0})
	for ev in events:
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		if ev.get("kind") == "q" and e == "add":
			for t in list(ev.get("blocks") or []) + task_ids(ev.get("task")):
				try:
					f = get(int(t))
				except Exception:
					continue
				if n not in f["q"]:
					f["q"].append(n)
			continue
		if ev.get("kind") != "t":
			continue
		f = get(n)
		if M.PROJECTS:
			f["project_id"] = ev.get("project_id", "home")
		if e in ("add", "set"):
			keys = ("category", "project", "kit", "batch") if e == "add" else ("category", "project")
			for k in keys:
				if ev.get(k):
					f[k] = ev[k]
			if ev.get("only_provider"):	# a task bound to one provider; the value "none" clears the binding
				if ev["only_provider"] == "none":
					f.pop("only_provider", None)
				else:
					f["only_provider"] = ev["only_provider"]
		elif e == "done":
			for k in ("outcome", "superseded_by", "duplicate_of"):
				f.pop(k, None)
				if ev.get(k):
					f[k] = ev[k]
		elif e in ("reopen", "rework") and (ev.get("reason") or e == "rework"):
			f["rework"].append(ev.get("reason") or "other")
		elif e == "spend":
			p = f["spend"].setdefault(ev.get("provider") or "?", [0.0, 0, 0])
			p[0] += _num(ev.get("usd"))
			p[1] += int(_num(ev.get("requests")))
			p[2] += int(_num(ev.get("redos")))
		elif e == "wait":
			r, t = ev.get("reason") or "other", _epoch(ev.get("ts"))
			if ev.get("action") == "start":
				f["open_waits"].setdefault(r, t)
			elif ev.get("action") == "end" and r in f["open_waits"]:
				t0 = f["open_waits"].pop(r)
				if t0 is not None and t is not None:
					f["waits"][r] = f["waits"].get(r, 0) + max(int(t - t0), 0)
		elif e == "link":
			for k, key in (("q", "q"), ("demo", "demos"), ("review", "reviews")):
				for v in (ev.get(k) if isinstance(ev.get(k), list) else [ev.get(k)] if ev.get(k) else []):
					if v not in f[key]:
						f[key].append(v)
		elif e == "size":
			for i, k in enumerate(("files", "plus", "minus", "assets")):
				f["size"][i] += int(_num(ev.get(k)))
			f["sized"] = True
		elif e == "check" and ev.get("batch") is None:	# merge-batch attempts carry a batch id and no counts
			f["checks"] = {k: ev.get(k) for k in ("run", "passed", "failed", "recheck") if ev.get(k) is not None}
			f["nchecks"] += 1
	return out


def task_wait_seconds(f, now=None):
	"""Closed waits + open waits counted up to NOW."""
	s = sum(f["waits"].values())
	for t0 in f["open_waits"].values():
		if t0 is not None:
			s += max(int((now or time.time()) - t0), 0)
	return s


def task_facts_text(f):
	"""'category code; outcome failed; rework 2 (markup, bug); spend $1.20 (openai $1.20, 3 req, 1 redo); wait 3h (question 3h);
	waiting: demo; links Q12, demo 204, review PATH; size 5 files +120/-30, 2 assets; checks 19 run, 19 passed, 0 failed, recheck yes'
	('' when the task has none of them)."""
	p = []
	if f.get("category"):
		p.append("category " + f["category"])
	if f.get("outcome"):
		p.append("outcome " + f["outcome"] + (f" by T{f['superseded_by']}" if f.get("superseded_by") else "")
		         + (f" of T{f['duplicate_of']}" if f.get("duplicate_of") else ""))
	if f["rework"]:
		p.append(f"rework {len(f['rework'])} ({', '.join(f['rework'])})")
	if f["spend"]:
		tot = sum(v[0] for v in f["spend"].values())
		p.append(f"spend ${tot:,.2f} (" + "; ".join(f"{k} ${v[0]:,.2f}" + (f", {v[1]} req" if v[1] else "") + (f", {v[2]} redo{'s' if v[2] != 1 else ''}" if v[2] else "")
		                                     for k, v in sorted(f["spend"].items())) + ")")
	if f["waits"]:
		p.append(f"wait {fmt_dur(sum(f['waits'].values()))} (" + ", ".join(f"{r} {fmt_dur(s)}" for r, s in sorted(f["waits"].items())) + ")")
	if f["open_waits"]:
		p.append("waiting: " + ", ".join(sorted(f["open_waits"])))
	links = [f"Q{q}" for q in f["q"]] + [f"demo {d}" for d in f["demos"]] + [f"review {r}" for r in f["reviews"]]
	if links:
		p.append("links " + ", ".join(links))
	if f["sized"]:
		fl, pl, mi, a = f["size"]
		p.append(f"size {fl} file{'s' if fl != 1 else ''} +{pl}/-{mi}" + (f", {a} asset{'s' if a != 1 else ''}" if a else ""))
	if f["checks"] is not None:
		c = f["checks"]
		p.append("checks " + ", ".join(f"{c[k]} {k}" for k in ("run", "passed", "failed") if k in c) + (f", recheck {c['recheck']}" if "recheck" in c else "")
		         + (f" ({f['nchecks']} check runs)" if f["nchecks"] > 1 else ""))
	return "; ".join(p)


Q_PROV_FIELDS = ("source", "session_name", "agent", "model", "task", "category", "blocks")


def q_facts(events):
	"""{question number: dict}: prov (explicit provenance fields of the add event), shown (True when a provenance flag was given),
	reasks [reasons of q-asked repeats], asks (count), answer_type, cost [tokens, usd], rules [docs], asked_at, answered_at, batch, kit."""
	out = {}
	for ev in events:
		if ev.get("kind") != "q" or ev.get("event") in ("bookmark", "read"):
			continue
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		f = out.setdefault(n, {"prov": {}, "shown": False, "reasks": [], "asks": 0, "cost": [0, 0.0], "costed": False, "rules": []})
		if e == "add":
			f["prov"] = {k: ev[k] for k in Q_PROV_FIELDS if ev.get(k)}
			f["shown"] = bool(ev.get("prov_flags"))
			for k in ("asked_at", "batch", "kit"):
				if ev.get(k):
					f[k] = ev[k]
		elif e == "asked":
			f["asks"] += 1
			f["asked_at"] = ev.get("asked_at") or f.get("asked_at")
			if ev.get("reason"):
				f["reasks"].append(ev["reason"])
		elif e in ("answer", "superseded"):
			f["answer_type"] = ev.get("answer_type") or ("superseded" if e == "superseded" else None)
			f["answered_at"] = ev.get("answered_at") or (ev.get("ts") if not ev.get("imported") else None)
		elif e == "reopen" or _asks_author(ev):
			f.pop("answer_type", None)
			f.pop("answered_at", None)
		elif e == "cost":
			f["cost"][0] += int(_num(ev.get("tokens")))
			f["cost"][1] += _num(ev.get("usd"))
			f["costed"] = True
		elif e == "rule" and ev.get("doc"):
			f["rules"].append(ev["doc"])
	return out


def q_provenance(events):
	"""One line of the provenance of a question (all fields, auto ones too) for q-history; '' when nothing is recorded."""
	f = next(iter(q_facts(events).values()), None)
	if not f:
		return ""
	p = [f"{k} {','.join('T%s' % x for x in v) if k == 'blocks' else (tasks_text(v) if k == 'task' else v)}" for k, v in f["prov"].items()]
	for k in ("asked_at", "answered_at", "answer_type", "batch", "kit"):
		if f.get(k):
			p.append(f"{k} {f[k]}")
	return "; ".join(p)


def q_created_text(f):
	"""Return the `- Created:` text of a question (its explicit provenance fields, several tasks as `task T1, T2`); '' without provenance flags."""
	if not f["shown"]:
		return ""
	pv = f["prov"]
	p = [f"{k.replace('session_name', 'session')} " + (",".join("T%s" % x for x in v) if k == "blocks" else (tasks_text(v) if k == "task" else str(v)))
	     for k, v in pv.items()]
	return "; ".join(p)


def q_facts_text(f):
	"""Return the one-line text of a question's facts F (re-asks, preparation cost, outcome)."""
	p = []
	if f["reasks"]:
		p.append(f"re-asked {len(f['reasks'])} (" + ", ".join(f["reasks"]) + ")")
	if f["costed"]:
		p.append("prep " + ", ".join(([fmt_tokens(f["cost"][0]) + " tokens"] if f["cost"][0] else []) + ([f"${f['cost'][1]:,.2f}"] if f["cost"][1] else [])) )
	if f["rules"]:
		p.append("rule " + ", ".join(f["rules"]))
	return "; ".join(p)


def _insert_after_status(b, lines):
	"""Insert LINES right after the '- Status:' line of block B (at the end when it has none)."""
	if not lines:
		return b
	add = "\n".join(lines)
	nb = re.sub(r"(?m)^(- Status: .*)$", lambda m: m.group(1) + "\n" + add, b, count=1)
	return nb if nb != b else b.rstrip("\n") + "\n" + add + "\n"


def item_event(kind, n, event, fields, must_exist=True, require_question=None):
	"""Append one event of an existing item (master-only like every ledger write), regenerate the view. Exits when the item is unknown."""
	if not ledger_mode():
		sys.exit(f"{kind}-{event} needs the ledger: run `master.py ledger-import` once")
	evs = ledger_events(False)
	if must_exist and not any(e.get("kind") == kind and e.get("event") in (("add", "ask") if kind == "q" else ("add",)) and str(e.get("id")) == str(n) for e in evs):
		sys.exit(f"no such {'task' if kind == 't' else 'question'}: {kind.upper()}{n} (see {kind}-list --all)")
	ev = {"kind": kind, "id": n, "event": event, "date": time.strftime("%Y-%m-%d")}
	ev.update({k: v for k, v in fields.items() if k == "on" or (v is not None and v != "" and v != [])})
	ledger_append([ev], require_question=require_question)
	_item_event_saved(ev)
	return ev


def _item_event_saved(ev):
	"""Regenerate the item's view and notify plugins after an item event was appended."""
	kind, n, event = ev["kind"], ev["id"], ev["event"]
	write_view(kind)
	M.plugin_event("ledger_event", kind=kind, id=n, type=event, fields=json.dumps({k: v for k, v in ev.items() if k not in ("kind", "id", "event")}),
	             **_qt_paths(t_path() if kind == "t" else q_path(), "tasks_path" if kind == "t" else "questions_path"))


_INT = lambda v: int(parse_count(v))
_USD = lambda v: round(_num(str(v).lstrip("$"), None) if _num(str(v).lstrip("$"), None) is not None else _bad_value(v), 4)
_YN = lambda v: v if v in ("yes", "no") else _bad_value(v)
_QIDS = lambda v: [int(x.lstrip("Qq")) for x in re.split(r"[,\s]+", v.strip()) if x.lstrip("Qq").isdigit()] or _bad_value(v)


def _bad_value(v):
	"""Print a usage error for the value V and exit 2."""
	sys.stderr.write(f"usage: wrong value: {v}\n")
	sys.exit(2)


def _project_arg(value):
	"""Return the validated project label for VALUE (default label when empty); exit 2 with usage when it is invalid."""
	try:
		return task_project(value)
	except ValueError as ex:
		sys.stderr.write(f"usage: {ex}\n")
		sys.exit(2)


def _project_scope(value):
	"""Use the registered home ID when a command scopes itself to the implicit named home."""
	return "home" if _named_home_owner(value) else _project_arg(value)


def _only_provider_arg(value):
	"""Return the provider id (lower case) of --only-provider, or "none" (clears the binding); exit 2 when it is no provider."""
	v = str(value).strip().lower()
	if v != "none" and v not in M.P.PROVIDERS:
		sys.stderr.write(f"usage: unknown provider: {value} (known: {', '.join(M.P.PROVIDERS)}, or none to clear)\n")
		sys.exit(2)
	return v


def _task_override_provider(n):
	"""Provider of the preferred provider/model override of task N (task-overrides.json in the state folder), or ""."""
	try:
		with open(os.path.join(M.STATE, "task-overrides.json"), encoding="utf-8") as f:
			return str((json.load(f).get(str(n)) or {}).get("provider") or "").strip().lower()
	except (OSError, ValueError, AttributeError):
		return ""


def only_provider_conflict(only, override):
	"""Return the refusal text when the strict provider ONLY and the preferred provider OVERRIDE of a task name different providers, else ""."""
	if only and only != "none" and override and override != only:
		return f"the task prefers provider {override} (provider/model override) but may only run on {only}: change or clear the override first"
	return ""


def task_only_providers(events=None):
	"""{task number: provider} of the tasks bound to one provider (--only-provider)."""
	facts = task_facts(events if events is not None else ledger_events(False))
	return {n: f["only_provider"] for n, f in facts.items() if f.get("only_provider")}


def ledger_category(text):
	"""Return the category recorded in a task's Ledger field text ("...; category art; ..."), else None."""
	found = re.search(r"(?:^|; )category ([^;]+)", text or "")
	return found.group(1).strip() if found else None


def task_block_reason(provider, n=None, kind=None):
	"""Return "" when PROVIDER can run work now, else why it cannot (unknown, not allowed, disabled, not installed, quota used up,
	allowance reserved for other kinds of work). KIND, or else the category of task N, is the kind of work that may pass a reserve."""
	kind = kind or (M.task_category([n]) if n else None)
	ok, why = M._submod("provider_quota").provider_usable(provider, M.STATE, M.CONFIG, master_provider=(M.read_lock() or {}).get("provider"), kind=kind)
	return "" if ok else why


def task_provider_check(n, provider, only=None):
	"""Return (True, "") when PROVIDER may run task N (not bound, or bound to PROVIDER and PROVIDER usable), else (False, text)."""
	if only is None:
		only = task_only_providers().get(n) if ledger_mode() else None
	if not only:
		return True, ""
	if provider != only:
		return False, f"T{n} can only be run by provider {only} (not {provider or 'an unknown provider'})"
	why = task_block_reason(only, n)
	return (False, f"T{n} is BLOCKED: only provider {only} may run it and {why}") if why else (True, "")


# command -> (kind, event, positional choices or None, {flag: parser}, required flags, usage tail)
LEDGER_FIELD_CMDS = {
	"t-set": ("t", "set", None, {"category": lambda v: check_choice(v, T_CATEGORIES, "--category"), "project": _project_arg,
	          "title": str, "text": str, "only-provider": _only_provider_arg, "after": str}, (),
	          "[--category C] [--project NAME] [--title TITLE] [--text TASK] [--only-provider PROVIDER|none] [--after DEPENDENCIES|none]"),
	"t-redo": ("t", "rework", None, {"reason": lambda v: check_choice(v, REWORK_REASONS, "--reason"), "note": str}, ("reason",),
	           "--reason markup|taste|bug|misread|other [--note TEXT]"),
	"t-spend": ("t", "spend", None, {"usd": _USD, "provider": str, "requests": _INT, "redos": _INT, "note": str}, ("usd",),
	            "--usd X [--provider P] [--requests R] [--redos K] [--note TEXT]"),
	"t-wait": ("t", "wait", ("start", "end"), {"reason": lambda v: check_choice(v, WAIT_REASONS, "--reason"), "note": str}, (),
	           "start|end [--reason question|demo|review|other] [--note TEXT]"),
	"t-link": ("t", "link", None, {"q": _QIDS, "demo": str, "review": str}, (), "[--q N[,N]] [--demo ID] [--review PATH]"),
	"t-size": ("t", "size", None, {"files": _INT, "plus": _INT, "minus": _INT, "assets": _INT}, (),
	           "[--files F] [--plus P] [--minus M] [--assets A]"),
	"t-check": ("t", "check", None, {"run": _INT, "passed": _INT, "failed": _INT, "recheck": _YN}, (),
	            "[--run R] [--passed P] [--failed F] [--recheck yes|no]"),
	"q-cost": ("q", "cost", None, {"tokens": _INT, "usd": _USD}, (), "[--tokens T] [--usd X]"),
	"q-rule": ("q", "rule", None, {"doc": str}, ("doc",), "--doc PATH"),
}


def ledger_field_cmd(cmd, args):
	"""10.2.0: t-set / t-redo / t-spend / t-wait / t-link / t-size / t-check / q-cost / q-rule N ...: one event of item N."""
	kind, event, pos, flags, req, tail = LEDGER_FIELD_CMDS[cmd]
	usage = f"usage: master.py {cmd} N {tail}"
	args = list(args)
	if not args or not args[0].lstrip("QqTt").isdigit():
		sys.stderr.write(usage + "\n  missing or wrong: N (a number)\n")
		sys.exit(2)
	n = int(args.pop(0).lstrip("QqTt"))
	fields = {}
	if pos:
		if not args or args[0] not in pos:
			sys.stderr.write(usage + "\n  missing or wrong: " + "|".join(pos) + "\n")
			sys.exit(2)
		fields["action"] = args.pop(0)
	while args:
		a = args.pop(0)
		f = a[2:] if a.startswith("--") else None
		if f not in flags or not args:
			sys.stderr.write(usage + f"\n  missing or wrong: {a}\n")
			sys.exit(2)
		fields[f] = flags[f](args.pop(0))
		if cmd == "t-set" and f in ("title", "text"):
			# Keep task content inside its Markdown field.
			value = " ".join(fields[f].split()) if f == "title" else fields[f].strip()
			if not value or len(value) > (200 if f == "title" else 4000):
				sys.exit("Invalid task title or description")
			fields[f] = value
	miss = [f for f in req if f not in fields]
	if miss or not fields:
		sys.stderr.write(usage + "\n  missing or wrong: " + (", ".join("--" + m for m in miss) or "at least one flag") + "\n")
		sys.exit(2)
	if event == "wait" and "reason" not in fields:
		fields["reason"] = "other"
	if "only-provider" in fields:
		fields["only_provider"] = fields.pop("only-provider")
		conflict = only_provider_conflict(fields["only_provider"], _task_override_provider(n))
		if conflict:
			sys.exit(conflict)
	if "after" in fields:
		fields["on"] = _task_wait_refs(fields.pop("after"), allow_clear=True)
	item_event(kind, n, event, fields)
	print(f"{kind.upper()}{n} {event}: " + ", ".join(f"{k}={v}" for k, v in fields.items()))


def project_cmd(cmd, args):
	"""t-project / q-project (10.10.0): `N[,N...] NAME` labels the listed tasks/questions, `--unassigned NAME` labels every open
	entry that has no project label (ledger events "set" with the project)."""
	kind = cmd[0]
	usage = f"usage: master.py {cmd} N[,N...] NAME | {cmd} --unassigned NAME"
	args = list(args)
	if args[:1] == ["--unassigned"] and len(args) == 2:
		head, opn, other = t_load() if kind == "t" else q_load()
		num = t_num if kind == "t" else q_num
		if kind == "q":
			threads, author = conversations()
			opn.extend(block for n, block in author.items() if threads[n]["turn"] != "closed")
		ids = [num(e) for e in sorted(opn, key=num) if is_unassigned(e)]
		name = _project_arg(args[1])
	elif len(args) == 2 and re.match(r"^[TtQq]?\d+([,\s]+[TtQq]?\d+)*$", args[0]):
		ids = [int(x.lstrip("TtQq")) for x in re.split(r"[,\s]+", args[0]) if x]
		name = _project_arg(args[1])
	else:
		sys.exit(usage)
	for n in ids:
		item_event(kind, n, "set", {"project": name})
	print(f"{len(ids)} {'task' if kind == 't' else 'question'}(s) labelled {name}" + (": " + ", ".join(f"{kind.upper()}{n}" for n in ids) if ids else ""))
	return ids


def ledger_stats():
	"""Print per-kind counts (open, closed, closed today), the median time to close, the most re-asked questions and token totals."""
	import datetime
	evs = ledger_events()
	if not evs:
		print("ledger is empty")
		return
	today = time.strftime("%Y-%m-%d")
	parse = lambda ts: datetime.datetime.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S")	# 10.2.0: ts may end with +HH:MM
	for kind, word, closers in (("q", "questions", ("answer", "superseded")), ("t", "tasks", ("done",))):
		opn, closed = ledger_replay(kind, evs)
		added, spans, asked, today_n = {}, [], {}, 0
		for e in evs:
			if e.get("kind") != kind:
				continue
			n = e["id"]
			if e["event"] == "add":
				added[n] = e
			elif e["event"] == "asked":
				asked[n] = asked.get(n, 0) + 1
			elif e["event"] in closers:
				if str(e.get("ts", ""))[:10] == today and not e.get("imported"):
					today_n += 1
				a = added.get(n)
				if a and not a.get("imported") and not e.get("imported"):
					try:
						spans.append((parse(e["ts"]) - parse(a["ts"])).total_seconds() / 3600.0)
					except Exception:
						pass
		spans.sort()
		med = (spans[len(spans) // 2] if len(spans) % 2 else (spans[len(spans) // 2 - 1] + spans[len(spans) // 2]) / 2) if spans else None
		top = sorted(asked.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
		line = f"{word}: {len(opn)} open, {len(closed)} {'answered' if kind == 'q' else 'done'}, {today_n} closed today"
		line += f"; median time to close {med:.1f} h ({len(spans)} measured)" if med is not None else "; median time to close: no data"
		if kind == "q":
			line += "; most re-asked: " + (", ".join(f"Q{n} ({c}x)" for n, c in top) if top else "none")
		print(line)
	rows = task_token_rows()
	if rows:	# 10.2.0: only when the ledger has tokens events
		unl = [r for _, r, _ in read_jsonl(M.LEDGER, lambda r: isinstance(r, dict)) if r is not None and not r.get("tasks")]
		print(f"tokens: {sum(r[1] for r in rows):,} on {len(rows)} task(s); unlinked agents in the token ledger: {len(unl)} "
		      f"({sum(r.get('tokens', 0) for r in unl):,} tokens)")
		print("tokens per task (top 10):")
		for line in task_token_lines(rows, 10):
			print("  " + line)
	print(f"events: {len(evs)} in {rel_repo(ledger_path())}")


def item_reopen(kind, n, reason=None, note=None, text=None, default=None, pictures=()):
	"""Reopen an item, optionally recording a new question and default or a task rework reason and note."""
	if not ledger_mode():
		sys.exit("reopen needs the ledger: run `master.py ledger-import` first")
	evs = ledger_events()
	opn, closed = ledger_replay(kind, evs)
	pat = "### %s%d " % (kind.upper(), n)
	thread = question_threads(evs).get(n) if kind == "q" else None
	author_chat = thread and thread["starter"] == "author" and thread["turn"] in ("answered", "closed")
	if not author_chat and not any(b.startswith(pat) for b in closed):
		sys.exit(f"{kind.upper()}{n} is not closed (nothing to reopen)")
	ev = {"kind": kind, "id": n, "event": "reopen", "date": time.strftime("%Y-%m-%d")}
	if author_chat:
		ev["_revision"] = thread["revision"]
		if text is None:
			text = next(m["text"] for m in reversed(thread["messages"]) if m["side"] == "master")
	if text is not None:
		if not text.strip() or len(text) > 4000 or "\0" in text:
			sys.exit("A message needs 1 to 4000 characters.")
		ev["text"] = text.strip()
		_set_prompt_default(ev, default)
	if pictures and kind == "q":
		ev["pictures"] = _event_pictures(n, pictures)
	ev.update({k: v for k, v in (("reason", reason), ("note", note)) if v})
	ledger_append([ev])
	write_view(kind)
	if kind == "t":
		M.plugin_event("ledger_event", kind=kind, id=n, type="reopen", fields=json.dumps({"note": note or ""}),
		               **_qt_paths(t_path(), "tasks_path"))
	print(f"{kind.upper()}{n} reopened")


# ---- open-questions file (numbered, board + marker coordinates, date asked, status; master re-asks the oldest) ----
Q_HEAD = ("# Questions\n\n"
          "Numbered; each entry: question, board + marker coordinates, date asked, status. Master: after every closed demo re-ask the next one\n"
          "(`master.py q-list` shows ASK NEXT = least recently asked), then `q-asked N`; when the user answers: `q-answer N \"answer\"`\n"
          "(moves it to Answered). New: `q-add --board B --where \"x,y\" --title T \"question\"`. Edit by hand is fine; keep the `### Q<n> | title` headers.\n"
          "EVERY unanswered user question lives here with its Q number: q-add BEFORE asking (chat, demo,\n"
          "review README, agent QUESTIONS), name it by number, q-answer when answered. Each entry self-contained: what, where, options, review path.\n")
Q_HEAD = M.CONFIG.get("questions_head") or Q_HEAD	# 10.0.0: head of a NEW questions view (an existing file keeps its own head)


def q_path():
	"""Return the questions markdown file ($MASTER_QUESTIONS_FILE or tooling `questions_file`)."""
	return os.environ.get("MASTER_QUESTIONS_FILE") or os.path.join(M.REPO, M.TOOLING.get("questions_file", "docs/open-questions.md"))


def conversations(events=None):
	"""Return indexed threads and author Markdown blocks from the same ledger snapshot."""
	events = ledger_events(False) if events is None else events
	author = {}
	threads = question_threads(events)
	ledger_replay("q", events, author=author, threads=threads)
	return threads, author


def question_snapshot(archive_ids=(), include_bookmarked_archives=False, include_exports=False):
	"""Read conversation blocks and turns, optionally including requested or bookmarked archives."""
	bookmarks = set()
	receipts = {}
	if ledger_mode():
		events = ledger_events()
		author = {}
		threads = question_threads(events)
		opened, answered = ledger_replay("q", events, author=author, threads=threads)
		bookmarks = question_bookmarks(events)
		receipts = {int(ev["id"]): ev.get("master_revision") for ev in events
		            if ev["kind"] == "q" and ev["event"] == "read" and str(ev["id"]).isdigit()}
		wanted = set(archive_ids) | (bookmarks if include_bookmarked_archives else set())
		archived = archived_questions(wanted - threads.keys(), threads)
		answered.extend(archived.values())
		for n in archived:
			threads[n]["archived"] = True
	else:
		_, opened, answered = _legacy_q_load()
		threads, author = {}, {}
		for block in opened + answered:
			messages = [{"side": "master", "time": q_asked_dates(block)[0], "text": _question_text(block)}]
			if block in answered:
				answer = re.search(r"(?m)^- Answer: (.*(?:\n[ \t].*)*)", block)
				messages.append({"side": "author", "time": _field_date(block, "Status") or "",
				                 "text": answer[1].replace("\n  ", "\n") if answer else ""})
			threads[q_num(block)] = {"starter": "master", "turn": "author" if block in opened else "closed",
			                         "messages": messages, "revision": len(messages)}
	exports = M._submod("question_topics").statuses(threads) if include_exports else {}
	for n, thread in threads.items():
		if n in exports:
			thread["decision_export"] = exports[n]
		thread["bookmarked"] = n in bookmarks
		thread["read"] = receipts.get(n) == thread["master_revision"] if "master_revision" in thread else None
		handled = [m["handled"] for m in thread["messages"] if "handled" in m]
		thread["answer_handled"] = all(handled) if handled else None
		thread["exchange_count"] = sum(m["side"] == thread["starter"] and not m.get("superseded")
		                               for m in thread["messages"])
	return opened, answered, author, threads


def q_load():
	"""Return (head, open entries, answered entries) of the questions, from the ledger or the legacy markdown file."""
	if ledger_mode():
		view_check("q")
		opn, ans = ledger_replay("q", ledger_events())
		return _view_head(q_path(), Q_HEAD), opn, ans
	return _legacy_q_load()


def _legacy_q_load():
	"""Return (head, open entries, answered entries) parsed from the questions markdown file."""
	try:
		text = _read_markdown(q_path())
	except FileNotFoundError:
		text = Q_HEAD
	head, _, rest = text.partition("\n## Open\n")
	open_txt, _, ans_txt = rest.partition("\n## Answered\n")
	split = lambda t: [x.strip("\n") + "\n" for x in re.split(r"(?m)^(?=### Q\d+ )", t) if x.startswith("### Q")]
	return head.rstrip("\n") + "\n", split(open_txt), split(ans_txt)


def rel_repo(path):
	"""Path relative to the repo for messages; the absolute path when it is on another drive (Windows relpath raises ValueError)."""
	try:
		return os.path.relpath(path, M.REPO)
	except ValueError:
		return os.path.abspath(path)


def master_only_write(what, locked=False, me=None):
	"""Questions/tasks files are written only by the master session; exit with a BLOCKED message for any other session.
	ME = session_pid() when the caller has it already. Returns it."""
	try:
		me = me or M.session_pid()
		owner = M.master_blocks(me, locked=locked)
	except Exception:
		sys.exit(f"BLOCKED (master lock): cannot verify ownership for {what}")
	if owner:
		sys.exit(f"BLOCKED (master lock): {what} is written only by the master session. Master is {owner}: "
		         f"`master.py post --from YOU \"...\"` + SendMessage it instead.")
	return me


def q_save(head, opn, ans):
	"""Persist the questions: in ledger mode regenerate the markdown view, otherwise rewrite the questions file directly."""
	if ledger_mode():	# 9.9.0: the events were appended before; the file is regenerated from the ledger
		write_view("q")
		return
	master_only_write(rel_repo(q_path()))
	with open(q_path(), "w", newline="") as f:
		f.write(head + "\n## Open\n\n" + "\n".join(opn) + "\n## Answered\n\n" + "\n".join(ans))


def q_num(e):
	"""Return the question number of the markdown entry E."""
	return int(re.match(r"### Q(\d+) ", e).group(1))


def q_field(e, name):
	"""Return the text of the `- NAME:` line of the entry E, or ''."""
	m = re.search(r"(?m)^- " + name + r": (.*)$", e)
	return m.group(1).strip() if m else ""


def _question_text(e, field="Question"):
	"""Read the Question or Answer field, including indented continuation lines."""
	m = re.search(r"(?m)^- " + field + r": (.*(?:\n[ \t].*)*)", e)
	return "\n".join(line.strip() for line in m.group(1).splitlines()) if m else ""


def q_attached_pictures(e):
	"""Return the explicit picture references in a question block."""
	try:
		paths = json.loads(q_field(e, "Pictures"))
	except ValueError:
		return []
	return [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []


def _with_topic(block, topic):
	"""Replace or clear the topic in the Markdown view."""
	block = re.sub(r"(?m)^- Topic: .*\n", "", block, count=1)
	return block.replace("\n", "\n- Topic: " + topic + "\n", 1) if topic else block


def approval_options(block):
	"""Map fixed approval letters to the original explicit attachments."""
	count = q_field(block, "Approval options")
	return dict(zip("ABC"[:int(count)], q_attached_pictures(block))) if count in ("1", "2", "3") else {}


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
		thread = question_threads(events).get(int(n))
		text = "\n".join(m["text"] for m in thread["messages"]) if thread else str(d.get("text") or "")
		attached = []
		for ev in events:
			if ev.get("replace_pictures"):
				attached = []
			attached += [p for p in ev.get("pictures") or () if isinstance(p, str)]
		key = d.get("project_id") or "home"
		if M.PROJECTS and key not in M.PROJECTS.rows:
			return None
		root = M.PROJECTS.folder(key) if M.PROJECTS else M.PROJECT
		return M._submod("question_pictures").snapshot(root, text, attached)
	except Exception:
		return None


def q_picture_split(e, found, events=None):
	"""Split the resolved pictures FOUND [(row, path)] of question block E into (new, earlier, round) by its ledger events."""
	n = q_num(e)
	key = entry_project(e) if M.PROJECTS else None
	root = M.PROJECTS.folder(key) if M.PROJECTS and key in M.PROJECTS.rows else M.PROJECT
	evs = _question_events(ledger_events(False) if events is None else events, n)
	return M._submod("question_pictures").split(root, found, evs, _epoch)


def q_picture_entries(e, dimensions=False):
	"""Resolve explicit attachments and literal references, including prompts before a follow-up."""
	key = entry_project(e) if M.PROJECTS else None
	if M.PROJECTS and key not in M.PROJECTS.rows:
		return
	root = M.PROJECTS.folder(key) if M.PROJECTS else M.PROJECT
	history = e.partition("\n- Conversation:\n")[2]
	options = {path: letter for letter, path in approval_options(e).items()}
	for row, path in M._submod("question_pictures").entries(root, history or _question_text(e), q_attached_pictures(e), dimensions):
		if path in options:
			row["option"] = options[path]
		yield row, path


def _picture_names(e):
	"""Names of pictures referenced by a question for the CLI."""
	rows = [row for row, _ in q_picture_entries(e)]
	return ", ".join(f'{row["option"]} {row["name"]}' if "option" in row else row["name"]
	                 for row in sorted(rows, key=lambda row: row.get("option", "Z")))


def _with_pictures(block, paths, replace=False):
	"""Add picture paths to a replayed or legacy question block; REPLACE drops the attached ones first."""
	line = "- Pictures: " + json.dumps(list(dict.fromkeys(([] if replace else q_attached_pictures(block)) + paths)))
	if re.search(r"(?m)^- Pictures: ", block):
		return re.sub(r"(?m)^- Pictures: .*$", lambda m: line, block, count=1)
	return re.sub(r"\n", lambda m: "\n" + line + "\n", block, count=1)


def _validate_pictures(pictures, project):
	"""Report attachment errors before any question is written."""
	try:
		root = M.PROJECTS.folder(project) if M.PROJECTS else M.PROJECT
		return M._submod("question_pictures").validate(root, pictures)
	except ValueError as ex:
		sys.exit(str(ex))


def _event_pictures(n, pictures):
	"""Validate the pictures named by a follow-up message of question N before anything is written."""
	if not pictures:
		return []
	return _validate_pictures(pictures, project_ids(ledger_events(False)).get(("q", str(n)), "home"))


def q_add_pictures(n, pictures):
	"""Validate and append pictures for q-picture and q-note without advancing the conversation or notifying the master."""
	head, opn, ans = q_load()
	block = q_find(n, opn)
	paths = _validate_pictures(pictures, entry_project(block))
	if ledger_mode():
		ledger_append([{"kind": "q", "id": n, "event": "picture", "pictures": paths}])
	else:
		opn[opn.index(block)] = _with_pictures(block, paths)
	q_save(head, opn, ans)
	print("Q%d pictures: %s" % (n, ", ".join(os.path.basename(p) for p in paths)))


def q_edit(n, title=None, default=None, project=None, text=None, pictures=(), add_pictures=()):
	"""Edit an open question through one guarded ledger event without posting to the inbox.
	PICTURES replace the attached pictures (together with ADD_PICTURES, which are validated like q-add --picture); ADD_PICTURES alone add."""
	if not ledger_mode():
		sys.exit("q-edit needs the ledger. Run master.py ledger-import first.")
	fields = {key: value.strip() for key, value in (("title", title), ("default", default),
	          ("project", project), ("text", text)) if value is not None}
	if not fields and not pictures and not add_pictures:
		sys.exit("q-edit needs at least one field.")
	for key, value in fields.items():
		if "\0" in value or (key != "text" and len(value.splitlines()) > 1) or (key != "default" and not value):
			sys.exit(f"Invalid value for --{key}.")
	if "project" in fields:
		fields["project"] = _project_arg(fields["project"])
	extra = {}
	if pictures or add_pictures:
		extra = {"pictures": _event_pictures(n, list(pictures) + list(add_pictures))}
		if pictures:
			extra["replace_pictures"] = True
	ledger_append([{"kind": "q", "id": n, "event": "edit", **fields, **extra}])
	write_view("q")
	print(f"Q{n} edited")


def q_title(e):
	"""Return the title of the markdown entry E."""
	return e.split("\n", 1)[0].split("|", 1)[1].strip()


def q_asked_dates(e):
	"""Return (first asked, last asked) dates of the question entry E, or ('?', '?')."""
	m = re.match(r"(\S+) \(last: (\S+)\)", q_field(e, "Asked"))
	return (m.group(1), m.group(2)) if m else ("?", "?")


def q_unlabelled_default(text):
	"""9.9.0: True when the text labels option b (or later) but has no option a: the default option must be labelled too."""
	t = text or ""
	later = re.search(r"\([b-e]\)|(?<![\w(])[b-e]\s*=", t)
	first = re.search(r"\(a\)|(?<![\w(])a\s*=", t)
	return bool(later and not first)


def q_add(question, board="-", where="-", title=None, asked=None, default=None, supersedes=None, prov=None, batch=None, project=None, pictures=(), question_block=None, topic=None, approval=False):
	"""prov (10.2.0): provenance flags {task, agent, session_name, model, source, category, blocks}; the session name (master lock) and
	the model (env MASTER_MODEL / config master_model) are filled in when not given.
	project (10.9.0): target project label with the same default as `t_add`.
	QUESTION_BLOCK is an optional t-block event written atomically with this question.
	APPROVAL assigns letters to the supplied pictures in attachment order."""
	owner = _named_home_owner(project)
	if M.PROJECTS and not project and prov:
		project = M.project_for_tasks(task_ids(prov.get("task")) or prov.get("blocks") or ())
		owner = {}
		name = M.P.configured_project_name(M.CONFIG)
		if project == "home" and name:
			project = os.environ.get("MASTER_TASK_PROJECT") or name
			if not os.environ.get("MASTER_TASK_PROJECT"):
				owner = {"project_id": "home"}
	project = _project_arg(project)
	topic = M._submod("question_topics").topic_arg(topic) if topic is not None else ""
	key = project if M.PROJECTS and project in M.PROJECTS.rows else "home"
	pictures = _validate_pictures(pictures, key) if pictures else []
	if approval and (not 1 <= len(pictures) <= 3 or default):
		sys.exit("--approval needs one to three distinct --picture paths and no --default.")
	if (topic or approval) and not ledger_mode():
		sys.exit("Topics and approvals need the ledger. Run master.py ledger-import first.")
	head, opn, ans = q_load()
	prov = {k: v for k, v in (prov or {}).items() if v not in (None, "", [])}
	extra = {}
	if ledger_mode():
		extra = dict(prov, **owner)
		if pictures:
			extra["pictures"] = pictures
		if topic:
			extra["topic"] = topic
		if approval:
			extra["approval"] = len(pictures)
		if prov:
			extra["prov_flags"] = True
		if not extra.get("session_name"):
			try:
				nm = (M.read_lock() or {}).get("name")
			except Exception:
				nm = None
			if nm:
				extra["session_name"] = nm
		if not extra.get("model") and (os.environ.get("MASTER_MODEL") or M.CONFIG.get("master_model")):
			extra["model"] = os.environ.get("MASTER_MODEL") or M.CONFIG.get("master_model")
		if not asked:
			extra["asked_at"] = ts_now()
		if batch:
			extra["batch"] = batch
		if prov.get("blocks"):
			known = {int(e["id"]) for e in ledger_events(False) if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
			bad = [t for t in prov["blocks"] if t not in known]
			if bad:
				sys.exit("--blocks: no such task %s (see t-list --all); nothing added" % ", ".join("T%d" % t for t in bad))
	if q_unlabelled_default(question):
		print("WARNING: the question labels option (b) or later but no option (a): label EVERY option, also the default "
		      '("(a) keep ... (b) ..."), so a reply "a" is never ambiguous', file=sys.stderr)
	d = asked or time.strftime("%Y-%m-%d")
	title = title or (board + ": " + question[:50]).strip(": ")
	opts = M.q_options(question)
	dval = None
	if default:	# 9.6.0: what a bare "OK" means; a letter picks that option
		k = default.strip().strip("()").lower()
		dval = ("(%s) %s" % (k, opts[k]) if k in opts else default.strip())
	if ledger_mode():
		n = ledger_append([dict({"kind": "q", "id": None, "event": "add", "title": title, "board": board, "where": where, "asked": d,
		                         "text": question, "default": dval, "project": project}, **extra)], new_kind="q", question_block=question_block)
		if prov.get("blocks"):	# 10.2.0: the blocked tasks wait for the author from now on
			ledger_append([{"kind": "t", "id": t, "event": "wait", "action": "start", "reason": "question", "q": n, "date": d} for t in prov["blocks"]])
			write_view("t")
	else:
		n = max([q_num(e) for e in opn + ans] + [0]) + 1
		opn.append(_q_block(n, title, d, board, where, question, dval, project, prov.get("task"), pictures))
	if not default and opts and not approval:
		print("WARNING: Q%d has options %s but no --default: a bare OK will be ambiguous (q-add --default a|TEXT)" % (n, "/".join(sorted(opts))), file=sys.stderr)
	old = None
	waiting = _waiting_tasks() if supersedes else ()
	if supersedes:	# 9.9.0: the old question moves to Answered as superseded
		old = next((e for e in opn if q_num(e) == supersedes), None)
		if old is None:
			print(f"WARNING: --supersedes Q{supersedes}: not an open question (nothing superseded)", file=sys.stderr)
		elif ledger_mode():
			ledger_append([{"kind": "q", "id": supersedes, "event": "superseded", "by": n, "date": d}])
		else:
			opn.remove(old)
			old = re.sub(r"(?m)^- Status: .*$", f"- Status: answered {d}", old).rstrip("\n") + f"\n- Answer: superseded by Q{n}\n"
			ans.append(old)
	q_save(head, opn, ans)
	print(f"added Q{n}: {title}" + (f" (Q{supersedes} superseded)" if supersedes and old is not None else ""))
	_print_freed(waiting)
	M.plugin_event("q_add", id=n, title=title, board=board, where=where, asked=d, text=question, default=dval, project=project,
	             supersedes=supersedes if old is not None else None, **_qt_paths(q_path()))
	if question_block is not None:
		_item_event_saved(question_block)
	return n


def is_unassigned(e):
	"""Return True when the task/question entry E has no project: no `- Project:` line, or the master has still to decide it."""
	return q_field(e, "Project") in ("", PROJECT_UNDECIDED)


def entry_project(e):
	"""Project label of a question/task entry (10.9.0); entries without a `- Project:` line belong to the default project."""
	if M.PROJECTS:
		return q_field(e, "Project ID") or "home"
	return q_field(e, "Project") or task_project(None)


def q_list(show_all=False, full=False, project=None, unassigned=False, master=False):
	"""List the author queue, pending master replies or all conversations, optionally filtering by project."""
	ledger_hint()
	head, opn, ans = q_load()
	if master or show_all:
		threads, author = conversations()
		hits = 0
		for n, block in author.items():
			if (unassigned and not is_unassigned(block)) or (project and entry_project(block) != project):
				continue
			if master and threads[n]["turn"] != "master":
				continue
			hits += 1
			print(block if full else f"Q{n} [{q_field(block, 'Status')}] {q_title(block)} · {entry_project(block)}")
			if threads[n]["turn"] == "master":
				print(reply_hint(n, threads[n]))
		if master:
			if not hits:
				print("No questions waiting for master")
			print_unhandled_answers(project, unassigned)
			return
	if unassigned:
		opn = [e for e in opn if is_unassigned(e)]
		ans = [e for e in ans if is_unassigned(e)]
	if project is not None:
		opn = [e for e in opn if entry_project(e) == project]
		ans = [e for e in ans if entry_project(e) == project]
	if not opn:
		print("no open questions")
	for e in sorted(opn, key=lambda e: (q_asked_dates(e)[1], q_num(e))):
		a, l = q_asked_dates(e)
		names = _picture_names(e)
		if full:
			print(e)
			if names:
				print("  Pictures: " + names)
		else:
			ok = M.q_ok(e)
			print(f"Q{q_num(e)} [asked {a}, last {l}] {q_title(e)} | board {q_field(e, 'Board')} | where {q_field(e, 'Where')}" + (f" | tasks {q_field(e, 'Tasks')}" if q_field(e, "Tasks") else "") + f" | {q_field(e, 'Question')[:110]}" + (f" | {ok}" if ok else "") + (f" | pictures: {names}" if names else ""))
	if opn:
		nxt = min(opn, key=lambda e: (q_asked_dates(e)[1], q_num(e)))
		print(f"ASK NEXT: Q{q_num(nxt)} {q_title(nxt)}  (then: master.py q-asked {q_num(nxt)})")
	if show_all:
		for e in ans:
			names = _picture_names(e)
			print(f"Q{q_num(e)} ANSWERED {q_field(e, 'Status')}: {q_title(e)} -> {q_field(e, 'Answer')[:110]}" + (f" | pictures: {names}" if names else ""))
	print_unhandled_answers(project, unassigned)


def q_find(n, opn):
	"""Return the open question entry number N from OPN, or exit when it is not open."""
	for e in opn:
		if q_num(e) == n:
			return e
	sys.exit(f"Q{n} is not open (see q-list)")


def q_asked(n, reason=None):
	"""reason (10.2.0): why the question is asked again (shown as re-asked N (reasons))."""
	head, opn, ans = q_load()
	e = q_find(n, opn)
	d = time.strftime("%Y-%m-%d")
	if ledger_mode():
		ev = {"kind": "q", "id": n, "event": "asked", "date": d, "asked_at": ts_now()}
		if reason:
			ev["reason"] = reason
		ledger_append([ev])
	opn[opn.index(e)] = re.sub(r"(?m)^- Asked: (\S+) \(last: \S+\)$", lambda m: f"- Asked: {m.group(1)} (last: {d})", e)
	q_save(head, opn, ans)
	ok = M.q_ok(e)
	print(f"Q{n}: last asked {d}" + (f" | {ok}" if ok else ""))
	M.plugin_event("q_asked", id=n, title=q_title(e), date=d, **_qt_paths(q_path()))	# 10.1.0


def _qt_paths(view, key="questions_path"):
	"""10.1.0 payload paths of a question/task event: the view file and, in ledger mode, the ledger."""
	out = {key: view}
	try:
		if ledger_mode():
			out["ledger_path"] = ledger_path()
	except Exception:
		pass
	return out


def answer_type(text, default=None):
	"""default-ok (a bare OK/yes when the question has a default), option (a single option letter), else free-text."""
	t = str(text or "").strip().lower().rstrip(".!")
	if t in ("ok", "okay", "yes", "default", "ok default", "fine", "go", "go ahead") and default:
		return "default-ok"
	if re.fullmatch(r"\(?[a-e]\)?", t):
		return "option"
	return "free-text"


def _answer_records(events):
	"""Tracked answers in ledger order, with their handling receipts. A later reopen or ask on the same question marks them `reopened`."""
	answers = {}
	for ev in events:
		if ev["kind"] == "q" and (ev["event"] == "reopen" or _asks_author(ev)):	# acts on the earlier answers of that question
			for old in answers.values():
				if old["id"] == ev["id"]:
					old["reopened"] = True
			continue
		ref = ev.get("answer_id")
		if ev["kind"] != "q" or not isinstance(ref, str) or not ref:
			continue
		if ev["event"] == "answer" and not ev.get("imported"):
			answers[ref] = dict(ev)
		elif ev["event"] == "handled" and ref in answers and ev["id"] == answers[ref]["id"] and ev.get("by"):
			answers[ref].update(handled_by=ev["by"], handled_at=ev.get("ts"))
	return answers


def unhandled_answers(events=None):
	"""Outstanding answers, newest ledger event first."""
	if events is None:
		events = ledger_events(False)
	return [ev for ev in reversed(list(_answer_records(events).values())) if not ev.get("handled_by") and not ev.get("reopened")]


def answer_warning(ev):
	"""Format an outstanding answer warning with linked tasks and a compact excerpt."""
	tasks = tasks_text(ev.get("answer_tasks"))
	linked = f" ({tasks})" if tasks else ""
	return f"ANSWERED, NOT HANDLED: Q{ev['id']}{linked} {ev['answer_title']}: " + " ".join(ev["text"].split())[:80]


def print_unhandled_answers(project=None, unassigned=False):
	"""Print up to ten outstanding answer warnings in scope and count any remaining."""
	events = ledger_events(False)
	pending = unhandled_answers(events)
	if pending and (project is not None or unassigned):
		opened, closed = ledger_replay("q", events)
		visible = {q_num(b) for b in opened + closed if (is_unassigned(b) if unassigned else entry_project(b) == project)}
		pending = [ev for ev in pending if ev["id"] in visible]
	for ev in pending[:10]:
		print(answer_warning(ev))
	if len(pending) > 10:
		print(f"ANSWERED, NOT HANDLED: {len(pending) - 10} more")


def _record_answer_links(ev, block, events):
	"""Record the task links present at the answer, including tasks waiting on it."""
	n = ev["id"]
	tasks = [int(t) for t in re.findall(r"T(\d+)", q_field(block, "Tasks"))]
	tasks.extend(t for t, facts in task_facts(events).items() if n in task_ids(facts.get("q")))
	if any(e["kind"] == "t" and "on" in e for e in events):
		waits = {}
		ledger_replay("t", events, waits=waits)
		tasks.extend(t for t, (refs, _, _) in waits.items() if f"Q{n}" in refs)
	ev.update(answer_title=q_title(block), answer_tasks=list(dict.fromkeys(tasks)), answered_at=ts_now())


def _handled_event(answer, actor, **fields):
	"""Build a handling receipt with the answer identifiers, actor and extra fields."""
	return dict(kind="q", id=answer["id"], event="handled", answer_id=answer["answer_id"], by=actor, **fields)


def _handled_events(events, requested, task_events, actor):
	"""Build explicit and linked-task receipts while the ledger is locked."""
	if requested and not actor:
		sys.exit("q-handled needs the claimed master session.")
	answers = _answer_records(events)
	unknown = requested.keys() - {ev["id"] for ev in answers.values()}
	if unknown:
		sys.exit("No tracked answer for " + ", ".join(f"Q{n}" for n in sorted(unknown)))
	tasks = {int(e["id"]) for e in task_events}
	result = []
	for ev in answers.values():
		if ev.get("handled_by"):
			continue
		if ev["id"] in requested:
			result.append(_handled_event(ev, actor, note=requested[ev["id"]].get("note", "")))
		else:
			linked = tasks.intersection(ev.get("answer_tasks", ()))
			linked.update(int(e["id"]) for e in task_events if (e["event"] == "link" and ev["id"] in task_ids(e.get("q")))
			              or f"Q{ev['id']}" in (e.get("on") or ()))
			if linked:
				result.append(_handled_event(ev, actor, task=min(linked)))
	return result


def q_handled(numbers, note=""):
	"""Acknowledge the outstanding answers to one or more questions."""
	if not ledger_mode():
		sys.exit("q-handled needs the ledger. Run master.py ledger-import first.")
	ledger_append([dict(kind="q", id=n, event="handled", note=note) for n in numbers])
	print("Answers handled: " + ", ".join(f"Q{n}" for n in numbers))


def q_answer(n, text, date=None, atype=None, revision=None, decision=None, *, dashboard=False, track=True):
	"""Record an answer or a structured picture decision through the regular closing and task-release flow."""
	if not text.strip():
		sys.exit("Answer cannot be empty")
	head, opn, ans = q_load()
	e = q_find(n, opn)
	waiting = _waiting_tasks()
	d = date or time.strftime("%Y-%m-%d")
	answer = {"kind": "q", "id": n, "event": "answer", "date": d, "text": text, "answered_at": ts_now(),
	          "answer_type": atype or answer_type(text, M.q_default(e))}
	author_chat = False
	if ledger_mode():
		evs = ledger_events(False)
		add = next((x for x in evs if x.get("kind") == "q" and x.get("event") in ("add", "ask") and str(x.get("id")) == str(n)), {})
		author_chat = add.get("event") == "ask"
		if author_chat:
			revision = question_threads(evs)[n]["revision"] if revision is None else revision
			if not track:
				chat_write("close", n, text, revision=revision)
				return
		if decision is not None:
			answer["decision"] = decision
		if revision is not None:
			answer["_revision"] = revision
		if track and not author_chat:
			answer["answer_id"] = os.urandom(16).hex()
		blocked = [t for t in (add.get("blocks") or []) if any(x.get("kind") == "t" and x.get("event") == "wait" and x.get("q") == n
		                                                    and x.get("action") == "start" and str(x.get("id")) == str(t) for x in evs)]
		ends = [{"kind": "t", "id": t, "event": "wait", "action": "end", "reason": "question", "q": n, "date": d} for t in blocked]
		ledger_append([answer, *ends], dashboard_answer=dashboard)
		if blocked:	# 10.2.0: the tasks this question blocked stop waiting
			write_view("t")
	if track and (dashboard or author_chat or (answer.get("answer_id") and not answer.get("recorded_by"))):
		_notice_answer(n, text, answer, decision, dashboard)
	opn.remove(e)
	e = re.sub(r"(?m)^- Status: .*$", f"- Status: answered {d}", e).rstrip("\n") + f"\n- Answer: {_task_text(text)}\n"
	ans.append(e)
	q_save(head, opn, ans)
	print(f"Q{n} answered {d}" + (" and is waiting for master" if author_chat else " and moved to Answered"))
	_print_freed(waiting)
	M.plugin_event("q_answer", id=n, title=q_title(e), date=d, text=text, **_qt_paths(q_path()))


def _notice_answer(n, text, answer, decision, dashboard):
	"""Post saved author input without relying on a particular master fence."""
	project = project_ids(ledger_events(False)).get(("q", str(n)))
	notice = (f"Picture review for Q{n}: {decision['action']}. See master.py q-show {n}." if decision
	          else f"Answer for Q{n}: " + " ".join(text.split())[:200] + f". See master.py q-show {n}.")
	try:
		M.post("dashboard" if dashboard else "question-answer", notice, quiet=True, project_id=project, answer_id=answer.get("answer_id"))
	except OSError as ex:
		print(f"Q{n} saved. Inbox unavailable: {ex}", file=sys.stderr)


def q_review(n, action, option=None, note="", revision=None, *, dashboard=False):
	"""Validate an approval decision and save a readable answer with the choice and note."""
	opened, _, _, threads = question_snapshot()
	block = q_find(n, opened)
	options = approval_options(block)
	if not options:
		sys.exit(f"Q{n} has no approval options.")
	if not isinstance(note, str) or len(note) > 4000 or "\0" in note:
		sys.exit("A review note can have up to 4000 characters.")
	note = note.strip()
	decision = {"action": action, "note": note}
	if action == "approve" and isinstance(option, str) and option in options:
		if not any(row.get("option") == option and row["available"] for row, _ in q_picture_entries(block)):
			sys.exit(f"Picture {option} is unavailable.")
		name = os.path.basename(options[option])
		text = f"Approved {option} ({name})"
		decision.update(option=option, picture=name)
	elif action == "redo" and option is None and note:
		text = "Redo requested"
	else:
		sys.exit("Approve a picture by letter or request a redo with a note.")
	if note:
		text += "\n" + note
	q_answer(n, text, revision=threads[n]["revision"] if revision is None else revision, decision=decision, dashboard=dashboard)


# ---- open-tasks file (numbered tasks file in the repo, master-only, like the questions file) ----
T_HEAD = ("# Open tasks\n\n"
          "Numbered T<n>; written ONLY by the master session (hook + master.py). The master copies the user's TODO items in (`t-add`),\n"
          "marks progress (`t-status N \"doing: ...\"`) and closes them (`t-done N \"result\"`, moves to Done). Agents report to the master,\n"
          "never edit this file. `master.py t-list [--all] [--full]`. Each entry self-contained: what, source, status, where the work is.\n")
T_HEAD = M.CONFIG.get("tasks_head") or T_HEAD	# 10.0.0: head of a NEW tasks view


def t_path():
	"""Return the tasks markdown file ($MASTER_TASKS_FILE or tooling `tasks_file`)."""
	return os.environ.get("MASTER_TASKS_FILE") or os.path.join(M.REPO, M.TOOLING.get("tasks_file", "docs/open-tasks.md"))


def t_load(active_waits=None, dependencies=None):
	"""Return (head, open entries, done entries), optionally including wait data from the same ledger replay."""
	if ledger_mode():
		view_check("t")
		opn, done = ledger_replay("t", ledger_events(), active_waits=active_waits, dependencies=dependencies)
		return _view_head(t_path(), T_HEAD), opn, done
	return _legacy_t_load()


def _legacy_t_load():
	"""Return (head, open entries, done entries) parsed from the tasks markdown file."""
	try:
		text = _read_markdown(t_path())
	except FileNotFoundError:
		text = T_HEAD
	head, _, rest = text.partition("\n## Open\n")
	open_txt, _, done_txt = rest.partition("\n## Done\n")
	split = lambda t: [x.strip("\n") + "\n" for x in re.split(r"(?m)^(?=### T\d+ )", t) if x.startswith("### T")]
	return head.rstrip("\n") + "\n", split(open_txt), split(done_txt)


def t_save(head, opn, done):
	"""Persist the tasks: in ledger mode regenerate the markdown view, otherwise rewrite the tasks file directly."""
	if ledger_mode():
		write_view("t")
		return
	master_only_write(rel_repo(t_path()))
	with open(t_path(), "w", newline="") as f:
		f.write(head + "\n## Open\n\n" + "\n".join(opn) + "\n## Done\n\n" + "\n".join(done))


def t_num(e):
	"""Return the task number of the markdown entry E."""
	return int(re.match(r"### T(\d+) ", e).group(1))


def t_find(n, opn):
	"""Return the open task entry number N from OPN, or exit when it is not open."""
	for e in opn:
		if t_num(e) == n:
			return e
	sys.exit(f"T{n} is not open (see t-list)")


def _brief_task_number(open_tasks, title, project):
	"""Find an open task created for this brief label in the same project."""
	return next((t_num(e) for e in open_tasks if q_field(e, "Source") == "brief" and
	             q_field(e, "Project") == project and (not M.PROJECTS or entry_project(e) == (project if project in M.PROJECTS.rows else "home"))
	             and e.splitlines()[0].partition(" | ")[2] == title), None)


def t_add(task, title, source="user", added=None, category=None, batch=None, project=None, only_provider=None, after=None, reuse_brief=False, before_add=None, est=None):
	"""category, batch (10.2.0): optional ledger fields (ledger mode). project (10.9.0): target project label; default
	MASTER_TASK_PROJECT, then the configured home name for home tasks. only_provider: the provider that may run the task (ledger mode).
	AFTER is a dependency list stored atomically with the new task.
	With reuse_brief, return the existing open task for the brief label when present. BEFORE_ADD runs under the allocation lock."""
	owner = _named_home_owner(project)
	project = _project_arg(project)
	use_ledger = ledger_mode()
	if only_provider and not use_ledger:
		sys.exit("--only-provider needs the ledger: run `master.py ledger-import` once")
	if after is not None and not ledger_mode():
		sys.exit("--after needs the ledger: run `master.py ledger-import` once")
	d = added or time.strftime("%Y-%m-%d")
	if use_ledger:
		ev = {"kind": "t", "id": None, "event": "add", "title": title, "added": d, "source": source, "project": project, "text": task, **owner}
		ev.update({k: v for k, v in (("category", category), ("batch", batch), ("only_provider", only_provider)) if v})
		if after is not None:
			ev["on"] = _task_wait_refs(after)
		n = ledger_append([ev], new_kind="t", reuse_brief_task=reuse_brief, before_add=before_add)
		write_view("t")
	else:
		path = t_path()
		me = master_only_write(rel_repo(path))
		os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			master_only_write(rel_repo(path), locked=True, me=me)
			with PC.state_files().locked(path, PC.state_files().COMMAND_WAIT):
				head, opn, done = _legacy_t_load()
				match = _brief_task_number(opn, title, project) if reuse_brief else None
				n = match if match is not None else max([t_num(e) for e in opn + done] + [0]) + 1
				if before_add:
					before_add(n)
				if match is not None:
					return match
				opn.append(_with_project(_t_block(n, title, d, source, task), project))
				_atomic_write_bytes(path, (head + "\n## Open\n\n" + "\n".join(opn) + "\n## Done\n\n" + "\n".join(done)).encode("utf-8"))
	if not reuse_brief:
		print(f"added T{n}: {title}")
	if not reuse_brief or not use_ledger or ev.get("id") == n:
		M.plugin_event("t_add", id=n, title=title, source=source, added=d, project=project, text=task, **({"est": est} if est else {}), **_qt_paths(t_path(), "tasks_path"))
	if not reuse_brief:
		_print_similar(n, title, task)
	return n


def _print_similar(n, title, task):
	"""After t-add: name the similar open tasks that are not started, with the t-amend command."""
	opened = t_load()[1]
	project = next((entry_project(e) for e in opened if t_num(e) == n), None)
	opn = [e for e in opened if t_num(e) != n and entry_project(e) == project]
	if not opn:
		return
	if ledger_mode():
		idle = not_started_task_ids()
	else:
		idle = {t_num(e) for e in opn if q_field(e, "Status").lower().startswith("open")} - _agent_task_ids()
	for num, name in similar_tasks(title, task, [e for e in opn if t_num(e) in idle]):
		print(f'similar task not started: T{num} {name}\n  to extend it instead: master.py t-amend {num} "extra instructions"')


def t_amend(n, text):
	"""Append extra instructions to open task N that is not started (ledger event "amend"); the original text stays."""
	text = str(text).strip()
	if not text or len(text) > 4000:
		sys.exit("Extra instructions need 1 to 4000 characters.")
	head, opn, done = t_load()
	e = next((x for x in opn if t_num(x) == n), None)
	if e is None:
		if any(t_num(x) == n for x in done):
			sys.exit(f"T{n} is closed: add a new task with t-add")
		sys.exit(f"T{n} is not open (see t-list)")
	if is_prerelease(e):
		sys.exit(_amend_refusal(n))
	d = time.strftime("%Y-%m-%d")
	if ledger_mode():
		ledger_append([{"kind": "t", "id": n, "event": "amend", "date": d, "text": text}])	# refuses a started task
	elif not q_field(e, "Status").lower().startswith("open") or n in _agent_task_ids():
		sys.exit(_amend_refusal(n))
	opn[opn.index(e)] = _with_amendment(e, d, text)
	t_save(head, opn, done)
	print(f"T{n} amended: {q_title(e)}")
	M.plugin_event("ledger_event", kind="t", id=n, type="amend", fields=json.dumps({"text": text}), **_qt_paths(t_path(), "tasks_path"))


PRERELEASE_STATUS = "DONE, PRE-RELEASE"
POSTRELEASE_STATUS = "PAUSED (POST-RELEASE)"
WAIT_STATUS = "BLOCKED: waits for "


def is_paused(block):
	"""Return True when the Status line of the task block starts with PAUSED (any case) but not with PAUSED (POST-RELEASE)."""
	return (q_field(block, "Status") or "").lower().startswith("paused") and not is_postrelease(block)


def is_prerelease(block):
	"""Return True when the Status line of the task block starts with DONE, PRE-RELEASE (any case): finished, waiting for the release."""
	return (q_field(block, "Status") or "").lower().startswith(PRERELEASE_STATUS.lower())


def is_postrelease(block):
	"""Return True when the Status line of the task block starts with PAUSED (POST-RELEASE) (any case): paused until the next release is completed."""
	return (q_field(block, "Status") or "").lower().startswith(POSTRELEASE_STATUS.lower())


def wait_reason(block):
	"""Return "waits for Q416, T271: NOTE" when the Status line of the task block is the derived BLOCKED state of t-block, else ""."""
	m = re.match(r"BLOCKED: (waits for (?:[QT]\d+|version [0-9]).*?)(?: \(\d{4}-\d\d-\d\d\))?$", q_field(block, "Status") or "")
	return m.group(1) if m else ""


def task_block_info(wait, blocked_by_provider=False):
	"""Return the active dependency references and the existing question and block-kind fields."""
	refs, questions = (wait["remaining"], wait["questions"]) if wait else ([], [])
	return {"block_kind": "question" if questions else "task" if refs else "provider" if blocked_by_provider else "",
	        "blocking_questions": questions, "blocked_by": refs}


def _display_task_block(block, wait, links=False):
	"""Format an active wait for the CLI, with OSC 8 dashboard links on a terminal."""
	if wait:
		refs = wait["remaining"]
		numbers = ", ".join(refs)
		label = numbers
		if links and sys.stdout.isatty():
			try:
				with open(os.path.join(M.STATE, "dashboard-port"), encoding="utf-8") as f:
					port = int(f.read().strip())
			except (OSError, ValueError):
				port = 0
			if 0 < port <= 65535:
				label = ", ".join(f"\033]8;;http://127.0.0.1:{port}/v2/dashboard#{ref}\033\\{ref}\033]8;;\033\\"
				                  if re.fullmatch(r"[QT][0-9]+", ref) else ref for ref in refs)
		return block.replace("\n- Status: " + WAIT_STATUS + numbers, "\n- Status: Blocked by: " + label, 1)
	return block


def list_task_waits():
	"""Print one line for each task with an unmet dependency."""
	active_waits = {}
	for e in t_load(active_waits)[1]:
		n = t_num(e)
		display = _display_task_block(e, active_waits.get(n))
		if display != e:
			print(f"T{n} [{q_field(display, 'Status')}] {q_title(e)}")


def is_held(block):
	"""Return True when the open task block is PAUSED, DONE, PRE-RELEASE, PAUSED (POST-RELEASE) or BLOCKED by t-block: such a task stays in the
	open list and is skipped by the task loop, the hooks and the dashboard activity views (the one test behind all these states)."""
	return is_paused(block) or is_prerelease(block) or is_postrelease(block) or bool(wait_reason(block))


def _waiting_tasks():
	"""Return the numbers of the open tasks that are BLOCKED by t-block now."""
	return {t_num(e) for e in t_load()[1] if wait_reason(e)}


def _print_freed(before):
	"""Print which of the tasks BEFORE (numbers that were BLOCKED by t-block) are free now."""
	free = sorted(t_num(e) for e in t_load()[1] if t_num(e) in before and not is_held(e)) if before else []
	if free:
		print("no longer blocked: " + ", ".join(f"T{n}" for n in free))


def t_list(show_all=False, full=False, project=None, paused_only=False, unassigned=False, only_provider=None, flat=False):
	"""Print the open tasks (active first, then the paused ones) and, with show_all, the done tasks.

	project keeps only that project's entries; paused_only lists just the paused open tasks; unassigned (10.10.0) keeps only
	the entries without a project (see is_unassigned); only_provider keeps only the tasks bound to that provider (`- Only provider:` line).
	A task bound to a provider that cannot be used now is listed as BLOCKED with the reason (derived, not stored).
	Paused and pre-release tasks are grouped under their reason (one line with short titles); flat keeps one line per task, full prints every field.
	"""
	ledger_hint()
	active_waits = {}
	head, opn, done = t_load(active_waits)
	bound = task_only_providers() if ledger_mode() else {}
	if only_provider is not None:
		opn = [e for e in opn if bound.get(t_num(e)) == only_provider]
		done = [e for e in done if bound.get(t_num(e)) == only_provider]
	if unassigned:
		opn = [e for e in opn if is_unassigned(e)]
		done = [e for e in done if is_unassigned(e)]
	if project is not None:
		opn = [e for e in opn if entry_project(e) == project]
		done = [e for e in done if entry_project(e) == project]
	if paused_only:
		opn, show_all = [e for e in opn if is_paused(e)], False
	if not opn:
		print("no paused tasks" if paused_only else "no open tasks")
	summ, spans = {}, {}
	if ledger_mode():	# 10.2.0: tokens/time of tasks with tokens events; open time counted up to now
		evs = ledger_events(False)
		summ, spans = task_token_summary(evs), task_spans(evs)
	tok = lambda e: (" | tokens: " + tokens_note(summ[t_num(e)], span_text(spans.get(t_num(e))))) if t_num(e) in summ else ""
	prog = progress_states()
	why, groups = {}, {}
	for e in sorted(opn, key=lambda x: (is_held(x), t_num(x))):
		if not (full or flat) and (is_paused(e) or is_prerelease(e) or is_postrelease(e)):
			reason = re.sub(r"\s*\(\d{4}-\d\d-\d\d\)$", "", q_field(e, "Status"))
			extra = f" (+{amendment_count(e)} extra)" if amendment_count(e) else ""
			groups.setdefault(reason, []).append(f"T{t_num(e)} {q_title(e)[:40]}{extra}")
			continue
		state = prog.get(t_num(e)) if q_field(e, 'Status').lower().startswith('open') and t_num(e) in prog else q_field(e, 'Status')
		block = ""
		if bound.get(t_num(e)) and not is_held(e) and not state.lower().startswith(("review", "blocked")):
			why.setdefault((bound[t_num(e)], t_num(e)), task_block_reason(bound[t_num(e)], t_num(e)))
			block = why[(bound[t_num(e)], t_num(e))]
		display = _display_task_block(e, active_waits.get(t_num(e)), links=True)
		if display != e:
			state = q_field(display, "Status")
		if full:
			print(display + (f"- BLOCKED: {block}\n" if block else ""))
		else:
			print(f"T{t_num(e)} [{'blocked' if block else state}] {q_title(e)} | {q_field(e, 'Task')[:110]}"
			      + (f" | +{amendment_count(e)} extra instructions (t-show {t_num(e)})" if amendment_count(e) else "")
			      + (f" | only provider {bound[t_num(e)]}" + (f", BLOCKED: {block}" if block else "") if bound.get(t_num(e)) else "") + tok(e))
	for reason, items in groups.items():
		print(f"[{reason[:100]}] {len(items)}: " + "; ".join(items))
	if show_all:
		for e in done:
			print(f"T{t_num(e)} DONE {q_title(e)} -> {q_field(e, 'Result')[:110]}{tok(e)}")


def t_status(n, text):
	"""Set the progress status text of open task N and record it in the ledger."""
	head, opn, done = t_load()
	e = t_find(n, opn)
	d = time.strftime("%Y-%m-%d")
	if ledger_mode():
		ledger_append([{"kind": "t", "id": n, "event": "status", "date": d, "text": text}])
	opn[opn.index(e)] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {text} ({d})", e)
	t_save(head, opn, done)
	print(f"T{n}: {text}")
	M.plugin_event("t_status", id=n, title=q_title(e), date=d, text=text, **_qt_paths(t_path(), "tasks_path"))


def t_pause(n, reason=""):
	"""Pause open task N (ledger event "pause"): it stays in the open list with Status PAUSED and the reason."""
	head, opn, done = t_load()
	t_find(n, opn)
	reason = " ".join(str(reason).split())[:300]
	item_event("t", n, "pause", {"reason": reason})
	print(f"T{n} paused" + (f": {reason}" if reason else ""))


def t_resume(n):
	"""Resume paused task N (ledger event "resume"): Status returns to open. Exit with a message when the task is not paused.
	On a task BLOCKED by t-block it ends the wait; a wait behind another state (PAUSED) stays and is printed."""
	head, opn, done = t_load()
	if not is_held(t_find(n, opn)):
		sys.exit(f"T{n} is not paused")
	item_event("t", n, "resume", {})
	left = wait_reason(t_find(n, t_load()[1]))
	print(f"T{n} resumed" + (f", still BLOCKED: {left}" if left else ""))


def _blockable_task(n, opened):
	"""Return task N if it can wait for a dependency, else exit."""
	block = t_find(n, opened)
	if is_prerelease(block):
		sys.exit(f"T{n} is {PRERELEASE_STATUS}: t-resume {n} reopens it first")
	return block


def _release_version(text):
	"""Parse a numeric MAJOR.MINOR.PATCH release into a comparable tuple."""
	return tuple(map(int, text.split("."))) if re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}", text) else None


def _task_wait_refs(value, allow_clear=False):
	"""Parse a dependency list like 'Q4, after T2, after version 11.5.0' into ordered ledger references."""
	value = value.strip().lower()
	if allow_clear and value in ("", "none"):
		return []
	value = re.sub(r"\bafter\s+(?=[qt][0-9]|version\s)", "", value)
	value = re.sub(r"\bversion\s+(?=[^,\s])", "version=", value)
	refs = list(dict.fromkeys("version " + x[8:] if x.startswith("version=") else x.upper() for x in re.split(r"[,\s]+", value) if x))
	bad = [x for x in refs if not (re.fullmatch(r"[QT][1-9][0-9]*", x) or x.startswith("version ") and _release_version(x[8:]))]
	if bad or not refs:
		sys.exit("--on needs question or task numbers or versions such as Q416,T271,version 11.5.0" + (f" (not: {', '.join(bad)})" if bad else ""))
	return refs


def _check_task_wait(ev, events):
	"""Check dependency targets and cycles against the ledger held under the write lock."""
	n, refs, waits = ev["id"], ev["on"], {}
	known = {"%s%s" % (str(e.get("kind")).upper(), e.get("id")) for e in events
	         if e.get("event") == "add" or (e.get("kind") == "q" and _asks_author(e))}
	if f"T{n}" in refs:
		sys.exit(f"T{n} cannot wait for itself")
	bad = [x for x in refs if not x.startswith("version ") and x not in known]
	if bad:
		sys.exit(f"no such question or task: {', '.join(bad)} (see q-list --all, t-list --all)")
	if ev["event"] != "add":
		_blockable_task(n, ledger_replay("t", events, waits)[0])
		paths, seen = [[x] for x in refs if x.startswith("T")], set()
		while paths:
			path = paths.pop()
			for x in waits.get(int(path[-1][1:]), ((),))[0]:
				if x == f"T{n}":
					sys.exit(f"T{n} cannot wait in a circle: " + " -> ".join([x] + path + [x]))
				if x.startswith("T") and x not in seen:
					seen.add(x)
					paths.append(path + [x])


def t_block(n, on, note="", question=None, require_question=None):
	"""Let open task N wait for the questions, tasks and minimum kit versions ON (ledger event "block"). Replaces an earlier wait of N.
	Exits for an unknown number, for N itself and for a wait in a circle. QUESTION is a (title, text) pair for a new question.
	REQUIRE_QUESTION is a selected question that must still be open."""
	if not ledger_mode():
		sys.exit("t-block needs the ledger: run `master.py ledger-import` once")
	head, opn, done = t_load()
	task = _blockable_task(n, opn)
	if question is not None:
		title, text = question
		qid = q_add(text, title=title, project=entry_project(task) if M.PROJECTS else q_field(task, "Project") or None,
		            question_block={"kind": "t", "id": n, "event": "block", "date": time.strftime("%Y-%m-%d")})
		print(f"T{n} waits for Q{qid}")
		return
	refs = _task_wait_refs(on)
	item_event("t", n, "block", {"on": refs, "reason": " ".join(str(note).split())[:300]}, require_question=require_question)
	e = t_find(n, t_load()[1])
	print(f"T{n} BLOCKED: {wait_reason(e)}" if wait_reason(e) else f"T{n} waits for {', '.join(refs)}: " + (
		"shown when it is resumed (" + q_field(e, "Status") + ")" if is_held(e) else "not blocked, nothing of it is open"))


def t_prerelease(n, note=""):
	"""Mark open task N as finished but unreleased (ledger event "prerelease"): it stays in the open list with Status
	DONE, PRE-RELEASE (+ note) and is skipped like a paused task. t-release closes it; t-resume / t-status reopen it."""
	head, opn, done = t_load()
	t_find(n, opn)
	note = " ".join(str(note).split())[:300]
	item_event("t", n, "prerelease", {"reason": note})
	print(f"T{n} {PRERELEASE_STATUS}" + (f": {note}" if note else ""))
	_print_freed({t_num(e) for e in opn if wait_reason(e)} - {n})


def t_postrelease(n, note=""):
	"""Pause open task N until the next release is completed (ledger event "postrelease"): it stays in the open list with Status
	PAUSED (POST-RELEASE) (+ note) and is skipped like a paused task. t-release reopens it; t-resume / t-status reopen it by hand."""
	head, opn, done = t_load()
	t_find(n, opn)
	note = " ".join(str(note).split())[:300]
	item_event("t", n, "postrelease", {"reason": note})
	print(f"T{n} {POSTRELEASE_STATUS}" + (f": {note}" if note else ""))


def t_release(project=None, note="", *, numbers=None, all_projects=False, dry_run=False):
	"""Close the selected pre-release tasks and reopen post-release tasks in the project scope. Return the IDs closed or previewed."""
	name = None if all_projects else _project_scope(project)
	scope = f" of project {name}" if name else ""
	_, opn, _ = t_load()
	hit = sorted(t_num(e) for e in opn if is_prerelease(e) and (name is None or (entry_project(e) if M.PROJECTS else q_field(e, "Project")) == name))
	if numbers is not None:
		selected = set(numbers)
		invalid = sorted(selected.difference(hit))
		if invalid:
			sys.exit(f"{tasks_text(invalid)} must be open and {PRERELEASE_STATUS} in the release scope{scope}")
		hit = [n for n in hit if n in selected]
	if not dry_run:
		M.plugin_report()
		for n in hit:
			t_done(n, note or "released")
			if ledger_mode():	# T282: link to the pushed commit and kit version for t-trace
				pushes = [e.get("hash") for e in ledger_events(False) if e.get("kind") == "push"]
				ver = M.kit_version()
				ledger_append([{"kind": "t", "id": n, "event": "release", "push": pushes[-1] if pushes else "", "version": ver, "note": note or "released"}])
		_, opn, _ = t_load()
	print(f"{'would close' if dry_run else 'released'} {len(hit)} task(s){scope}" + (": " + ", ".join(f"T{n}" for n in hit) if hit else ""))
	post = sorted(t_num(e) for e in opn if is_postrelease(e) and (name is None or (entry_project(e) if M.PROJECTS else q_field(e, "Project")) == name))
	if not dry_run:
		for n in post:
			t_resume(n)
	if dry_run or post:
		print(f"{'would reopen' if dry_run else 'reopened'} {len(post)} PAUSED (POST-RELEASE) task(s){scope}" + (": " + ", ".join(f"T{n}" for n in post) if post else ""))
	return hit


def t_pause_project(project, reason="", resume=False, unassigned=False):
	"""Pause (or, with resume, resume) every open task of the Project label PROJECT (unassigned, 10.10.0: every open task without a
	label); print each affected task and return their numbers."""
	head, opn, done = t_load()
	name = "(unassigned)" if unassigned else _project_scope(project)
	hit = [t_num(e) for e in sorted(opn, key=t_num) if ((is_unassigned(e)) if unassigned else (entry_project(e) if M.PROJECTS else q_field(e, "Project") or "") == name) and (is_paused(e) if resume else not is_held(e) or wait_reason(e))]
	for n in hit:
		t_resume(n) if resume else t_pause(n, reason)
	print(f"{'resumed' if resume else 'paused'} {len(hit)} task(s) of project {name}" + (": " + ", ".join(f"T{n}" for n in hit) if hit else ""))
	return hit


PUSH_LIMIT_DEFAULT = 3


def push_limit(override=None):
	"""Return the daily push limit: OVERRIDE, else config `push_limit_per_day`, else 3 (0 = no limit)."""
	for v in (override, getattr(M, "CONFIG", {}).get("push_limit_per_day")):
		if v is not None and str(v).strip() != "":
			try:
				return max(0, int(v))
			except (TypeError, ValueError):
				sys.exit("push limit must be a whole number (0 = off): %r" % (v,))
	return PUSH_LIMIT_DEFAULT


def pushes_today(events=None):
	"""Return the ledger push events (dicts) recorded on the local date of today, oldest first."""
	today = time.strftime("%Y-%m-%d")
	return [e for e in (events if events is not None else ledger_events(False)) if e.get("kind") == "push" and str(e.get("ts", ""))[:10] == today]


def push_record(commit):
	"""Append a ledger event for one pushed commit hash (7-64 hex digits; a hash already recorded is not added twice)."""
	commit = (commit or "").strip().lower()
	if not re.fullmatch(r"[0-9a-f]{7,64}", commit):
		sys.exit("usage: master.py push-record HASH   (HASH = 7-64 hex digits of the pushed commit)")
	if any(e.get("kind") == "push" and str(e.get("hash", "")).startswith(commit[:7]) and (str(e["hash"]).startswith(commit) or commit.startswith(str(e["hash"])))
	       for e in ledger_events(False)):
		print("push %s already recorded" % commit)
		return
	ledger_append([{"kind": "push", "id": 0, "event": "push", "hash": commit}])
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
	for ev in ledger_events(False):
		if ev.get("kind") != "t" or str(ev.get("id")) != str(n):
			continue
		if ev.get("event") == "add" and add is None:
			add = _epoch(ev.get("ts")) if not ev.get("imported") else None
			add = add if add is not None else _epoch(ev.get("added"))
		elif ev.get("event") == "status" and start is None and not str(ev.get("text")).lower().startswith(("open", "idle")):
			start = _epoch(ev.get("ts"))
	return start if start is not None else add


def _write_log_size(n):
	"""11.0.0: return (files, plus, minus) summed from STATE/write-log.jsonl (written by the PreToolUse hook) since task N started, or None."""
	path = os.path.join(M.STATE, "write-log.jsonl")
	since = _task_start_epoch(n) or 0
	owner = project_ids(ledger_events(False)).get(("t", str(n)), "home") if M.PROJECTS else None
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
		prov = (M.session_provider() or "").strip().lower()
	except Exception:
		pass
	if not prov:
		try:
			lk = M.read_lock() or {}
			prov = (lk.get("provider") or "").strip().lower()
		except Exception:
			pass
	model = ""
	try:
		stats_path = os.path.join(M.STATE, "session-stats.jsonl")
		if os.path.isfile(stats_path):
			lk = M.read_lock() or {}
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
					matches = M.P.is_session_key(sid, owner_id)
					if matches:
						model = rm
						if rp:
							prov = rp
	except Exception:
		pass
	return model, prov


def t_done(n, text, date=None, outcome=None, superseded_by=None, duplicate_of=None, auto_size=False, models=None, complexity="", quality=None, confidence="", confidence_note=""):
	"""outcome (10.2.0): done|failed|superseded|cancelled|duplicate (stored only when given; --superseded-by / --duplicate-of imply it).
	auto_size (10.5.0): when True, sums the hook's write log since the task started (files/plus/minus) and records a size event."""
	head, opn, done = t_load()
	e = t_find(n, opn)
	d = date or time.strftime("%Y-%m-%d")
	outcome = outcome or ("superseded" if superseded_by else "duplicate" if duplicate_of else None)
	# Resolve attribution before ledger_mode: the quality store below also records outcomes in legacy mode.
	cur_model, cur_prov = _current_session_model_provider()
	if ledger_mode():
		evs_to_add = []
		if auto_size:
			sz = _write_log_size(n)
			if sz:
				evs_to_add.append({"kind": "t", "id": n, "event": "size", "files": sz[0], "plus": sz[1], "minus": sz[2], "date": d})
		ev = {"kind": "t", "id": n, "event": "done", "date": d, "text": text}
		try:
			mq_path = os.path.join(M.KIT_DIR, "model_quality.py")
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
		ev.update({k: v for k, v in (("outcome", outcome), ("superseded_by", superseded_by), ("duplicate_of", duplicate_of)) if v})
		evs_to_add.append(ev)
		ledger_append(evs_to_add)
	if any(v not in (None, "") for v in (quality, complexity, confidence, confidence_note, models)):
		try:
			mq = _load_model_quality(os.path.join(M.KIT_DIR, "model_quality.py"))
			persist_models = models if models is not None else ([{"provider": cur_prov, "model": cur_model}] if cur_model else [])
			mq.record_task_outcome(M.PROJECT, n, persist_models, complexity, quality, confidence, confidence_note,
			                       category="", title=q_title(e), note=text, config=M.CONFIG)
		except Exception:
			pass
	opn.remove(e)
	e = re.sub(r"(?m)^- Status: .*$", f"- Status: done {d}", e).rstrip("\n") + f"\n- Result: {text}\n"
	done.append(e)
	t_save(head, opn, done)
	print(f"T{n} done {d} and moved to Done")
	_print_freed({t_num(x) for x in opn if wait_reason(x)})
	M.plugin_event("t_done", id=n, title=q_title(e), date=d, text=text, **_qt_paths(t_path(), "tasks_path"))

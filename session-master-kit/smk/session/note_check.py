"""The second half of the pre-compaction guard: the handover note names every running agent and every task in progress, as whole words.

A blocking hook (end of turn, compaction) is refused for this at most MAX_BLOCKS times per crossing of the context limit; after that the
note only gets a warning. The count lies in the record of the crossing and goes with it."""
import json
import os
import re
import sys

from smk.ledger import access
from smk.base import platform_compat as PC
from smk.base.flat import submod

MAX_BLOCKS = 3
MAX_TASKS = 15	# a note of the template's size holds one line per task up to about this many; the newest work first
STARTED = ("doing", "working", "in_progress", "in progress", "started", "active")
RECORD = "precompact-guard.json"
RANGE = re.compile(r"(?<![\w-])T(\d+)\s?(?:-|\u2013|\.\.)\s?T(\d+)(?![\w-])")
READ_MS = 20	# a hook does not wait for a writer: the check is left out instead


class Released(str):
	"""A reason that no longer blocks: the line for the prompt is a warning."""


def _missing(text, names):
	"""The NAMES that TEXT does not hold as whole words."""
	return [n for n in names if not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(n), text)]


def _missing_tasks(text, numbers):
	"""The task NUMBERS, as `T<n>`, that TEXT names neither as a word nor inside a range `T1-T3`."""
	ranges = [(int(a), int(b)) for a, b in RANGE.findall(text)]
	return _missing(text, ["T%d" % n for n in numbers if not any(a <= n <= b for a, b in ranges)])


def _locked_to_a_session(state):
	"""True when the master lock names a session. Without one every session counts as master and the blocks of one crossing would
	start anew whenever another session is over the limit."""
	try:
		with open(os.path.join(state, "master.json"), encoding="utf-8") as f:
			lock = json.load(f)
		return bool(lock.get("session_id") or lock.get("thread_id"))
	except (OSError, ValueError, AttributeError):
		return False


def _values(path):
	"""{key: value} of the open tasks of the ledger PATH with their status and progress records: from its database by key when there is
	one (a restore of a large ledger takes too long for a hook), else from the ledger."""
	from smk.ledger import database, revisions
	db = revisions.database_for(path) if revisions.database_for else None
	if db and os.path.isfile(db):
		out = {}
		con = database._connect(db, readonly=True)
		try:
			con.execute("PRAGMA busy_timeout=%d" % READ_MS)
			rows = con.execute("SELECT key, value FROM vals WHERE key >= 'T' AND key < 'U' AND instr(key, '/') = 0 "
			                   "AND instr(value, '\"stage\":\"closed\"') = 0 AND instr(value, '\"stage\": \"closed\"') = 0").fetchall()
			for key, value in rows:
				task = out[key] = json.loads(value)
				hit = con.execute("SELECT value FROM vals WHERE key = ?", (key + "/progress",)).fetchone()
				progress = json.loads(hit[0]) if hit else {}
				if hit:
					out[key + "/progress"] = progress
				if task.get("stage") == "status" and progress.get("state") != "in_progress":	# only then the status text decides
					sub = con.execute("SELECT key, value FROM vals WHERE key > ? AND key < ?", (key + "/stage/", key + "/stage0"))
					out.update((k, json.loads(v)) for k, v in sub)
		finally:
			con.close()
		return out
	return revisions.load(path).values


def in_progress(values):
	"""The numbers of the open tasks that are in progress, the last one worked on first: a progress record `in_progress`, or a latest
	status that starts like work (STARTED) and no progress record that holds the task."""
	latest = {}	# task -> (order, text) of its latest status
	for key in list(values):
		found = re.fullmatch(r"(T\d+)/stage/(\d+)\.(\d+)", key)
		if found and values.get(found[1], {}).get("stage") == "status":
			order = (int(found[2]), int(found[3]))
			value = values[key]
			if value.get("stage") == "status" and order >= latest.get(found[1], ((0, 0), ""))[0]:
				latest[found[1]] = (order, str(value.get("text", "")))
	out = []
	for key in list(values):
		if not re.fullmatch(r"T\d+", key) or values[key].get("stage") not in ("open", "status"):
			continue
		progress = values.get(key + "/progress") or {}
		order, text = latest.get(key, ((0, 0), ""))
		if progress.get("state") == "in_progress" or (progress.get("state") not in ("blocked", "review", "paused")
		                                               and text.lower().startswith(STARTED)):
			out.append((progress.get("updated_at") or 0, order, int(key[1:])))
	return [n for _, _, n in sorted(out, reverse=True)]


def _count(state):
	"""Note one more block of this crossing."""
	path = os.path.join(state, RECORD)
	with open(path, encoding="utf-8") as f:
		record = json.load(f)
	record["note_blocks"] = record.get("note_blocks", 0) + 1
	tmp = "%s.tmp.%d" % (path, os.getpid())
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(record, f)
	PC.replace_atomic(tmp, path)


def reasons(note, state, blocking, agents):
	"""[one reason] that says what the handover NOTE does not name, [] when it names everything, there is no ledger or anything fails.
	AGENTS() lists the running agents. No check without a master lock that names a session."""
	try:
		if not _locked_to_a_session(state):
			return []
		access.current(submod)
		from smk.ledger import places
		path = places.ledger_path()
		if not (os.path.isfile(path) or os.path.isdir(path + ".history")):
			return []
		with open(note, encoding="utf-8", errors="replace") as f:
			text = f.read()
		names = _missing(text, [str(a["agent"]) for a in agents() if a.get("agent")])
		tasks = _missing_tasks(text, in_progress(_values(path))[:MAX_TASKS])
		parts = ["%s %s" % (what, ", ".join(found)) for what, found in (("running agents", names), ("tasks in progress", tasks)) if found]
		if not parts:
			return []
		line = "the handover does not name %s" % " and ".join(parts)
		with open(os.path.join(state, RECORD), encoding="utf-8") as f:
			used = json.load(f).get("note_blocks", 0)
		if used >= MAX_BLOCKS:
			warning = "%s (blocked %d times, not blocking any more)" % (line, MAX_BLOCKS)
			if blocking:
				print("WARNING: " + warning, file=sys.stderr)
				return []
			return [Released(warning)]
		if blocking:
			_count(state)
		return [line]
	except Exception:
		return []

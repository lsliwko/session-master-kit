"""Which author messages each session was shown: a master write does not pass over a message its session has not seen.

One rule: an author message saved after the stored baseline (the latest author message of every question when this record was
first used) holds the writes of a session until it was printed whole to that session. Only what was printed is recorded."""
import os

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.ledger import host
from smk.ledger import replay
from smk.ledger import store

SESSIONS_KEPT = 200
PRINT_MAX = 9000	# agent hosts cut a tool result above 10000 characters: more than this does not count as read


def _path():
	return os.path.join(host.up("STATE"), "author-shown.json")


def _dashboard():
	return bool(os.environ.get("SESSION_MASTER_DASHBOARD_WRITE"))


def _session():
	"""PID of the calling agent session; None for the dashboard and for calls without a session (never checked, never recorded)."""
	return None if _dashboard() else host.up("session_pid")()


def _load():
	status, data, _ = PC.state_files().load_json(_path(), dict)
	if status == "missing":
		return {}
	data = data or {}	# a record that cannot be used takes an empty baseline: a new one "now" would release every held message
	data.setdefault("baseline", {})
	return data


def _update(change):
	"""Run CHANGE on the record under its lock and save it; the record as changed."""
	data = {}
	try:
		with open(_path() + ".lock", "a+") as lock:
			host.up("lock_ex")(lock)
			data = _load()
			change(data)
			PC.state_files().write_json(_path(), data)
	except OSError:
		pass	# not recorded: the next write shows the message again
	return data


def _latest(thread):
	"""Revision of the latest author message of THREAD, 0 without one."""
	return max((rev for rev, _ in thread.get("author_marks", ())), default=0)


def _record(threads=None):
	"""The record; the baseline is taken from THREADS (default: the ledger now) when there is none yet."""
	data = _load()
	if "baseline" in data:
		return data
	if threads is None:
		threads = replay.question_threads(store.ledger_events(False))
	baseline = {str(n): _latest(t) for n, t in threads.items() if _latest(t)}
	return _update(lambda d: d.setdefault("baseline", baseline))


def mark(shown, pid=None):
	"""Record for this session that SHOWN ({Q number: author message revisions}) was printed to it."""
	pid = pid or _session()
	if not pid or not shown:
		return

	def change(data):
		sessions = data.setdefault("sessions", {})
		row = sessions.pop(str(pid), {})
		for n, revisions in shown.items():
			row[str(n)] = sorted(set(row.get(str(n), ())) | set(revisions))
		sessions[str(pid)] = row	# the newest writer last
		for old in list(sessions)[:-SESSIONS_KEPT]:
			del sessions[old]
	_update(change)


def _unshown(data, threads, n, pid):
	"""(revision, message) of the author messages of question N that hold the writes of session PID."""
	thread = threads.get(n, {})
	floor = data.get("baseline", {}).get(str(n), 0)
	seen = data.get("sessions", {}).get(str(pid), {}).get(str(n), ())
	return [(rev, thread["messages"][i]) for rev, i in thread.get("author_marks", ()) if rev > floor and rev not in seen]


def current(n, pid, events):
	"""True when this session was shown the latest author message of question N, or it has none."""
	latest = _latest(replay.question_threads(events).get(n, {}))
	return not latest or latest in _load().get("sessions", {}).get(str(pid), {}).get(str(n), ())


def refuse(numbers, pid=None, events=None):
	"""Print the author messages of NUMBERS that this session missed, record the printed ones and raise, so that nothing is written."""
	pid = pid or _session()
	if not pid or not numbers:
		return
	threads = replay.question_threads(store.ledger_events(False) if events is None else events)
	data = _record(threads)
	missed = [(n, rev, message) for n in numbers for rev, message in _unshown(data, threads, n, pid)]
	if not missed:
		return
	lines, shown, size = [], {}, 0
	for n, rev, message in missed:
		line = "Q%d: author message of %s, not shown to this session before:\n%s" % (n, message["time"], PC.terminal_text(message["text"]))
		size += len(line)
		if lines and size > PRINT_MAX:
			lines.append("%d more not printed here: repeat the command to read them." % (len(missed) - len(lines)))
			break
		lines.append(line)
		shown.setdefault(n, []).append(rev)
	if not os.environ.get("SMK_REQUEST_WAITING"):	# a run from the waiting folder: nobody reads its output
		mark(shown, pid)
	names = ", ".join("Q%d" % n for n in dict.fromkeys(n for n, _, _ in missed))
	raise KitError("\n".join(lines) + "\nNothing was written: an author message of %s was not shown to this session (q-show). "
	               "Read it, then repeat the command." % names)


def check_write(events, pid):
	"""Under the ledger lock, before EVENTS are saved: a master message, receipt or close must not pass over an author message
	this session missed, also one saved after the command's own check."""
	questions = [ev for ev in events if ev["kind"] == "q" and not ev.get("imported")]
	if not questions:
		return
	_record()	# the baseline is older than the first author message saved from now on
	numbers = [int(ev["id"]) for ev in questions if str(ev.get("id")).isdigit() and (
		ev["event"] in ("reply", "reopen", "handled") or ev["event"] == "edit" and "text" in ev
		or ev["event"] in ("close", "answer") and ev.get("closure") == "master")]
	if not _dashboard():
		refuse(numbers, pid)


def answers_recorded(changes, pid):
	"""An author message the session records itself (question, follow-up, answer) is one it has seen."""
	typed = [int(d["id"]) for d in changes if d["kind"] == "q" and d.get("event") in ("ask", "followup", "answer") and not d.get("imported")]
	if typed and pid and not _dashboard():
		threads = replay.question_threads(store.ledger_events(False))
		mark({n: [_latest(threads[n])] for n in typed if n in threads}, pid)


def shown_block(n, printed_messages, size, threads):
	"""q-show printed SIZE characters in all, with the last PRINTED_MESSAGES messages of question N (None: all of them), taken from THREADS."""
	thread = threads.get(n)
	if not thread or size > PRINT_MAX:
		return
	_record(threads)
	first = 0 if printed_messages is None else len(thread["messages"]) - printed_messages
	revisions = [rev for rev, i in thread.get("author_marks", ()) if i >= first]
	if revisions:
		mark({n: revisions})


def note_printed(text):
	"""Record the author messages that TEXT (inbox or hook output) holds in full: the answer notice or the reminder line."""
	if "Q" not in text or len(text) > PRINT_MAX:
		return
	pid = _session()
	if not pid:
		return
	threads = replay.question_threads(store.ledger_events(False))
	data, shown = _record(threads), {}
	lines = text.split("\n")
	for n, thread in threads.items():
		head = "Author question Q%d (revision %d):" % (n, thread["revision"])
		for rev, message in _unshown(data, threads, n, pid):
			flat = PC.terminal_text(" ".join(message["text"].split()))
			notice = "Answer for Q%d: %s. See master.py q-show %d." % (n, flat, n)
			if any(notice in line or head in line and line.endswith(" \u2014 author: " + flat) for line in lines):
				shown.setdefault(n, []).append(rev)
	mark(shown, pid)

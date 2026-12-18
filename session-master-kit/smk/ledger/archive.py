"""Closed questions in the monthly archives, task waits released by answers, provider bindings of tasks."""
import os
import re
import sys
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import item_facts
from smk.ledger import replay


def archived_question_paths():
	"""Return the monthly ledger archive paths in replay order."""
	import glob
	pattern = os.path.join(os.path.dirname(places.ledger_path()), "archive", "ledger-*.jsonl")
	return sorted(glob.glob(pattern))


def archived_question_events(ids=None):
	"""Read archived question events, optionally limited to the given IDs."""
	return [ev for path in archived_question_paths() for _, ev, _ in store.read_jsonl(path, store._is_event)
	        if ev is not None and ev.get("kind") == "q" and str(ev["id"]).isdigit()
	        and (ids is None or int(ev["id"]) in ids)]


def archived_questions(ids, threads=None):
	"""Read the requested closed question blocks from the monthly ledger archives."""
	if not ids:
		return {}
	events = archived_question_events(ids)
	if threads is not None:
		threads.update(replay.question_threads(events))
	return {replay.q_num(block): block for block in replay.ledger_replay("q", events)[1]}


def _question_releases(old, closing):
	"""Find open tasks whose wait includes questions and becomes fully satisfied by this ledger write."""
	before, after, announced = {}, {}, set()
	replay.ledger_replay("t", old, dependencies=before, announced=announced)
	if not before:
		return {}
	events = old + closing
	replay.ledger_replay("t", events, dependencies=after)
	releases = {n: dict(wait, announce=n not in announced) for n, wait in after.items()
	            if n in before and before[n]["remaining"] and not wait["remaining"] and wait["answered"]}
	if releases:
		questions = {replay.q_num(block): block for block in replay.ledger_replay("q", events)[1]}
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
	path = os.path.join(host.up("STATE"), "plugins", "task_progress", "task_progress.db")
	if os.path.isfile(path):
		try:
			with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
				conn.executemany("UPDATE task_progress SET state='idle' WHERE task_id=? AND state='blocked' AND updated_at<=?",
				                 [(n, released_at) for n in releases])
		except sqlite3.Error as ex:
			print(f"WARNING: could not clear released task progress: {ex}", file=sys.stderr)
	states = item_facts.progress_states(include_terminal=True)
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
			host.up("post")("task-wait", f"T{n} is free: {answers}; {next_step}", quiet=True, project_id=wait.get("project_id", "home"))
		except OSError as ex:
			print(f"WARNING: could not post release of T{n}: {ex}", file=sys.stderr)


def task_only_providers(events=None):
	"""{task number: provider} of the tasks bound to one provider (--only-provider)."""
	facts = item_facts.task_facts(events if events is not None else store.ledger_events(False))
	return {n: f["only_provider"] for n, f in facts.items() if f.get("only_provider")}


def task_block_reason(provider, n=None, kind=None):
	"""Return "" when PROVIDER can run work now, else why it cannot (unknown, not allowed, disabled, not installed, quota used up,
	allowance reserved for other kinds of work). KIND, or else the category of task N, is the kind of work that may pass a reserve."""
	kind = kind or (host.up("task_category")([n]) if n else None)
	ok, why = host.provider_usable(provider, host.up("STATE"), host.up("CONFIG"), master_provider=(host.up("read_lock")() or {}).get("provider"), kind=kind)
	return "" if ok else why

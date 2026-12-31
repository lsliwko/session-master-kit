"""Archived questions, task waits released by answers, provider bindings of tasks."""
import re
import sys
from smk.base.errors import KitError
from smk.ledger import items
from smk.ledger import entries
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store, records, revisions
from smk.ledger import item_facts
from smk.ledger import merge
from smk.ledger import replay


def archived_question_paths():
	"""The active ledger also tracks which questions have been archived."""
	return [places.ledger_path()]


def archived_question_events(ids=None):
	"""Read archived question facts from the same snapshot as the archive markers."""
	state = revisions.load(places.ledger_path())
	wanted = {int(k[9:]) for k in state.values if k.startswith("archive/Q")}
	if ids is not None:
		from smk.ledger import merge
		links = merge.recorded({k: state.values[k] for k in state.values if "/merge/" in k or "/unmerge/" in k})
		roots = {merge.root(links, n) for n in ids}
		wanted = {n for n in wanted if merge.root(links, n) in roots}
	if not wanted:
		return []
	facts = records.facts(state) if ids is None else items.all_events(["Q%d" % n for n in wanted])
	return [ev for ev in facts if ev["kind"] == "q" and ev["id"] in wanted]


def archived_questions(ids, threads=None):
	"""Read the requested closed question blocks from the unified ledger."""
	if not ids:
		return {}
	events = archived_question_events(ids)
	if threads is not None:
		threads.update(replay.question_threads(events))
	conversations = {}
	closed = replay.ledger_replay("q", events, author=conversations)[1]
	return {**conversations, **{replay.q_num(block): block for block in closed}}


def archived_task_events(ids):
	"""The facts of the requested archived tasks; like those of store.ledger_events they must not be changed."""
	state, _, facts = store.shared_facts()
	wanted = {n for n in ids if "archive/T%d" % n in state.values}
	return [ev for ev in facts if ev["kind"] == "t" and ev["id"] in wanted] if wanted else []


def archived_tasks(ids):
	"""Closed blocks of the requested archived tasks."""
	events = archived_task_events(ids)
	return {entries.t_num(block): block for block in replay.ledger_replay("t", events)[1]} if events else {}


def task_exists(n):
	"""True when the ledger holds task N: open, completed or archived."""
	return "T%d" % n in revisions.load(places.ledger_path()).values


def bookmarked_before(n):
	"""True when task N has a bookmark record, set or removed."""
	return "T%d/bookmark" % n in revisions.load(places.ledger_path()).values


def check_bookmarks(rows, bookmarks, project_of):
	"""A bookmark needs its item in ROWS or the archive; with several projects (PROJECT_OF names the one of a question entry) a bookmark
	in the archive takes the project of that item."""
	for ev in bookmarks:
		n, kind = ev["id"], ev["kind"]
		if any(row["kind"] == kind and row["event"] in ("add", "ask") and str(row["id"]) == str(n) for row in rows):
			continue
		archived = archived_questions({n}).get(n) if kind == "q" else archived_task_events({n})
		if not archived:
			raise KitError(f"{kind.upper()}{n} not found")
		if project_of:
			ev["project_id"] = project_of(archived) if kind == "q" else archived[-1]["project_id"]


def _question_releases(old, closing):
	"""Find open tasks whose wait includes questions and becomes fully satisfied by this ledger write."""
	if all(ev["kind"] == "q" or ev["event"] == "wait" for ev in closing) and not merge.may_wait(old, [ev["id"] for ev in closing if ev["kind"] == "q" and ev["id"]]):
		return {}	# only questions change, and no task waits for them
	before, after, announced = {}, {}, set()
	replay.ledger_replay("t", old, dependencies=before, announced=announced, checks_only=True)
	if not before:
		return {}
	events = old + closing
	replay.ledger_replay("t", events, dependencies=after, checks_only=True)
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
	"""Report the derived release. Independent progress holds belong to the progress plugin."""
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

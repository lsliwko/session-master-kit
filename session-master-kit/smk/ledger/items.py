"""The facts of single questions and tasks. One item needs only its own records, so opening a question costs no projection of the
whole ledger. What must be known about all items (the tasks that wait for or name a question, the topic of every question) is kept
per item and made again only for the items whose records changed. Only the present records are held, none of earlier revisions."""
from smk.ledger import host, places, records, revisions

_INDEX = {}	# ledger path -> (state, {head of a record key: [(position, key)]}) of the last restore asked for
_KEPT = {}	# (ledger path, "T" or "Q") -> (token, {head: (its records, its summary)})


def _index():
	"""(state, keys by item) of the ledger, made once per restore."""
	path = places.ledger_path()
	state = revisions.load(path)
	hit = _INDEX.get(path)
	if hit is None or hit[0] is not state:
		heads = {}
		for at, key in enumerate(state.values):
			heads.setdefault(key.partition("/")[0], []).append((at, key))
		hit = _INDEX[path] = (state, heads)
	return hit


def _part(heads):
	"""A state with the records of the items HEADS, the ID marks and the archive marks, in the order of the ledger."""
	state, index = _index()
	part = revisions.State()
	part.n, part.next_ids = state.n, state.next_ids
	rows = sorted(row for head in {*heads, "next", "archive"} for row in index.get(head, ()))
	part.values = {key: state.values[key] for _, key in rows}
	return part


def events(heads):
	"""The facts of the items HEADS ("Q7", "T12") as store.ledger_events gives them: without those of archived items."""
	return records.active(_part(heads))


def all_events(heads):
	"""The facts of the items HEADS, archived ones included."""
	return records.facts(_part(heads))


def _per_item(prefix, token, summarize):
	"""{number: summary} of every item of the kind PREFIX. summarize(facts) returns {number: summary} and gets the facts of the changed
	items only; a summary is kept while the records of its item and TOKEN stay equal."""
	state, index = _index()
	name = (places.ledger_path(), prefix)
	old = _KEPT.get(name)
	old = old[1] if old and old[0] == token else {}
	new, changed = {}, {}
	for head, rows in index.items():
		if head[:1] != prefix or not head[1:].isdigit():
			continue
		values = [(key, state.values[key]) for _, key in rows]
		hit = old.get(head)
		if hit and hit[0] == values:
			new[head] = hit
		else:
			changed[head] = values
	if changed:
		made = summarize(all_events(changed))
		for head, values in changed.items():
			new[head] = values, made.get(int(head[1:]))
	_KEPT[name] = token, new
	return {int(head[1:]): summary for head, (_, summary) in new.items() if summary is not None}


def _task_refs(facts):
	"""{task number: (references it ever waited for, question numbers its own events name)}."""
	out = {}
	for ev in facts:
		if ev["kind"] != "t":
			continue
		waits, named = out.setdefault(ev["id"], (set(), set()))
		waits.update(str(ref) for ref in ev.get("on") or ())
		q = ev.get("q")
		named.update(int(v) for v in (q if isinstance(q, list) else [q]) if str(v).isdigit())
	return out


def _refs():
	"""The references of every task, archived ones included: events() leaves those out."""
	return _per_item("T", None, _task_refs)


def waits_for(n):
	"""The stored waits (ledger_replay `dependencies`) of the tasks which may wait for question N."""
	ref = "Q%d" % n
	tasks = {t: waits for t, (waits, _) in _refs().items() if ref in waits}
	if not tasks:
		return {}
	heads = {"T%d" % t for t in tasks}
	heads.update(x for waits in tasks.values() for x in waits if x[:1] in ("T", "Q") and x[1:].isdigit())
	from smk.ledger import replay	# here: it needs the host at import, a loader of the dashboard alone has none
	dependencies = {}
	replay.ledger_replay("t", events(heads), dependencies=dependencies)
	return dependencies


def link_events(n):
	"""The facts which tell the tasks linked to question N."""
	ref = "Q%d" % n
	found = events([ref] + ["T%d" % t for t, (_, named) in _refs().items() if n in named])
	if "archive/" + ref in _index()[0].values:
		found = [ev for ev in all_events([ref]) if ev["kind"] == "q" and ev["id"] == n and ev["event"] == "add"] + found
	return found


def question_labels():
	"""{question number: the topic and project of its conversation}, archived ones included."""
	from smk.ledger import replay
	token = bool(host.up("PROJECTS"))	# the only setting a thread depends on
	return _per_item("Q", token, lambda facts: {n: {key: thread[key] for key in ("topic", "project", "project_id") if key in thread}
	                                            for n, thread in replay.question_threads(facts).items()})

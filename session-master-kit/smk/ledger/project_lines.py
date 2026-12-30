"""The lines of a project's own ledger copy (`smk.ledger.project_history`): whose a key is, how a line is cut and read, and what the
lines of one copy or of all copies say. Nothing here reads or writes a file."""
import json
import re

from smk.base import versions
from smk.base.errors import KitError
from smk.ledger import records, revisions


BY_TASKS = ("R:", "V:")	# owned by the projects of their tasks, not by an id of their own


def _root(key):
	"""The entry, agent run or review finding that decides who owns KEY (`T7`, `R:...`, `V:3`), None for the keys of the home project."""
	entry = re.match(r"(?:archive/)?([TQM]\d+)(?:/|$)", key)
	return entry[1] if entry else key.split("/")[0] if key.startswith(BY_TASKS) else None


def owners(key, values):
	"""The projects KEY belongs to under VALUES (key -> value): an entry to its own project, an agent run or finding to the projects of
	its tasks or, without a task, to its own, everything else to the home."""
	root = _root(key)
	value = values.get(root) or {}
	tasks = value.get("tasks") or [] if (root or "").startswith(BY_TASKS) else []
	return {(values.get("T%s" % n) or {}).get("project_id") or "home" for n in tasks} or {value.get("project_id") or "home"}


def _cut(raw, keys):
	"""The line of the revision RAW for the keys KEYS: unchanged when these are all of them, else only them and `part`."""
	row = json.loads(raw)
	names = list(row["put"])
	at = [i for i, name in enumerate(names) if name in keys]
	if len(at) == len(names):
		return raw
	return revisions.encode(dict(row, put={names[i]: row["put"][names[i]] for i in at}, part=[len(names), at]))[:-1]


def _row(line):
	"""The parsed LINE of a copy when it has the form of a revision, a part of one or a "moved" line, else None."""
	try:
		row = versions.loads(line)
		if type(row["n"]) is not int or row["n"] < 1:
			return None
		if "moved" in row:
			good = (set(row) == {"moved", "n"} or set(row) == {"moved", "n", "v"} and type(row["v"]) is int and row["v"] == 3) and all(isinstance(project, str) for project in row["moved"].values())
		else:
			good = type(row["v"]) is int and row["v"] in (2, 3) and isinstance(row["put"], dict) and row["put"]
			if good and row["v"] == 3:
				from smk.ledger import wire
				wire.checked({k: v for k, v in row.items() if k != "part"})
			if good and "part" in row:
				total, at = row["part"]
				good = type(total) is int and len(at) == len(row["put"]) and all(type(i) is int and 0 <= i < total for i in at) \
				       and all(a < b for a, b in zip(at, at[1:]))
	except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
		return None
	return row if good else None


def _note_moved(moved, row):
	"""Add a "moved" line to MOVED {entry: (number, project)}: the highest number counts, among equal ones the later line."""
	for ref, project in row["moved"].items():
		if row["n"] >= moved.get(ref, (0,))[0]:
			moved[ref] = (row["n"], project)


def _rows(data, report):
	"""[(place, line, row)] of the parts DATA without a cut-off last line, which is named in REPORT; KitError names a line that is none of a copy."""
	out = []
	for path, content in data:
		whole = revisions._complete(content)
		if whole != content:
			report.append("WARNING: the last line of %s is cut off and left out" % path)
		for i, line in enumerate(whole.splitlines(), 1):
			row = _row(line)
			if row is None:
				raise KitError("Line %d of %s is no line of a project history" % (i, path))
			out.append(("line %d of %s" % (i, path), line, row))
	return out


def _together(rows):
	"""{number: line} of the ledger from the ROWS of several copies and the numbers whose keys are not complete; KitError when two copies disagree."""
	whole, pieces = {}, {}
	for place, line, row in rows:
		n = row["n"]
		if "moved" in row:
			continue
		if "part" not in row:
			if whole.setdefault(n, line) != line:
				raise KitError("The copies disagree about revision %d (%s)" % (n, place))
			continue
		total, at = row.pop("part")
		head, items = pieces.setdefault(n, (row, [None] * total))
		if len(items) != total or dict(head, put=0) != dict(row, put=0) or any(items[i] not in (None, item) for i, item in zip(at, row["put"].items())):
			raise KitError("The copies disagree about revision %d (%s)" % (n, place))
		for i, item in zip(at, row["put"].items()):
			items[i] = item
	partly = []
	for n, (head, items) in pieces.items():
		known = [item for item in items if item]
		if n in whole:
			row = json.loads(whole[n])
			put = list(row["put"].items())
			if dict(head, put=0) != dict(row, put=0) or len(items) != len(put) or any(item and item != own for item, own in zip(items, put)):
				raise KitError("The copies disagree about revision %d" % n)
			continue
		if len(dict(known)) != len(known):
			raise KitError("The copies disagree about revision %d: one key has two places" % n)
		if None in items:
			partly.append(n)
		whole[n] = revisions.encode(dict(head, put=dict(known)))[:-1]
	return whole, sorted(partly)


def _alone(rows):
	"""{number: revision} from the ROWS of one copy: the parts of a revision joined, entries that moved away with their present owner."""
	have, moved = {}, {}
	for _, _, row in rows:
		if "moved" in row:
			_note_moved(moved, row)
			continue
		row = {key: value for key, value in row.items() if key != "part"}
		if row["n"] in have:
			have[row["n"]]["put"].update(row["put"])
		else:
			have[row["n"]] = dict(row, put=dict(row["put"]))
	for ref, (_, project) in moved.items():
		last = max((n for n, row in have.items() if ref in row["put"]), default=None)
		if last:
			have[last]["put"][ref] = dict(have[last]["put"][ref], project_id=project)
	return have


def restore_time(ts):
	"""Preserve a neighbouring timestamp when it has the offset required for a new revision."""
	from datetime import datetime
	from smk.base import timefmt
	try:
		if datetime.fromisoformat(ts).tzinfo is not None:
			return ts
	except (TypeError, ValueError):
		pass
	return timefmt.format_local(offset=True)


def _filled(have, end):
	"""Use the closest preceding timestamp or the first known one for a missing revision."""
	ts = have[min(have)]["ts"] if have else None
	out = []
	for n in range(1, end + 1):
		row = have.get(n) or dict(v=3, n=n, by="restore", project="home", ts=restore_time(ts), op="gap", put={"gap": {"schema": 1, "n": n}})
		ts = row["ts"]
		out.append(row)
	return out


def _facts(state, project):
	"""The facts of PROJECT in a replayed STATE, in a comparable form."""
	return sorted(json.dumps(fact, sort_keys=True) for fact in records.facts(state)
	              if fact["event"] != "watermark" and fact.get("project_id", "home") == project)


def _next_ids(rows):
	"""The next free number of every kind over ROWS of all copies: one copy alone can know a lower one."""
	top = revisions.State().next_ids
	for _, _, row in rows:
		for key, value in row.get("put", row.get("moved")).items():
			root = _root(key) or "R:"
			if not root.startswith(BY_TASKS):
				top[root[0]] = max(top[root[0]], int(root[1:]) + 1)
			elif key in ("next/T", "next/Q", "next/M"):
				top[key[-1]] = max(top[key[-1]], value["next"] if isinstance(value, dict) else value)
	return top

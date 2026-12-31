"""The window "Search logs" of the Questions panel: what was said in questions and tasks, from the ledger alone. No log and no index is read."""
import collections
import re
import threading

from smk.base import timefmt
from smk.ledger import merge, revisions
from smk.project.names import UNDECIDED
from smk.search import log_config
from smk.search.log_readers import chosen, when
from smk.search.log_search import short
from smk.search.log_words import STOP

SHOWN = 200  # turns in the window, the newest ones
HEAD = re.compile("[QT][0-9]+")
TITLES = ("title", "answer_title", "topic", "project")
# the fields of all records of a question or task which hold what a person or the master wrote, and those with such records inside
WORDS = ("text", "reason", "note", "confidence_note", "checks", "left", "recheck", "quiet_questions", "caption", "label", "board", "where", "demo", "review", "raw")
INSIDE = ("decision", "_attachments", "actions", "proposed_answers")
_EARLIER, _LOCK = {}, threading.Lock()  # ledger path -> (its last revision read, {question or task: the earlier forms of its record})


def _earlier(path, n):
	"""The titles, topics and projects which questions and tasks had up to revision N. Each revision is read once in a process."""
	with _LOCK:
		at, seen = _EARLIER.get(path, (0, {}))
		if at > n:  # another ledger stands there now
			at, seen = 0, {}
		if at < n:
			for revision in revisions.history(path, after=at):
				at = revision["n"]
				for key, row in revision["put"].items():
					if HEAD.fullmatch(key) and isinstance(row, dict):
						form = {name: row[name] for name in (*TITLES, "project_id") if row.get(name)}
						forms = seen.setdefault(key, [])
						if form not in forms:
							forms.append(form)
			_EARLIER[path] = at, seen
		return seen


def _written(row):
	"""What a person or the master wrote into a record, for the search and the exclusions alike. No titles, states, ids or words of the program."""
	yield from (row[name] for name in WORDS if isinstance(row.get(name), str))
	for name in INSIDE:
		for part in row[name] if isinstance(row.get(name), list) else [row.get(name)]:
			yield from _written(part) if isinstance(part, dict) else ()


def _holds(text, words):
	"""WORDS stand in TEXT already, as whole words, however the lines are broken."""
	text, words = " ".join(text.split()), " ".join(words.split())
	return words in text and re.search(r"(?<!\w)" + re.escape(words) + r"(?!\w)", text)


def _texts(row):
	"""All titles and texts of a record, with those of copied turns."""
	yield from (row[name] for name in (*TITLES, "default") if isinstance(row.get(name), str))
	yield from _written(row)
	for part in row.get("history") or ():
		yield from _texts(part) if isinstance(part, dict) else ()


def _stays(settings, rows):
	"""Nothing in ROWS, all records of one question or task, belongs to a project or topic which is left out."""
	owners, texts = set(), set()
	for row in rows:
		named = settings.listed.find(row.get("project"))
		owners.update(key for key in (row.get("project_id"), named and named["key"]) if key)
		texts.update(_texts(row))
	return settings.shows(owners or {"home"}, texts | {" ".join(text.split()) for text in texts})


def search(path, query, project=None):
	"""{items: the turns which hold every word of QUERY, newest first; more: there are older ones}. A word may be the beginning of a longer one,
	a number and a word of up to three letters or like "which" may not. PROJECT: only what has this name or none yet. A question or task of
	which anything is left out (settings log_search) is gone as a whole, before anything is counted."""
	words = [word.casefold() for word in re.findall(r"\w+", query)]
	wanted = [re.compile(r"\b" + word + (r"\b" if len(word) < 4 or word[-1].isdigit() or word in STOP else "")) for word in words]
	if not wanted:
		return {"items": [], "more": False}
	settings, state = log_config.Settings(), revisions.load(path)
	values = state.values
	links = merge.recorded({key: values[key] for key in values if "merge/" in key})
	found, records, told, judged = [], collections.defaultdict(list), collections.defaultdict(set), {}
	# why a task is blocked was said at a time of its own: a message beside the text of the task
	for key, row in ((key, row) for key, record in values.items() if isinstance(record, dict) for row in (record, record.get("dependency"))):
		ref, _, part = key.partition("/")
		head = values.get(ref) if HEAD.fullmatch(ref) else None
		if not isinstance(row, dict) or not isinstance(head, dict):
			continue
		whole = f"Q{merge.root(links, int(ref[1:]))}" if ref[0] == "Q" else ref  # merged questions are read, and left out, as one
		records[whole].append(row)
		if part.startswith(("body", "progress", "release/", "wait/", "script_result/")):  # words of another record again, and words of the program
			continue
		if part.startswith("notice/") and row.get("task"):  # the result of this task: when it is left out, the question is too
			told[whole].add(f"T{row['task']}")
		text = ""
		for words_of in _written(dict(row, text=chosen(values, key, row)[0]) if row.get("turn") == "answer" else row):
			if words_of != "-" and not _holds(text, words_of):	# a dash: no board, no place
				text = f"{text}\n{words_of}".strip()
		text = text or (row.get("title") if key == ref and ref[0] == "T" else "")
		if not text:
			continue
		said = "Task" if ref[0] == "T" else "Author" if row.get("side") == "author" and row.get("closure") != "master" else "Master"
		title = head.get("title") or ""
		line = f"{ref} {title} - {text}"
		records[whole].append({"text": line})
		folded = line.casefold()
		if all(word in folded for word in words) and all(word.search(folded) for word in wanted):
			at = when(row)
			found.append((timefmt.parse_utc(at) or 0, int(part) if part.isdigit() else 0, whole, head, dict(ref=ref, title=title, said=said, time=at, text=text)))
	found.sort(key=lambda hit: hit[:2], reverse=True)
	earlier = _earlier(path, state.n) if settings.excludes() and found else {}
	items = []

	def stays(ref):
		"""The question or task REF by its own records and earlier forms: the topics of its project count for no other item."""
		if ref not in judged:
			members = [f"Q{n}" for n in (int(ref[1:]), *merge.members(links, int(ref[1:])))] if ref[0] == "Q" else [ref]
			judged[ref] = _stays(settings, [*records[ref], *(form for one in members for form in earlier.get(one, ()))])
		return judged[ref]

	for _, _, whole, head, item in found:
		label = settings.listed.read(head.get("project"), head.get("project_id"))
		if project not in (None, label) and label != UNDECIDED:
			continue
		if not settings.excludes() or all(map(stays, (whole, *told[whole]))):
			items.append(dict(item, text=short(item["text"], 400, query), project=label, project_id=head.get("project_id") or "home"))
			if len(items) > SHOWN:
				break
	return {"items": items[:SHOWN], "more": len(items) > SHOWN}

"""The promised views of `master.py query`: their columns and the rows made from the ledger values.

A column is only added, never renamed or removed, without a new major version of the kit; VERSION counts the additions. Only what these
rows hold is in the query database: a view for one project is made by leaving the other rows out. Absolute paths are shortened and
keys and e-mail addresses masked in every text. Standard library and the ledger package only.
"""
import os
import re
import time

from smk.base import timefmt
from smk.ledger import records

VERSION = 1

VIEWS = {
	"v_about": "version INTEGER, built_at TEXT, revision INTEGER, project TEXT",
	"v_tasks": "number INTEGER, project TEXT, title TEXT, state TEXT, priority TEXT, owner TEXT, category TEXT, topic TEXT, "
	           "created_at TEXT, updated_at TEXT, completed_at TEXT, archived INTEGER",
	"v_questions": "number INTEGER, project TEXT, topic TEXT, title TEXT, state TEXT, to_whom TEXT, created_at TEXT, updated_at TEXT, "
	               "asked_at TEXT, answered_at TEXT, waited_seconds INTEGER, turns INTEGER, archived INTEGER",
	"v_question_texts": "number INTEGER, project TEXT, turn INTEGER, side TEXT, kind TEXT, time TEXT, text TEXT",
	"v_task_links": "task INTEGER, project TEXT, kind TEXT, target TEXT",
	"v_tokens": "day TEXT, project TEXT, task INTEGER, model TEXT, kind TEXT, tokens INTEGER, seconds INTEGER",
	"v_runs": "job TEXT, task INTEGER, project TEXT, model TEXT, provider TEXT, kind TEXT, seconds INTEGER, tokens INTEGER, "
	          "result TEXT, finished_at TEXT",
	"v_findings": "id INTEGER, project TEXT, task INTEGER, review TEXT, change TEXT, place TEXT, claim TEXT, kind TEXT, state TEXT, "
	              "created_at TEXT",
}

_ITEM = re.compile(r"(?:archive/)?([TQ])(\d+)")
_SECRETS = re.compile(
	r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
	r"|ssh-(?:rsa|ed25519|dss) AAAA[A-Za-z0-9+/=]+"
	r"|(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{30,}"
	r"|xox[abprs]-[A-Za-z0-9\-]{10,}|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,})"
	r"|(?i:bearer)\s+[A-Za-z0-9._\-+/=]{16,}"
	# Whatever follows a secret word and `=`, `:` or `--word ` is hidden. Without `=` some prose stays: "password: see the manual",
	# two plain words after `:` ("rotate credentials") and a word about the option after `--word` ("--token flag").
	r"|(?:(?i:password|passwd|passphrase|pwd|secret|token|api[ _\-]?key)(?:\\?[\"'])?[ \t]*(?:(?:=>|:=|==|=)"
	r"|:(?![:=])(?![ \t]*(?:see|ask|read)[ \t]+(?:the|docs?|manual|README)\b)(?![ \t]*[A-Za-z][a-z]*[ \t]+[A-Za-z][a-z]*(?![^\s.,;:!?)])))"
	r"|--(?:password|passwd|passphrase|secret|token|api-key)(?=[ \t]+(?!--[a-z][a-z\-]*(?![\w\-]))\S)"
	r"(?![ \t]+(?:(?:see|ask|read)[ \t]+(?:the|docs?|manual|README)|(?:flag|option|argument|parameter|switch|field|value)s?)(?![\w\-]|\.\w)))"
	r"\s*(?:\\?\"(?:\\.|[^\"\\\n])*\\?\"|\\?'(?:\\.|[^'\\\n])*\\?'|(?:\\?[\"'])?[^\s\"']+)", re.DOTALL)
_ATEXT = r"\w.!#$%&'*+/=?^{|}~\-"
# A single-label domain is an address too, but not a version or a branch after `@`.
_EMAIL = re.compile(
	r"(?:\\?\"(?:[^\"\\\r\n]|\\.){1,64}\\?\"|(?<![%s])[%s]+)(?:@|%%40)"
	r"(?:(?:[\w\-]+\.)+(?:(?i:xn--)[A-Za-z0-9\-]+|[^\W\d_]{2,})|\[[\w.:]+\]|(?:\d{1,3}\.){3}\d{1,3}"
	r"|(?!(?:v\d[\w.]*|sha\d+|latest)(?![\w\-]))[^\W\d_][\w\-]*(?![\w\-]|\.\w))" % (_ATEXT, _ATEXT))
_ROOTS = r"(?:Users|home|private|var|tmp|opt|Volumes|etc|usr|Library|Applications|root|mnt|srv|workspace)"
_END = r"[^\s\"'`<>|,;()\[\]{}]"


def _address(match):
	"""The mask of an address. `owner/name@main` is a branch of a repository, not one."""
	local, _, domain = match[0].replace("%40", "@").rpartition("@")
	return match[0] if "/" in local and domain in ("main", "master", "HEAD") else "[email]"


def scrubber(roots=()):
	"""A function which shortens the absolute paths of a text to `…/name` and masks keys and e-mail addresses. ROOTS: further folders of this computer."""
	roots = sorted({os.path.abspath(r).rstrip("/\\") for r in (os.path.expanduser("~"), *roots) if r}, key=len, reverse=True)
	known = "".join(re.escape(r) + "|" for r in roots if len(r) > 1)
	paths = re.compile(r"(?<![\w.\-])(?:(?:%s~|/%s(?![\w.\-]))(?:[/\\]%s*)*|[A-Za-z]:\\%s*)" % (known, _ROOTS, _END, _END))
	users = re.compile(r"(?:/Users|/home|[A-Za-z]:[/\\]Users)[/\\][^/\\]+")

	def short(match):
		"""The last name of the path, never the name of a user's home folder."""
		path = match[0].rstrip(".:")
		tail = match[0][len(path):]
		bare = path.rstrip("/\\")
		if bare == "~" or bare in roots[:] or users.fullmatch(bare):
			return "…" + tail
		return "…/" + re.split(r"[/\\]", bare)[-1] + tail

	def scrub(value):
		"""VALUE without paths of this computer, keys and e-mail addresses; other types as they are."""
		if not isinstance(value, str):
			return value
		return _EMAIL.sub(_address, paths.sub(short, _SECRETS.sub("[key]", value)))
	return scrub


def _when(value):
	"""A ledger time (text with or without offset, or epoch seconds) as local `YYYY-MM-DD HH:MM:SS`, else None."""
	stamp = value if isinstance(value, (int, float)) else timefmt.parse_local(str(value).split(" (")[0]) if value else None
	return None if stamp is None else timefmt.format_local(stamp)


def _epoch(value):
	"""Epoch seconds of a ledger time, None when it has none."""
	return timefmt.parse_local(value) if value else None


def _owner(value):
	"""Project key of a record."""
	return (value or {}).get("project_id") or "home"


def _group(values):
	"""{(T|Q, number): {sub key: value}} of the values of tasks and questions, "" = the entry itself."""
	out = {}
	for key, value in values.items():
		head, _, sub = key.partition("/")
		if head != "archive" and (match := _ITEM.fullmatch(head)):
			out.setdefault((match[1], int(match[2])), {})[sub] = value
	return out


def _task(number, parts, values, waiting):
	"""(v_tasks row, v_task_links rows as (kind, target)) of one task."""
	task, progress = parts[""], parts.get("progress") or {}
	stage = task.get("stage")
	state = {"closed": "closed", "pause": "paused", "prerelease": "prerelease", "postrelease": "postrelease"}.get(stage)
	if state is None:
		live = progress.get("state")
		state = live if live in ("in_progress", "review", "blocked") else "blocked" if waiting else "open"
	times = [_epoch(v.get("ts")) for k, v in parts.items() if k == "" or k.startswith("stage/")] + [progress.get("updated_at")]
	done = values.get(task.get("completion") or "") or {}
	created = task.get("added") if task.get("imported") and task.get("added") else task.get("ts")
	row = (number, _owner(task), task.get("title"), state, task.get("importance") or "medium", progress.get("updated_by"),
	       task.get("category"), task.get("topic"), _when(created), _when(max((t for t in times if isinstance(t, (int, float))), default=None)),
	       _when(done.get("ts")) if state in ("closed", "prerelease", "postrelease") else None,
	       int("archive/T%d" % number in values))
	links = [("blocked_by", str(key)) for key in waiting]
	for link in [task] + [v for k, v in parts.items() if k.startswith("link/")]:
		asked = link.get("q")
		links += [("question", "Q%s" % str(q).lstrip("Q")) for q in (asked if isinstance(asked, list) else [asked]) if q]
		if link.get("demo"):
			links.append(("demo", str(link["demo"])))
	return row, list(dict.fromkeys(links))


def _question(number, parts, values, now):
	"""(v_questions row, v_question_texts rows as (turn, side, kind, time, text)) of one question."""
	question = parts.get("") or {}
	turns = sorted((int(k), v) for k, v in parts.items() if k.isdigit())
	state = question.get("turn")
	to_whom = state if state in ("author", "master") else None
	asked = answered = since = None
	waited = 0
	for _, turn in turns:
		stamp = _epoch(turn.get("ts"))
		if turn.get("side") == "author":
			if since is not None and stamp is not None:
				waited += max(0, stamp - since)
			since = None
			if turn.get("turn") == "answer":
				answered = stamp
		elif turn.get("turn") in ("add", "reopen") or turn.get("ask"):
			asked = asked if asked is not None else stamp
			since = since if since is not None else stamp
	if since is not None:	# asked and not answered: up to now, or to the close
		closes = [_epoch(v.get("ts")) for k, v in parts.items() if k.startswith("close/")]
		end = now if state == "author" else max((t for t in closes if t is not None), default=None)
		waited += max(0, end - since) if end is not None else 0
	created = _epoch(turns[0][1].get("ts")) if turns else None
	times = [_epoch(v.get("ts")) for k, v in parts.items() if k.isdigit() or k.startswith("close/")]
	row = (number, _owner(question), question.get("topic"), question.get("title"),
	       "open" if to_whom else state, to_whom, _when(created),
	       _when(max((t for t in times if t is not None), default=None)), _when(asked), _when(answered),
	       int(waited) if asked is not None else None, len(turns), int("archive/Q%d" % number in values))
	texts = [(n, t.get("side"), t.get("turn"), _when(t.get("ts")), t.get("text")) for n, t in turns]
	return row, texts


def _spent(values, owner):
	"""{(day, project, task, model, kind): [tokens, seconds]} of the recorded measurements."""
	events = []
	for key, value in values.items():
		head, _, sub = key.partition("/")
		if head.startswith("R:") and sub == "usage" and value.get("charged", True) and head in values:
			events += records.allocations(values[head], value)
		elif sub.startswith("tokens/") and (match := _ITEM.fullmatch(head)):
			events.append(dict(value, id=int(match[2])))
	sums = {}
	for event in events:
		day = str(event.get("date") or _when(event.get("ts")) or "")[:10] or None
		key = (day, owner(event["id"]), int(event["id"]), event.get("model"), event.get("agent_kind"))
		total = sums.setdefault(key, [None, None])
		for i, field in enumerate(("tokens", "seconds")):
			if event.get(field) not in (None, ""):
				total[i] = (total[i] or 0) + int(event[field])
	return sums


def _runs(values, owner):
	"""v_runs rows: one per run and task (the measurements shared as the ledger shares them), one without a task for a run without."""
	for key, run in values.items():
		if not key.startswith("R:") or "/" in key:
			continue
		usage = values.get(key + "/usage") or {}
		shares = list(records.allocations(run, usage)) or [dict(run, **{f: usage.get(f) for f in ("tokens", "seconds")}, id=None)]
		for share in shares:
			task = share["id"]
			yield (run.get("agent"), task, _owner(run) if task is None else owner(task), run.get("model"), run.get("provider"),
			       run.get("agent_kind"), share.get("seconds"), share.get("tokens"), run.get("result"), _when(run.get("time")))


def _findings(values, owner):
	"""v_findings rows: one per finding and task, its state that of the last verdict."""
	verdicts = {}
	for key, value in values.items():
		if key.startswith("V:") and "/" in key:
			number, turn = key[2:].split("/", 1)
			verdicts.setdefault(int(number), []).append((int(turn), value.get("verdict")))
	for key, value in values.items():
		if not key.startswith("V:") or "/" in key:
			continue
		number = int(key[2:])
		state = max(verdicts[number])[1] if number in verdicts else "candidate"
		for task in value.get("tasks") or [None]:
			task = None if task is None else int(task)
			yield (number, _owner(value) if task is None else owner(task), task, value.get("review"), value.get("change"),
			       value.get("place"), value.get("claim"), value.get("kind"), state, _when(value.get("ts")))


def rows(values, revision, project=None, roots=(), now=None, waits=None):
	"""{view: [row]} of the ledger VALUES at REVISION. PROJECT: only the rows of this project are made, and links to the entries of
	others are left out. WAITS: {task: references still unmet}; without it every stored dependency counts as unmet."""
	now = time.time() if now is None else now
	items = _group(values)

	def owner(number, kind="T"):
		"""The project of an entry."""
		return _owner((items.get((kind, int(number))) or {}).get(""))

	def mine(key):
		"""True when rows of the project KEY belong in this database."""
		return project is None or key == project

	out = {name: [] for name in VIEWS}
	out["v_about"] = [(VERSION, _when(now), revision, project)]
	for (kind, number), parts in sorted(items.items()):
		if not parts.get("") or not mine(owner(number, kind)):
			continue
		if kind == "T":
			waiting = parts[""].get("after") or [] if waits is None else waits.get(number) or []
			row, links = _task(number, parts, values, waiting)
			out["v_tasks"].append(row)
			for link, target in links:
				other = re.fullmatch(r"([TQ])(\d+)", target)
				if not other or mine(owner(other[2], other[1])) and (project is None or (other[1], int(other[2])) in items):
					out["v_task_links"].append((number, row[1], link, target))
		else:
			row, texts = _question(number, parts, values, now)
			out["v_questions"].append(row)
			out["v_question_texts"] += [(number, row[1], *text) for text in texts]
	out["v_tokens"] = [(*key, *total) for key, total in _spent(values, owner).items() if mine(key[1])]
	out["v_runs"] = [row for row in _runs(values, owner) if mine(row[2])]
	out["v_findings"] = [row for row in _findings(values, owner) if mine(row[1])]
	scrub = scrubber(roots)
	return {name: [tuple(map(scrub, row)) for row in found] for name, found in out.items()}

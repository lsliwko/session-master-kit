"""Readers of the log search: the lines of one session (claude, codex, antigravity), agent report or ledger file become entries."""
import collections
import functools
import hashlib
import json
import os
import re
import sys
import time

from smk.base import timefmt
from smk.base.choices import labelled_options
from smk.ledger import revisions
from smk.search import log_config
from smk.search.log_config import SPLIT, subjects, workspace

SHOW_CAP = 200000
CAPS = {"author": 4000, "master": 2000, "agent": 3000, "failed": 700}
INTERACTIVE_OFF = {"sdk-cli", "sdk-py", "sdk-ts"}

BRIEF = re.compile(r"You run as (?:an? )?(?:\w+ )?agent job ([\w.\-]+)")
TAGS = re.compile(r"<(ide_opened_file|ide_selection|system-reminder)>.*?</\1>", re.S)
TESTCMD = re.compile(r"unittest|pytest|\bmvn\b|gradle|\btest[-_][\w\-]{0,60}\.(?:py|sh)|[-_]test\.(?:py|sh)")
TESTBAD = re.compile(r"(?m)^(?:FAIL: |ERROR: |FAILED\b)|BUILD FAILURE|Tests run:.*(?:Failures|Errors): [1-9]")
SILENT_NO = re.compile(r"(?:^|[;&|(]\s*)(?:(?:[ef]?grep|rg|diff|cmp|test|which|pgrep)\b|\[ )")  # exit code 1 of these is an answer, no failure
# the forms of what a log gives beside its texts: anything else is not stored
TIME = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])T(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-6][0-9](?:\.[0-9]{1,9})?)?"
                  r"(?:Z|[+-][0-9]{2}:?[0-9]{2})?")
CALL = re.compile(r"[A-Za-z0-9_\-]{1,100}")
JOB = re.compile(r"[\w.\-]{1,100}")
FACT = re.compile(r"[TQ][0-9]{1,9}|J[0-9a-f]{12}")
START = re.compile(r"[0-9a-f]{20}")
TURN = re.compile(r"(Q[0-9]{1,9})/[0-9]{1,9}")
FAILED = 200000  # so much of an output is searched for its error lines
# something said, until the end of the chunk decides about it; HEAD, PROJECT and SUBJECT belong to an answer in the ledger
Said = collections.namedtuple("Said", "who ts text cwd line job whole off src head project subject")
ERRLINE = re.compile(r"(?i)error|fail|exception|traceback|not found|denied|blocked|timed? ?out|assert|refused")


@functools.cache
def text_kinds():
	"""The types of content blocks that hold visible text, of all providers."""
	return frozenset(kind for provider in log_config.registry().providers() for kind in provider.log_text_kinds)


def text_of(content):
	if isinstance(content, str):
		return content
	if isinstance(content, list):
		return "\n".join(b.get("text") or "" for b in content if isinstance(b, dict)
		                 and str(b.get("type", "")).lower() in text_kinds())
	return ""


def author_text(s):
	s = TAGS.sub("", s).strip()
	return "" if s.startswith(("<", "[Request interrupted", "This session is being continued", "Base directory for this skill")) else s


def load(raw):
	return json.loads(raw.decode("utf-8", "replace"))


def source_mark(raw):
	"""What tells later that the place of an entry in its log still holds the bytes RAW."""
	return hashlib.blake2b(raw, digest_size=10).digest()


def strict(form, value):
	"""VALUE when it is a text of this FORM else ""."""
	return value if isinstance(value, str) and form.fullmatch(value) else ""


def moment(ts):
	return ts if isinstance(ts, str) and TIME.fullmatch(ts) else ""


@functools.lru_cache(4096)
def job_name(job):
	"""The name JOB as it is stored: of one in another form only the task in it."""
	task = re.match(r"[tT][0-9]{1,9}", job)
	return strict(JOB, job) or (task[0] if task else "")


def chosen(values, key, answer):
	"""Return the resolved answer and its original prompt for exclusion checks, even after a reopen."""
	text = (answer.get("text") or "").strip()
	ref, number = key.split("/")
	prompt = (answer.get("prompt") or "").partition("@")[0] or f"{ref}/{int(number) - 1}"
	if not TURN.fullmatch(prompt) or not prompt.startswith(ref + "/"):
		return text, {}
	question = values.get(prompt, {})
	# A reopen with no new text repeats the previous question.
	while question.get("turn") == "reopen" and not question.get("text"):
		prompt = f"{ref}/{int(prompt.split('/')[1]) - 2}"
		question = values.get(prompt, {})
	if "proposed_answers" in question:
		return answer.get("text", ""), question
	if answer.get("answer_type") == "default-ok" and question.get("default"):
		text = question["default"]
	letter = re.fullmatch(r"\(?([a-z])\)?[.!]?", text, re.I)
	if letter and question.get("side") == "master":
		label = letter[1].lower()
		option = labelled_options(question.get("text"), original=True).get(label)
		if option:
			text = f"({label}) {option}"
	return text, question


def when(row):
	"""The recorded time of a turn or task, else its date, else ""."""
	day = row.get("date") or row.get("added") or ""
	return moment(row.get("answered_at") or row.get("ts")) or (day if re.fullmatch(r"\d{4}-\d\d-\d\d", day) else "")


# an order of the author; `key` is its place in the ledger, `text` what was said without the title before it
Order = collections.namedtuple("Order", "ref body project ts text key")


def ledger_orders(env, values, originals):
	"""Author turns and user tasks from the current ledger view. Test the whole text before making it searchable."""
	for key in values:
		turn = TURN.fullmatch(key)
		question = {}
		if turn:
			ref, row = turn[1], values[key]
			if row.get("side") != "author" or row.get("turn") not in ("answer", "followup", "ask") or row.get("closure"):
				continue
			item = values.get(ref, {})
			text = row.get("text")
			if row.get("turn") == "answer":
				text, question = chosen(values, key, row)
				if not question and env.excludes():
					continue
		elif key in originals:
			ref, item, row = key, values[key], originals[key]
			if not row or row.get("source") not in ("user", "author", "dashboard") or row.get("text_set"):
				continue
			text = row.get("text")
		else:
			continue
		title = (item if turn else row).get("title") or ""
		project = item.get("project_id") or row.get("project_id") or "home"
		body = f"{title} - {text}" if title and title != text else text
		head = f"{ref} {row['turn']}: " if turn else f"{ref} "
		if not text or not env.decide(env.known, None, "", item.get("title"), item.get("topic"), item.get("text"), row.get("topic"),
		                              question.get("text"), question.get("default"), question.get("title"), question.get("topic"),
		                              row.get("text"), title, text, body, head + (row.get("text") or ""), head + text,
		                              f"{ref} {' '.join(body.split())}",
		                              project=project, subject=ref if turn else ""):
			continue
		yield Order(ref, body, project, when(row), text, key)


def newest_answers(values, orders, hits):
	"""{place: the recorded answer to name with it} for the orders HITS: for a turn the newest later answer of its question, for a task the
	newest answer of the questions it is linked to. By facts of the records alone: the turn is an answer of the author and may be shown (it is
	one of ORDERS), the link is written in the task or the question; a wait for a question is no link. A merged question is one with
	the question it is read in. An answer which recorded the tasks waiting for it is linked to these by itself, so a later answer of that
	question is not."""
	from smk.ledger import merge
	merged = merge.recorded({key: row for key, row in values.items() if "merge/" in key})
	linked = {o.ref: set() for o in hits if o.key == o.ref}

	def question(number):
		return merge.root(merged, int(number))

	def age(order):
		return timefmt.parse_utc(order.ts) or 0, int(order.key.partition("/")[2] or 0)

	for key, row in values.items() if linked else ():
		ref, _, part = key.partition("/")
		if not isinstance(row, dict):
			continue
		if ref in linked and (not part or part.startswith("link/")):
			tasks, asked = [ref], re.findall(r"\d+", str(row.get("q") or ""))
		elif row.get("turn") == "add" and TURN.fullmatch(key):
			tasks, asked = ["T" + n for n in re.findall(r"\d+", f"{row.get('task')} {row.get('blocks')}")], [ref[1:]]
		else:
			continue
		for task in linked.keys() & set(tasks):
			linked[task].update(map(question, asked))
	answers = [(question(o.ref[1:]), {"T%s" % n for n in values[o.key].get("answer_tasks") or ()}, o)
	           for o in orders if o.ts and values[o.key].get("turn") == "answer"]
	out = {}
	for hit in hits:
		if hit.key == hit.ref:
			found = [o for n, tasks, o in answers if n in linked[hit.ref] or hit.ref in tasks]
		else:
			asked, at = question(hit.ref[1:]), age(hit)
			found = [o for n, _, o in answers if n == asked and age(o) > at]
		if found:
			out[hit.key] = max(found, key=age)
	return out


def decision_view(c, env, skip):
	"""(the ledger values, the orders by their row in one transient full-text table for all topics). Never save question titles or option
	texts in the log database. SKIP: the tasks of a brief, which are no earlier orders."""
	# The brief supplies its resolved ledger path. Keep the first task wording alongside the current project and task topics.
	path = os.environ.get("MASTER_LEDGER_FILE") or env.ledger
	state, originals = revisions.State(), {}
	for revision in revisions.history(path):
		state.apply(revision)
		for key, value in revision["put"].items():
			if log_config.TASK.fullmatch(key):
				# Dashboard Edit and a master edit share the master session. Once the wording changes,
				# neither the stale order nor its replacement can be attributed safely, even after a revert.
				value = state.values[key]
				first = originals.setdefault(key, value)
				if first and any(first.get(field) != value.get(field) for field in ("title", "text")):
					originals[key] = None
	values = state.values
	env.learn_records((k, values[k]) for k in values if "/" not in k and isinstance(values[k], dict))
	c.execute("create virtual table temp.orders using fts5(ref, text, project unindexed, ts unindexed, tokenize='porter unicode61')")
	orders = list(ledger_orders(env, values, originals))
	c.executemany("insert into orders(rowid, ref, text, project, ts) values(?,?,?,?,?)",
	              ((n, *o[:4]) for n, o in enumerate(orders) if not skip or o.ts and o.key not in skip))
	return values, orders


def new_state(env, path, kind):
	"""What a reader must know before the first line of a file; None: not known yet. `start` tells whether it changed since."""
	if kind != "antigravity":
		return {}
	info = env.session_info(path)
	if not info.get("known") and (env.excludes() or not env.all_folders):
		return None  # neither its folders nor its title are known yet
	cwd = workspace(info.get("folders", ()))
	state = {"skip": True, "excluded": True}
	if env.decide(env.known, cwd, "", info.get("title") or ""):
		state = {"cwd": cwd, "agent": bool(info.get("scripted") or info.get("sub"))}  # their prompts are not the author's words
	return dict(state, start=source_mark(json.dumps(state).encode()).hex())


def failure(cmd, output, code=None):
	lines = [l.strip()[:200] for l in output.split("\n") if l.strip()]
	first = [lines.pop(0)] if lines and lines[0].startswith("Exit code") else ([f"Exit code {code}"] if code is not None else [])
	if "user doesn't want to proceed" in output[:200]:
		return ""
	if not lines:  # a command which failed without a word
		answer = first == ["Exit code 1"] and SILENT_NO.search(cmd)
		return "" if not cmd.strip() or not first or answer else "$ " + " ".join(cmd.split())[:200] + "\n" + first[0]
	hits = [l for l in lines if ERRLINE.search(l)]
	return "\n".join(["$ " + " ".join(cmd.split())[:200]] + first + (hits[:6] if hits else lines[-3:]))


class File:
	"""One source file during a run: collects what is said in new lines; settle() decides about it when a chunk is read. The lines of a
	session are read by the `log_line` of its provider, which uses `helpers` (this module)."""

	def __init__(self, env, path, kind, state, full=False):
		self.env, self.path, self.kind, self.state, self.full = env, path, kind, state, full
		self.said, self.rows, self.final, self.off, self.raw = [], [], None, 0, b""
		self.void = False  # what is stored of this file must go
		self.helpers = sys.modules[__name__]

	def judge(self, cwd, *texts, job=None):
		"""(job, the decision) about something said in the folder CWD, by the JOB of the session as far as it is read when none is given.
		The state keeps what the ledger may tell later about its jobs: when it does, the file is read again."""
		st, env = self.state, self.env
		job = st.get("job") or env.job_of(cwd) if job is None else job
		place = env.look(cwd)
		self.asks(*(x for name in ((job, *dict(place.jobs)) if place else ()) for x in subjects(name)))
		kept = None if st.get("barred") or st.get("skip") else env.decide(env.known, cwd, job, *texts)
		if kept is None:
			st["excluded"] = True
		return job, kept

	def asks(self, *names):
		"""The decisions about this file go by what the ledger says about NAMES."""
		if names:
			self.state["tasks"] = sorted({*names, *self.state.get("tasks", ())})

	def take_job(self, name, cwd):
		"""Keep the job of this session. The name of an excluded one is not kept: then nothing of the session is stored."""
		if self.judge(cwd, job=name)[1]:
			self.state["job"] = job_name(name)
		else:
			self.leave(barred=True, tasks=self.state.get("tasks", []), start=self.state.get("start"))

	def leave(self, **state):
		"""Nothing of this file may be stored, also not what is stored already. STATE is all that is kept about it."""
		self.said, self.rows, self.final, self.void = [], [], None, True
		self.state.clear()
		self.state.update(state, excluded=True)

	def enter(self, folders):
		"""The conversation works in FOLDERS too. One excluded folder leaves out the whole conversation, also what is stored of it."""
		st = self.state
		cwd = workspace([*(st["cwd"].split(SPLIT) if "cwd" in st else ()), *folders])
		if self.env.allowed(cwd):
			st["cwd"] = cwd
		else:
			self.leave(cwd="", skip=True)

	def command(self, text, cwd, ident=None):
		"""The command line TEXT as it may be kept until its result (IDENT) comes, None for one which must stay out."""
		if ident is not None and (not strict(CALL, ident) or ident == "None"):
			return None
		return text.strip()[:300] if self.judge(cwd, text, ident or "")[1] else None

	def failed(self, ts, cmd, output, cwd, line, code=None):
		"""Add the failure of the command CMD (as command() gave it) with its OUTPUT. While something is excluded, one whose command had
		to stay out or is not known stays out too."""
		if cmd is None or not cmd and self.env.excludes():
			self.state["excluded"] = True
			return
		text = failure(cmd, output.strip()[:FAILED], code if type(code) is int else None)
		if text:
			self.add("failed", ts, text, cwd, line, whole=cmd + "\n" + output)

	def add(self, who, ts, text, cwd, line, job="", whole=""):
		"""Something said: TEXT, or the WHOLE of which TEXT is a part."""
		st = self.state
		if st.get("barred") or st.get("skip"):
			st["excluded"] = True
		elif text.strip():
			self.said.append(Said(who, ts, text, cwd, line, job or st.get("job") or self.env.job_of(cwd), whole, self.off, source_mark(self.raw), "", "", ""))

	def settle(self):
		"""Decide about everything said since the last time, by what is known now. The decision goes by the whole of what was said, of
		which the text or its beginning is stored."""
		said, self.said = self.said, []
		for one in said:
			try:
				row = self.row(one)
			except Exception:  # one broken record never stops the index, and nothing of it is stored
				continue
			if row and one.who == "agent":
				self.final = row
			elif row:
				self.rows.append(row)

	def row(self, one):
		"""One entry for the index, None for what must stay out or is empty. Its marks: the rules which the whole passed, when only a part
		is stored."""
		job, whole = one.job, one.head + one.text
		if one.subject:
			kept = self.env.decide(self.env.known, None, "", whole, project=one.project, subject=one.subject)
			if kept is None:
				self.state["excluded"] = True
				self.asks(one.subject)
		else:
			job, kept = self.judge(one.cwd, one.whole, one.text, job=job)
		short = whole.strip()[:SHOW_CAP if self.full else CAPS[one.who]] if kept else ""
		if not short:
			return None
		m = None if one.subject else re.match(r"[tT]([0-9]{1,9})", job) or re.search(r"\bT([0-9]{1,5})\b", short)
		return [one.who, moment(one.ts), kept.project, "T" + m[1] if m else "", job_name(job), one.line, one.off, short, self.place(one.cwd or ""), one.src,
		        kept.marks if one.whole or short != whole.strip() else None]

	def saved(self):
		"""The state as it is stored: known fields in their strict form only."""
		st = self.state
		out = {name: True for name in ("skip", "excluded", "barred", "agent") if st.get(name)}
		if self.place(st.get("cwd")) is not None:
			out["cwd"] = st["cwd"]
		for name, value in (("job", job_name(str(st.get("job") or ""))), ("start", strict(START, st.get("start"))),
		                    ("tasks", [x for x in st.get("tasks") or () if strict(FACT, x)]),
		                    ("calls", [x if isinstance(x, str) else None for x in st.get("calls") or ()]),
		                    ("pending", {i: [x[0], bool(x[1])] for i, x in (st.get("pending") or {}).items()
		                                 if strict(CALL, i) and isinstance(x, list) and len(x) == 2 and isinstance(x[0], str)})):
			if value:
				out[name] = value
		return out

	@staticmethod
	def place(cwd):
		"""The folder CWD as it is stored; None when it is no text."""
		return cwd if isinstance(cwd, str) else None

	def ledger(self, raw, line):
		if b'"answer"' not in raw and b'"followup"' not in raw:  # the two the author writes in the question panel
			return
		o = load(raw)
		if o.get("op") not in ("answer", "followup"):
			return
		for k, v in (o.get("put") or {}).items():
			turn, text = TURN.fullmatch(k), v.get("text") if isinstance(v, dict) else None
			if turn and isinstance(text, str) and text:
				self.said.append(Said("author", v.get("answered_at") or o.get("ts"), text, None, line, "", "", self.off, source_mark(self.raw),
				                      f"{turn[1]} {o['op']}: ", v.get("project_id") or o.get("project") or "home", turn[1]))

	def report(self, data):
		job = os.path.basename(os.path.dirname(self.path))
		ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.path.getmtime(self.path)))
		self.raw = data
		self.add("agent", ts, data.decode("utf-8", "replace"), os.path.dirname(self.path), 1, job)


class Glance(File):
	"""Reads only whether new lines leave out the whole file."""

	def command(self, *_):
		return None

	def failed(self, *_, **_more):
		return None

	def add(self, *_, **_more):
		return None

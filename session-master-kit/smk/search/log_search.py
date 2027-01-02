"""Search the conversations, agent reports and failed commands of the coding sessions on this machine (SQLite FTS5, local only).

  log-search.py said "TEXT" [--all-who]   the author's messages, oldest first, with the reply before and after
  log-search.py said "A" "B" ...         several searches in one call (also failed): each message once, marked with the
										  searches which found it, those found most often first, one --limit (10) for all
  log-search.py decided TOPIC [TOPIC ...] author orders and answers with the chosen option, newest first, with a later answer of the
										  question, for a task the newest answer of the questions it is linked to (times in UTC)
  log-search.py failed NAME               failed commands and tests with their error lines, newest first
  log-search.py job NAME                  one agent job: status, final report, last failures
  log-search.py show ID | FILE:LINE       one hit whole, read from its log
  log-search.py index [--background] [--max-seconds N] [--days N]   incremental index (--background: waits while the load is high)
  log-search.py words TEXT               per word: messages with it, similar spellings, related words and their source
  log-search.py words --add "WORD = other, other" [--project KEY] | --remove "WORD [= other]"   change the word groups
  log-search.py lists [--max-seconds N] [--no-embed]  build the word lists now
  log-search.py stats
  options of the queries: --project KEY  --since YYYY-MM-DD  --limit N (5)  --no-index  --exact (no other words)

The queries said, failed, job and decided try related words only if the entire batch has no exact hit (the phrase, else all
significant words). The first line lists the words added. Each extra hit names the word that found it. Names of files, T123, Q123,
numbers and quoted text are never expanded. Sources: word groups (one JSON line each, setting log_search.groups_file; with
--project those of this project and those for all, else every group), the saved embedding list (only with log_search.embedding.enabled; a model on this machine,
run by `lists` and at most daily by the background step, never by a query), words which stand together far more often than by
chance. Every query's time goes to sqlite-metrics.jsonl of the state folder (operation and count only, no text).

Database: logs.sqlite beside the other indexes, readable by the user only. Excluded projects and topics (settings
log_search.exclude_projects and exclude_topics) are left out when a log is read. After a change of the setting, or when a
task moves to another project later, a rebuild of the index removes what was stored before: delete logs.sqlite and run
`index`. Queries never index and never wait: when the last background start is older than 5 minutes
they start `index --step`, and every query says how old the index is.
Not stored: tool output, pictures, compaction summaries, briefs, notifications. For one known file or a short list of logs,
grep is faster and needs no index.
"""
import argparse
import collections
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time

from smk.base import platform_compat as PC, suspension, timefmt
from smk.base.errors import KitError
from smk.search import log_config, paths
from smk.search.log_config import OUT
from smk.search.log_index import SCHEMA, Env, apply_exclusions, behind, catch_up, complete, connect, hidden_name, run_index, schema
from smk.search.log_readers import SHOW_CAP, File, decision_view, newest_answers, source_mark
from smk.search.log_words import (STOP, build_counted, build_embedded, change_groups, count_words, expansions, free_memory, meta, open_words,
								  paused, related_words, same, sync_keywords, tables, task_topics)

_VIEWS = []  # the read-only connections of this call: main() closes them, an open one keeps removed text in the file
FRESH = 300  # a background step is started when the last one is older (seconds)
STEP_BUDGET = 60


def database():
	return log_config.current().db


# ---------------------------------------------------------------------------------------------- queries
def kick():
	"""Start `index --step` detached when the last start is older than FRESH. Never waits."""
	if suspension.active():
		return None
	if os.environ.get("LOG_SEARCH_NO_KICK"):
		return False
	stamp = database() + ".step"

	def fresh():
		try:
			return time.time() - os.path.getmtime(stamp) < FRESH
		except OSError:
			return False
	if fresh():
		return False
	try:
		os.umask(0o077)
		os.makedirs(os.path.dirname(database()), mode=0o700, exist_ok=True)
		with PC.state_files().locked(stamp, 0, ".lock", record=False):  # of several queries at once one starts it
			if fresh() or suspension.active():
				return False
			os.close(os.open(stamp, os.O_WRONLY | os.O_CREAT, 0o600))
			os.utime(stamp)
		if suspension.active():
			return False
		subprocess.Popen([sys.executable, "-I", log_config.current().front, "index", "--step"], stdin=subprocess.DEVNULL,
						 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **PC.detach_kwargs())
	except OSError:
		return False
	return True


def reader(look=True, *, readonly=False):
	"""Read only, one view of the database for the whole answer: everything in it was tested under the exclusions of today. When there is
	none, it has an older layout, the exclusions changed, the ledger, a list of conversations or a log says now that something stored must
	stay out (LOOK), or removed text is still in the file, that is done first."""
	swept = False
	for _ in range(5):
		c = None
		settings = log_config.current()
		try:
			c = sqlite3.connect(settings.uri(), uri=True, timeout=0 if readonly else 30, isolation_level=None)
			c.execute("pragma temp_store=memory")
			c.execute("begin")
			if (schema(c) == SCHEMA and complete(c) and meta(c, "excluded") == settings.stamp and (swept or not meta(c, "sweep"))
					and not (look and behind(c))):
				_VIEWS.append(c)
				return c
		except sqlite3.Error:
			pass
		if c is not None:
			c.close()
		if readonly:
			raise KitError("log index unavailable or out of date")
		c = connect()
		apply_exclusions(c)
		catch_up(c)
		c.close()
		swept, look = True, False
	raise KitError("the exclusions of the log search keep changing: try again")


def ready(a):
	reader().close()
	open_words()
	c = reader(look=False)
	if not a.no_index:
		kick()
	last = c.execute("select v from meta where k='last_index'").fetchone()
	age = int((time.time() - float(last[0])) / 60) if last else None
	print("(index never completed: `index --background` builds it)" if age is None else f"(index {age} min old)", file=sys.stderr)
	return c


def filters(a):
	sql, args = "", []
	if a.project:
		sql, args = sql + " and e.project=?", args + [a.project]
	if a.since:
		sql, args = sql + " and e.ts>=?", args + [a.since]
	return sql, args


COLS = "e.id,e.ts,e.project,e.task,e.job,e.who,f.path,e.line,e.text,e.file,e.off,e.cwd,f.kind,e.src,e.part"


def phrase(w):
	return '"%s"' % w.replace('"', '""')


def widen(c, a, filtered, whos, keys, more):
	"""The best rows by how many query words they match, also through another word; (rows, {id: words})."""
	total = c.execute("select max(id) from entry").fetchone()[0] or 1
	score, found = collections.defaultdict(float), {}
	wanted = {k: [k] for k in keys}
	for k, alts in more.items():
		for part in k.split():
			wanted.pop(part, None)
		wanted[k] = [k] + [w for w, _ in alts]
	extra, args = filtered
	sql = f"select e.id from fts join entry e on e.id=fts.rowid where fts match ? and e.who in ({','.join('?' * len(whos))}){extra}"
	for words in wanted.values():
		base, best, via = 0, {}, {}
		for i, w in enumerate(words):
			ids = [r[0] for r in c.execute(sql, [phrase(w), *whos, *args])]
			if not ids:
				continue
			idf = math.log(1 + total / len(ids))
			if i == 0:
				base = idf
			else:  # another word counts less, and never more than the word asked for
				idf = 0.6 * min(idf, base or idf)
			for n in ids:
				if idf > best.get(n, 0):
					best[n], via[n] = idf, w if i else None
		for n, v in best.items():
			score[n] += v
			if via[n]:
				found.setdefault(n, []).append(via[n])
	top = sorted(score, key=lambda n: (-score[n], -n))[:200]
	rows = c.execute(f"select {COLS} from entry e join files f on f.id=e.file where e.id in ({','.join('?' * len(top))})", top).fetchall()
	rows.sort(key=lambda r: (-score[r[0]] / (1 + len(r[8]) / 4000) ** 0.5, -r[0]))
	rows = rows[:a.limit]
	return rows, {r[0]: found[r[0]] for r in rows if r[0] in found}


def terms(query):
	"""Phrase and all significant words, in that order. Neither uses related words."""
	words = re.findall(r"\w+", query)
	keys = [w for w in words if w.lower() not in STOP] or words
	exact = [phrase(" ".join(words))] if words else []
	if len(words) > 1:
		exact.append(" AND ".join(map(phrase, keys)))
	return keys, exact


def find(c, a, query, whos, newest=False, marks=None):
	"""Look for exact hits first. Only a second pass (marks supplied) tries related words and partial matches."""
	keys, exact = terms(query)
	if not keys:
		return []
	extra, args = filters(a)
	sql = (f"select {COLS} from fts join entry e on e.id=fts.rowid join files f on f.id=e.file "
		   f"where fts match ? and e.who in ({','.join('?' * len(whos))}){extra} order by ")
	if marks is not None:
		more = {} if a.exact else expansions(c, query, a.project)
		if more:
			rows, found = widen(c, a, (extra, args), whos, [w.lower() for w in keys], more)
			if found:
				marks.update(found)
				return sorted(rows, key=lambda r: r[1], reverse=newest)
		exact = [" OR ".join(map(phrase, keys))] if len(keys) > 1 else []
	for i, expr in enumerate(exact):
		order = "bm25(fts)" if i or marks is not None else ("e.ts desc" if newest else "e.ts")
		got = c.execute(sql + order + " limit ?", [expr, *whos, *args, a.limit]).fetchall()
		if got:
			return sorted(got, key=lambda r: r[1], reverse=newest)
	return []


def short(text, n, query=""):
	s = " ".join(text.split())
	if len(s) <= n:
		return s
	low, at = s.lower(), -1
	for w in [query.lower()] + [w for w in re.findall(r"\w+", query.lower()) if w not in STOP]:
		at = low.find(w) if w else -1
		if at >= 0:
			break
	start = max(0, at - n // 3)
	return ("..." if start else "") + s[start:start + n] + ("..." if start + n < len(s) else "")


def stamp(ts):
	"""A recorded time to the second, in UTC. A date alone stays a date."""
	at = timefmt.parse_utc(ts) if len(ts) > 10 else None
	return ts if at is None else timefmt.format_utc(at, "%Y-%m-%d %H:%M:%S")


def head_of(r):
	ident, ts, project, task, job, who, path, line = r[:8]
	tags = " ".join(x for x in (project, task, job) if x)
	return f"#{ident}  {ts[:16].replace('T', ' ')}  {tags}  [{who}]  {log_config.current().short(path)}:{line}"


def added(c, a, marks):
	"""The one line on top which names the words added."""
	if not marks:
		return
	used = {w for ws in marks.values() for w in ws}
	parts = []
	for key, alts in expansions(c, a.text, a.project).items():
		got = [w for w, _ in alts if w in used]
		if got:
			parts.append(f"{', '.join(got)} (for {key})")
	print("added words: " + "; ".join(parts) + "   (--exact: without)")


def mark(r, marks):
	return f"  [found by: {', '.join(marks[r[0]])}]" if r[0] in marks else ""


def search(c, a, whos, newest=False):
	"""[(row, tail of its head line)] for all searches of the call; prints the lines above the hits."""
	found = [[(r, []) for r in find(c, a, text, whos, newest)] for text in a.texts]
	if not any(found):
		for i, text in enumerate(a.texts):
			marks = {}
			got = find(c, a, text, whos, newest, marks)
			added(c, argparse.Namespace(**dict(vars(a), text=text)), marks)
			found[i] = [(r, marks.get(r[0], [])) for r in got]
	if len(a.texts) == 1:
		return [(r, mark(r, {r[0]: words} if words else {})) for r, words in found[0]]
	hits = {}
	for number, got in enumerate(found, 1):
		for place, (r, words) in enumerate(got):
			h = hits.setdefault(r[0], {"row": r, "by": [], "words": [], "best": (True, len(got), number)})
			h["by"].append(number)
			h["words"] += [w for w in words if w not in h["words"]]
			h["best"] = min(h["best"], (bool(words), place, number))  # exact hits before added ones, then each search's first
	order = sorted(hits.values(), key=lambda h: (-len(h["by"]), h["best"]))
	print("searches: " + "  ".join(f'{n}="{t}"' for n, t in enumerate(a.texts, 1)))
	if len(order) > a.limit:
		print(f"{len(order) - a.limit} more not shown (--limit)")
	empty = [str(n) for n, got in enumerate(found, 1) if not got]
	if empty:
		print("no match: search " + ", ".join(empty))
	return [(h["row"], f"  [search {','.join(map(str, h['by']))}]" + mark(h["row"], {h["row"][0]: h["words"]} if h["words"] else {}))
			for h in order[:a.limit]]


# ---- the second look: every hit is tested again when it is printed
def again(env, r):
	"""The whole text of the hit R, read from its log and tested under the settings of this process; "" when the log does not hold what
	was indexed any more, or gives no more; None when the hit must not be shown."""
	_, _, project, _, job, who, path, _, stored, _, off, cwd, kind, src, _ = r
	if env.again(env.known, kind, project, job, cwd, stored) is None:
		return None
	try:
		if path.startswith("#"):
			path = next(p for p, _ in env.sources() if hidden_name(p) == path)
		with open(path, "rb") as h:
			h.seek(off)
			raw = h.read() if kind == "report" else h.readline()
		if not src or source_mark(raw) != src:
			return ""
		state = {"cwd": cwd or "", "job": job, "agent": who == "agent"}
		if who == "failed":  # its command stands on an earlier line and in the first line of the stored text
			command = stored.split("\n", 1)[0][2:]
			state["calls"] = [command]
			state["pending"] = {i.decode(): [command, True] for i in re.findall(rb'"tool_use_id": ?"([^"]+)"', raw)}
		f = File(env, path, kind, state, full=True)
		f.off, f.raw = off, raw
		if kind == "report":
			f.report(raw)
		else:
			env.reader(f)(raw, 1)
		f.settle()
	except Exception:  # a log which cannot be read (again) gives no more than what is stored
		return ""
	start = " ".join(stored.split())
	for row in f.rows + ([f.final] if f.final else []):
		if row[0] == who and " ".join(row[7].split()).startswith(start):
			return row[7]
	return None if f.state.get("excluded") else ""


def visible(env, r):
	"""The hit R may be shown: what is stored of it passes, and of a longer text also the whole one in its log."""
	if r[14] is not None:
		return again(env, r) is not None
	return env.again(env.known, r[12], r[2], r[4], r[11], r[8]) is not None


def shown(env, got):
	return [(r, tail) for r, tail in got if visible(env, r)]


def sayable(env, job):
	"""The name of the job JOB may be shown."""
	return not (env.refuses(job) or OUT in env.owners(env.known, job))


def cmd_decided(a):
	"""One batch, two sources. Only author turns from sessions, never the raw option letters of the log index."""
	if a.brief and not log_config.current().in_briefs:
		return 0
	c = reader(look=False, readonly=True) if a.brief else ready(a)
	env = Env(c)
	skip = a.texts if a.brief else ()
	values, made = decision_view(c, env, skip)
	topics = task_topics(values, skip) if a.brief else a.texts
	hidden = set(env.left_out(c, tails=True)) if a.brief else set()
	extra, args = filters(a)
	logs = (f"select {COLS} from fts join entry e on e.id=fts.rowid join files f on f.id=e.file "
	        f"where fts match ? and e.who='author' and f.kind<>'ledger'{extra} order by julianday(e.ts) desc, e.id desc")
	orders = (f"select rowid,ts,ref,text from orders e where orders match ?{extra} "
	          "order by julianday(ts) desc, rowid desc limit ?")
	hits, matches = {}, collections.defaultdict(set)
	# A brief ranks the whole batch. A per-word limit could discard the only order matching several words.
	limit = -1 if a.brief else a.limit

	def collect(topic, expr, via=""):
		"""Keep each hit once across topics. Apply visibility before counting towards the limit."""
		count = 0
		for r in c.execute(logs, [expr, *args]):
			number = re.search(r"\b[QT][0-9]+\b", r[8])
			ref = r[3] or (number[0] if number else "")
			if a.brief and not (ref and r[1]):
				continue
			if r[9] in hidden or not visible(env, r):
				continue
			hits.setdefault(r[0], (r[1], ref or f"#{r[0]}", r[8], via, None))
			matches[r[0]].add(topic)
			count += 1
			if count >= limit >= 0:
				break
		for ident, ts, ref, body in c.execute(orders, [expr, *args, limit]):
			hits.setdefault(~ident, (ts, ref, body, via, made[ident]))
			matches[~ident].add(topic)
			count += 1
		return count

	def ranked():
		"""Count each topic once, including its alternatives. Break brief ties by rarity, then date."""
		frequency = collections.Counter(word for words in matches.values() for word in words)

		def rank(i):
			date = timefmt.parse_utc(hits[i][0]) or 0
			if not a.brief:
				return date
			return len(matches[i]), math.fsum(1 / frequency[w] for w in matches[i]), date

		return [hits[i] for i in sorted(hits, key=rank, reverse=True)[:a.limit]]

	for topic in topics:
		for expr in terms(topic)[1]:
			if collect(topic, expr):
				break
	rows = ranked()
	if not rows and not a.exact:
		for topic in topics:
			for key, alts in expansions(c, topic, a.project).items():
				for word, _ in alts:
					collect(topic, phrase(word), f"{word} (for {key})")
		rows = ranked()
	used = list(dict.fromkeys(row[3] for row in rows if row[3]))
	if used and not a.brief:
		print("added words: " + ", ".join(used) + "   (--exact: without)")

	def line(ts, ref, text):
		return f"{stamp(ts)} {ref} " + (short(text, 160) if a.brief else " ".join(text.split()))

	newest = newest_answers(values, made, [row[4] for row in rows if row[4]])
	for ts, ref, text, via, order in rows:
		tail = f"  [found by: {via}]" if via and not a.brief else ""
		answer = newest.get(order.key) if order else None
		if answer:
			tail += (" | " if a.brief else "\n   ") + ("newest linked answer: " if order.key == ref else "later answer: ")
			tail += line(answer.ts, answer.ref, answer.text)
		print(line(ts, ref, text) + tail)
	return len(rows)


def cmd_said(a):
	c = ready(a)
	env = Env(c)
	got = shown(env, search(c, a, ("author", "master") if a.all_who else ("author",)))
	same_project = " and e.project=?" if a.project else ""
	near = f"select {COLS} from entry e join files f on f.id=e.file where e.file=? and e.who='master' and e.line{{}} ?{same_project} order by e.line {{}} limit 1"

	def beside(*order):
		"""The reply of the master beside the hit, when it may be shown."""
		r = c.execute(near.format(*order), at).fetchone()
		return r if r and visible(env, r) else None
	for r, tail in got:
		print(head_of(r) + tail)
		at = (r[9], r[7]) + ((a.project,) if a.project else ())
		before, after = (None, None) if r[12] == "ledger" else (beside("<", "desc"), beside(">", "asc"))
		if before:
			print("   before: " + short(before[8][-400:], 130))
		print(f'   {r[5]}: "{short(r[8], 320, a.texts[0] if len(a.texts) == 1 else " ".join(a.texts))}"')
		if after:
			print("   after: " + short(after[8], 130))
	return len(got)


def cmd_failed(a):
	c = ready(a)
	got = shown(Env(c), search(c, a, ("failed",), newest=True))
	for r, tail in got:
		print(head_of(r) + tail)
		for l in r[8].split("\n")[:8]:
			print("   " + l[:160])
	return len(got)


def cmd_job(a):
	c = ready(a)
	env = Env(c)
	extra, args = filters(a)
	part = a.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
	names = [r[0] for r in c.execute(f"select job from entry e where job like ? escape '\\'{extra} group by job "
									 "order by (job=?) desc, max(ts) desc", ["%" + part + "%", *args, a.text]) if sayable(env, r[0])]
	if not names and not a.exact:
		names = other_jobs(c, a, env, extra, args)
	if not names:
		return 0
	job = names[0]
	print(f"== {job}" + (f"   (also: {', '.join(names[1:6])})" if len(names) > 1 else ""))
	m = re.match(r"[tT](\d+)", job)
	status = os.path.join("docs", "agent-status", job + ".md")
	for folder, key in log_config.current().folders():
		if a.project and key != a.project:
			continue
		p = os.path.join(folder, status)
		if os.path.isfile(p):
			with open(p, encoding="utf-8", errors="replace") as f:
				text = f.read()
			if env.decide(env.known, folder, job, text) is None:
				continue
			last = [l.strip() for l in text.split("\n") if l.startswith("STATUS:")]
			print(f"status file: {p}  {last[-1][:100] if last else '(no STATUS line)'}")
	if m:
		print(f"task: T{m.group(1)}  (master.py t-show {m.group(1)})")
	for who, n, size in (("agent", 2, 900), ("failed", min(a.limit, 3), 0)):
		for r in c.execute(f"select {COLS} from entry e join files f on f.id=e.file where job=? and who=?{extra} order by ts desc limit ?",
						   [job, who, *args, n]):
			if not visible(env, r):
				continue
			print(head_of(r))
			print("   " + (short(r[8], size) if size else "\n   ".join(l[:160] for l in r[8].split("\n")[:5])))
	return 1


def other_jobs(c, a, env, extra, args):
	"""Jobs whose names hold a related word of the words typed, the most matching first."""
	text = a.text.replace("-", " ") if re.fullmatch(r"[A-Za-z\- ]+", a.text) else a.text
	score, used = collections.Counter(), set()
	jobs = [r[0] for r in c.execute(f"select job from entry e where job<>''{extra} group by job order by max(ts) desc", args) if sayable(env, r[0])]
	for key, alts in expansions(c, text, a.project).items():
		words = [key] + [w for w, _ in alts]
		for job in jobs:
			parts = re.split(r"[^a-z]+", job.lower())
			hit = next((w for w in words if any(same(p, w) for p in parts)), None)
			if hit:
				score[job] += 1
				if hit != key:
					used.add(f"{hit} (for {key})")
	if used:
		print("added words: " + ", ".join(sorted(used)) + "   (--exact: without)")
	return [j for j, _ in score.most_common()]


def near_spellings(vocabulary, w):
	"""Words which begin with `w`, and words one or two letters away (one for short words)."""
	limit = 1 if len(w) <= 4 else 2
	prefix = [v for v in vocabulary if v != w and v.startswith(w)][:6]
	close = []
	for v in vocabulary:
		if v == w or v in prefix or abs(len(v) - len(w)) > limit:
			continue
		row = list(range(len(v) + 1))
		for i, x in enumerate(w, 1):
			prev, row[0] = row[0], i
			for j, y in enumerate(v, 1):
				prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
			if min(row) > limit:
				break
		else:
			if row[-1] <= limit:
				close.append((row[-1], v))
	close.sort(key=lambda x: x[0])
	return prefix, [v for _, v in close[:8]]


def cmd_words(a):
	if a.add or a.remove:
		error = change_groups(bool(a.add), a.add or a.remove, a.project or "all")
		if error:
			raise KitError(error)
		reader().close()
		open_words()
		print("saved")
		return 1
	if not a.text:
		raise KitError("words TEXT")
	c = ready(a)
	try:
		vocabulary = dict(c.execute("select w, n from word order by n desc"))
	except sqlite3.Error:
		vocabulary = {}
	for w in re.findall(r"\w+", a.text.lower()):
		if a.project:
			n = c.execute("select count(*) from fts join entry e on e.id=fts.rowid where fts match ? and e.project=?",
						  (phrase(w), a.project)).fetchone()[0]
		else:
			n = c.execute("select count(*) from fts where fts match ?", (phrase(w),)).fetchone()[0]
		print(f"{w}: {n} messages")
		prefix, close = near_spellings(vocabulary, w)
		for label, got in (("begins so", prefix), ("similar", close)):
			if got:
				print(f"  {label}: " + ", ".join(f"{v} {vocabulary[v]}" for v in got))
		rel = related_words(c, w, a.project)
		for src, label in (("syn", "groups"), ("emb", "embedding"), ("co", "together")):
			got = [r for r, s in rel if s == src]
			if got:
				print(f"  {label}: " + ", ".join(got))
	return 1


def cmd_lists(a):
	c = connect()
	tables(c)
	apply_exclusions(c)
	with PC.state_files().locked(database(), 3600, ".lock", record=False):
		sync_keywords(c)
		t = time.time()
		count_words(c)
		t1 = time.time()
		n = build_counted(c)
		t2 = time.time()
		print(f"words counted {t1 - t:.1f}s; counted lists for {n} words {t2 - t1:.1f}s")
		settings = log_config.current()
		if a.no_embed or not settings.embed:
			return 1
		if paused():
			print("embedding skipped: a program of log_search.embedding.pause_while is running")
		elif (free_memory() or 100) < 25:
			print("embedding skipped: less than 25 % memory free")
		else:
			try:
				done, seconds = build_embedded(c, deadline=time.time() + a.max_seconds if a.max_seconds else 0)
				print(f"embedded {done} words with {settings.model} {time.time() - t2 - seconds:.1f}s; nearest words {seconds:.1f}s")
			except Exception as e:
				print(f"embedding failed: {type(e).__name__}: {str(e)[:120]}")
	return 1


def cmd_show(a):
	c = ready(a)
	ident = a.text.lstrip("#")
	path, _, line = a.text.rpartition(":")
	if ident.isdigit():
		where, args = "e.id=?", [int(ident)]
	elif path and line.isdigit():
		path = os.path.abspath(os.path.expanduser(path))
		where, args = "f.path in (?,?) and e.line=?", [path, hidden_name(path), int(line)]
	else:
		return 0
	extra, more = filters(a)
	got = c.execute(f"select {COLS} from entry e join files f on f.id=e.file where {where}{extra} order by e.id limit 20", args + more).fetchall()
	env, hits = Env(c), 0
	for r in got:
		text = again(env, r)
		if text is None:
			continue
		hits += 1
		print(head_of(r))
		print(text or r[8] + "\n(the stored text; the log no longer gives more)")
	return hits


def cmd_index(a):
	if a.step:
		if suspension.active():
			return 1
		try:
			with PC.state_files().locked(database() + ".step", 0, record=False):
				if suspension.active():
					return 1
				c = connect()
				try:
					with suspension.watch(c.interrupt):
						if not suspension.active():
							apply_exclusions(c)
						if not suspension.active():
							run_index(c, STEP_BUDGET, wait=False)
				except sqlite3.OperationalError:
					if not suspension.active():
						raise
				finally:
					c.close()
		except PC.state_files().LockTimeout:
			pass
		return 1
	c = connect()
	apply_exclusions(c)
	t0 = time.time()
	changed, why = run_index(c, a.max_seconds, days=a.days, wait_load=a.background)
	if a.background and not why:  # after the large build: one compact full-text index and a compact file
		c.execute("insert into fts(fts) values('optimize')")
		c.execute("analyze")
		c.execute("vacuum")
		c.execute("pragma wal_checkpoint(truncate)")
	print(f"indexed {changed} changed files, {c.execute('select count(*) from entry').fetchone()[0]} entries, {time.time() - t0:.1f}s, "
		  f"db {os.path.getsize(database()) // 1048576} MB" + (f"; stopped: {why}" if why else ""))
	return 1


def cmd_stats(a):
	c = reader()
	print(database(), os.path.getsize(database()) // 1048576, "MB,", c.execute("select count(*) from files").fetchone()[0], "files")
	for r in c.execute("select who, count(*), min(ts), max(ts) from entry group by who"):
		print(f"  {r[0]}: {r[1]}  {r[2][:10]} .. {r[3][:10]}")
	s = log_config.current()
	if s.embed:
		have = c.execute("select 1 from sqlite_master where name='vec'").fetchone()
		n = c.execute("select count(*) from vec where model=?", (s.model,)).fetchone()[0] if have else 0
		print(f"  words with a vector: {n}")
	return 1


def record(op, ms, ok, count):
	"""Time and count only, as the other search tools write them (never the query)."""
	if os.environ.get("SMK_SEARCH_NO_METRICS"):
		return
	try:
		s = log_config.current()
		os.makedirs(s.state, exist_ok=True)
		path = os.path.join(s.state, "sqlite-metrics.jsonl")
		rec = {"ts": round(time.time(), 3), "db": paths.metric_name(s.db, s.state, "logs", ""), "tool": "log-search",
			   "op": op, "ms": round(ms, 3), "ok": ok, "project_id": "home", "result_count": count}
		files = PC.state_files()
		with files.locked(path, files.HOOK_WAIT):
			with open(path, "a", encoding="utf-8") as f:
				f.write(json.dumps(rec, separators=(",", ":")) + "\n")
			PC.trim_jsonl_by_kind(path)
	except Exception:
		pass


def main():
	"""Parse the command line, run the subcommand and record its time."""
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sp = ap.add_subparsers(dest="cmd", required=True)
	par = argparse.ArgumentParser(add_help=False)
	par.add_argument("text", nargs="+")
	par.add_argument("--project")
	par.add_argument("--since")
	par.add_argument("--limit", type=int)
	par.add_argument("--no-index", action="store_true")
	par.add_argument("--exact", action="store_true", help="no other words")
	for name, fn in (("said", cmd_said), ("decided", cmd_decided), ("failed", cmd_failed), ("job", cmd_job), ("show", cmd_show)):
		p = sp.add_parser(name, parents=[par])
		p.set_defaults(f=fn)
		if name == "decided":
			p.add_argument("--brief", action="store_true", help=argparse.SUPPRESS)
		if name == "said":
			p.add_argument("--all-who", action="store_true", help="the master's replies too")
	p = sp.add_parser("words")
	p.add_argument("text", nargs="?")
	p.add_argument("--add")
	p.add_argument("--remove")
	p.add_argument("--project")
	p.add_argument("--no-index", action="store_true")
	p.set_defaults(f=cmd_words)
	p = sp.add_parser("lists")
	p.add_argument("--max-seconds", type=int, default=0)
	p.add_argument("--no-embed", action="store_true")
	p.set_defaults(f=cmd_lists)
	p = sp.add_parser("index")
	p.add_argument("--max-seconds", type=int, default=0)
	p.add_argument("--background", action="store_true", help="the whole history: pause while the load is high")
	p.add_argument("--step", action="store_true", help=argparse.SUPPRESS)
	p.add_argument("--days", type=float, default=0, help="only files changed in the last N days")
	p.set_defaults(f=cmd_index)
	sp.add_parser("stats").set_defaults(f=cmd_stats)
	a = ap.parse_args()
	if a.cmd in ("said", "decided", "failed", "job", "show"):
		a.texts, a.text = list(a.text), a.text[0]
		if len(a.texts) > 1 and a.cmd in ("job", "show"):
			ap.error(a.cmd + " takes one name")
		if a.limit is None:
			a.limit = 10 if len(a.texts) > 1 else 5
	try:
		sys.stdout.reconfigure(encoding="utf-8", errors="replace")
		PC.lower_priority()
	except (AttributeError, OSError, ValueError):
		pass
	t0, got, ok = time.perf_counter(), 0, False
	try:
		got = a.f(a)
		ok = True
	finally:
		while _VIEWS:
			_VIEWS.pop().close()
		if a.cmd in ("said", "decided", "failed", "job", "show", "words") and not getattr(a, "brief", False):
			record(a.cmd, (time.perf_counter() - t0) * 1000.0, ok, got or 0)
	if not got and not getattr(a, "brief", False):
		print("no match")
		raise KitError(code=1)


if __name__ == "__main__":
	main()

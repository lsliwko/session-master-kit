"""Related words of the log search: the word groups, the counted list and the optional list of a local embedding model."""
import array
import collections
import hashlib
import json
import math
import operator
import os
import re
import sqlite3
import subprocess
import time

from smk.base import platform_compat as PC, suspension
from smk.base.errors import KitError
from smk.search import log_config

STOP = set("a an and are as at be by did do does for from had has have how i in is it its of on or the that this to was we were what "
		   "when where which who why with you".split())
WORD = re.compile(r"(?<![\w./\\@#-])[a-z]{3,20}(?![\w\\/@-]|\.\w)")  # whole words: no parts of paths, ids, hashes or names
MIN_DF, AUTHOR_WEIGHT, MAX_SHARE, KEEP = 5, 3, 0.1, 8
CO_MIN, CO_LIFT, CO_NPMI = 5, 5.0, 0.25
EMB_DIM, EMB_BATCH, DAY = 256, 64, 86400
EMB_KEEP, ALTS = 0.5, 2  # saved above this score; related words of one source for one word
TABLES = ("create table if not exists word(w text primary key, n int) without rowid",
		  "create table if not exists related(w text, src text, r text, score real, primary key(w, src, r)) without rowid",
		  "create table if not exists vec(w text primary key, model text, v blob) without rowid",
		  "create table if not exists kw(gid int, project text, source text, w text, main text)")


def put_meta(c, k, v):
	c.execute("insert or replace into meta values(?,?)", (k, str(v)))


def meta(c, k, default=""):
	try:
		r = c.execute("select v from meta where k=?", (k,)).fetchone()
	except sqlite3.Error:
		return default
	return r[0] if r else default


class Stop(KitError):
	"""A run ends early; what it stored stays."""


class Moved(Exception):
	"""The ledger facts in the database are newer than those by which something was decided."""


class Write:
	"""One short write transaction (readers go on, a writer never waits long). It is refused when the exclusions in force are no longer
	those of this process, or the ledger facts no longer those of FACTS (their number): what a run read and decided under the old ones
	must not come in after a clean-up."""

	def __init__(self, c, facts=None):
		self.c, self.facts = c, facts

	def __enter__(self):
		if suspension.active():
			raise Stop(suspension.ERROR)
		self.c.execute("begin immediate")
		if meta(self.c, "excluded") != log_config.current().stamp:
			self.c.execute("rollback")
			raise Stop("the exclusions changed")
		if self.facts is not None and meta(self.c, "facts") != self.facts:
			self.c.execute("rollback")
			raise Moved

	def __exit__(self, kind, *_):
		self.c.execute("rollback" if kind else "commit")


def tables(c):
	for sql in TABLES:
		c.execute(sql)


def stem(w):
	for suffix in ("ing", "ies", "es", "ed", "s"):
		if w.endswith(suffix) and len(w) - len(suffix) >= 3:
			return w[:-len(suffix)] + ("y" if suffix == "ies" else "")
	return w


def same(a, b):
	"""Forms of one word: the index's porter stemming finds these already."""
	a, b = stem(a), stem(b)
	return a == b or a.rstrip("e") == b.rstrip("e")


def count_words(c):
	"""Messages per word, only for entries not counted yet, in short transactions."""
	more = True
	while more:
		with Write(c):
			more = _count(c)


def count(c):
	"""The same within the transaction of the caller."""
	while _count(c):
		pass


def _count(c):
	rows = c.execute("select id, text from entry where id>? order by id limit 500", (int(meta(c, "words_id", 0)),)).fetchall()
	n = collections.Counter()
	for _, text in rows:
		n.update(set(WORD.findall(text.lower())))
	if suspension.active():
		raise Stop(suspension.ERROR)
	c.executemany("insert into word values(?,?) on conflict(w) do update set n=n+excluded.n", n.items())
	if rows:
		put_meta(c, "words_id", rows[-1][0])
	return bool(rows)


def forget(c, where, args=()):
	"""Delete the entries WHERE and take them out of the word counts; the caller holds the write transaction."""
	last, n = int(meta(c, "words_id", 0)), collections.Counter()
	for text, in c.execute(f"select text from entry where id<=? and ({where})", (last, *args)):
		n.update(set(WORD.findall(text.lower())))
	c.execute(f"delete from entry where {where}", args)
	c.executemany("update word set n=n-? where w=?", [(k, w) for w, k in n.items()])
	c.executemany("delete from word where w=? and n<=0", [(w,) for w in n])
	top = c.execute("select max(id) from entry").fetchone()[0] or 0
	if top < last:  # the numbers above are given out again
		put_meta(c, "words_id", top)


def eligible(c):
	jobs = {j.lower() for j, in c.execute("select distinct job from entry where job<>''")}
	top = max(MIN_DF, c.execute("select count(*) from entry").fetchone()[0] * MAX_SHARE)
	return [w for w, n in c.execute("select w, n from word where n>=? order by n desc", (MIN_DF,))
			if w not in STOP and w not in jobs and n <= top]


def save_lists(c, src, lists):
	"""Replace all lists of source `src`, in short transactions."""
	words = sorted({w for w, in c.execute("select distinct w from related where src=?", (src,))} | set(lists))
	for i in range(0, len(words), 300):
		part = words[i:i + 300]
		with Write(c):
			c.executemany("delete from related where w=? and src=?", [(w, src) for w in part])
			c.executemany("insert or replace into related values(?,?,?,?)",
						  [(w, src, r, s) for w in part for r, s in lists.get(w, ())])


def build_counted(c):
	"""Words which stand in the same message far more often than by chance; the author's messages count AUTHOR_WEIGHT times."""
	count_words(c)
	ids = {w: i for i, w in enumerate(eligible(c))}
	names = list(ids)
	docs, posts = [], [[] for _ in names]
	for text, who in c.execute("select text, who from entry"):
		found = tuple({ids[w] for w in WORD.findall(text.lower()) if w in ids})
		for _ in range(AUTHOR_WEIGHT if who == "author" else 1):
			for i in found:
				posts[i].append(len(docs))
			docs.append(found)
	total, lists = len(docs) or 1, {}
	for a, post in enumerate(posts):
		together = collections.Counter()
		for d in post:
			together.update(docs[d])
		best = []
		for b, n in together.items():
			if b == a or n < CO_MIN or n >= total or n * total < CO_LIFT * len(post) * len(posts[b]) or same(names[a], names[b]):
				continue
			score = math.log(n * total / (len(post) * len(posts[b]))) / -math.log(n / total)
			if score >= CO_NPMI:
				best.append((score, names[b]))
		if best:
			lists[names[a]] = [(r, round(s, 3)) for s, r in sorted(best, reverse=True)[:KEEP]]
	save_lists(c, "co", lists)
	with Write(c):
		put_meta(c, "co_at", time.time())
	return len(lists)


def free_memory():
	"""Free memory in percent; None when this system does not say."""
	return PC.memory_percent()


def paused():
	"""A program which the setting "pause_while" (a pattern of command lines) names is running: no embedding beside it."""
	pattern = log_config.current().pause_while
	if not pattern:
		return False
	try:
		lines = "\n".join(str(row.get("cmd") or "") for row in PC.list_processes())
		return not lines or bool(re.search(pattern, lines, re.M))
	except (OSError, subprocess.SubprocessError, re.error):
		return True


def load_now():
	"""The 1-minute load; 0 where the system does not give one."""
	given = os.environ.get("LOG_SEARCH_LOAD_NOW")
	if given:
		return float(given)
	return PC.load_average() or 0.0


def quiet():
	free = free_memory()
	return load_now() < log_config.current().max_load / 2 and free is not None and free >= 25 and not paused()


def embedder(deadline=0):
	"""embed(texts, last) through the kit's helper, on a local address only; keep_alive 0 unloads at the end."""
	from smk.search import helper_llm
	s = log_config.current()
	cfg = dict(helper_llm.DEFAULTS, host=s.host or None, ipv4_only=True)
	log_config.check_local(helper_llm.base_url(cfg))

	def embed(texts, last=False):
		left = min(300, deadline - time.time()) if deadline else 300
		if left <= 0:
			raise Stop("embedding time limit reached")
		return helper_llm.embed(dict(cfg, keep_alive=0 if last else "30s"), texts, s.model, timeout=left)

	return embed


def unit(v):
	v = v[:EMB_DIM]  # qwen3 embeddings stay usable when cut (Matryoshka)
	n = math.sqrt(sum(x * x for x in v)) or 1.0
	return array.array("f", [x / n for x in v])


def embed_missing(c, embed, deadline=0, check=True):
	"""Embed eligible words which have no vector; return (number added, whether the fill finished)."""
	have = {w for w, in c.execute("select w from vec where model=?", (log_config.current().model,))}
	todo = [w for w in eligible(c) if w not in have]
	done = 0
	for i in range(0, len(todo), EMB_BATCH):
		free = free_memory() if check else None
		if deadline and time.time() >= deadline:
			return done, False
		if check and (paused() or (free is not None and free < 25)):
			if done and not suspension.active():
				embed(["stop"], last=True)  # stopped early: unload
			return done, False
		part = todo[i:i + EMB_BATCH]
		if suspension.active():
			raise Stop(suspension.ERROR)
		vectors = embed(part, last=i + EMB_BATCH >= len(todo))
		with Write(c):
			c.executemany("insert or replace into vec values(?,?,?)", [(w, log_config.current().model, unit(v).tobytes()) for w, v in zip(part, vectors)])
		done += len(part)
	return done, True


def neighbours(c, deadline=0):
	"""The nearest words by cosine for every word with a vector. Sign bits preselect, the full vectors rank."""
	words, vecs = [], []
	for w, v in c.execute("select w, v from vec where model=?", (log_config.current().model,)):
		words.append(w)
		vecs.append(array.array("f", v))
	bits = [int("".join("1" if x > 0 else "0" for x in v), 2) for v in vecs]
	dot = getattr(math, "sumprod", lambda a, b: sum(map(operator.mul, a, b)))
	count = getattr(int, "bit_count", lambda n: bin(n).count("1"))
	lists = {}
	for a, w in enumerate(words):
		if deadline and time.time() >= deadline:
			raise Stop("embedding time limit reached")
		far = [count(bits[a] ^ y) for y in bits]
		near = sorted(range(len(words)), key=far.__getitem__)[:200]
		best = sorted(((dot(vecs[a], vecs[b]), words[b]) for b in near if b != a and not same(w, words[b])), reverse=True)[:KEEP]
		lists[w] = [(r, round(s, 3)) for s, r in best if s >= EMB_KEEP]
	return lists


def build_embedded(c, embed=None, deadline=0, check=True, daily=False):
	"""New vectors and the lists they change; (words embedded, seconds for the lists)."""
	model = log_config.current().model
	had = meta(c, "emb_model") == model and c.execute("select 1 from related where src='emb' limit 1").fetchone()
	done, complete = embed_missing(c, embed or embedder(deadline), deadline, check)
	if daily and not complete:
		return done, 0
	t = time.time()
	if daily or done or not had:
		lists = neighbours(c, deadline if daily else 0)
		save_lists(c, "emb", lists)
		with Write(c):
			put_meta(c, "emb_model", model)
			if daily and lists:
				put_meta(c, "emb_at", time.time())
	return done, time.time() - t


def daily_embed(c, deadline):
	"""On a quiet machine, fill missing vectors; wait a day after a completed fill."""
	if ("emb" not in sources() or deadline <= time.time() or
	    (meta(c, "emb_model") == log_config.current().model and time.time() - float(meta(c, "emb_at", 0)) < DAY) or not quiet()):
		return
	try:
		build_embedded(c, deadline=deadline, daily=True)
	except Exception:  # Ollama off: the words stay without a list
		pass


def refresh_lists(c, step, deadline=0):
	if suspension.active():
		return
	count_words(c)
	if time.time() - float(meta(c, "co_at", 0)) > DAY and not suspension.active():
		build_counted(c)
	if step and not suspension.active():
		limit = time.time() + 30
		daily_embed(c, min(limit, deadline) if deadline else limit)


# ---- the word groups: the file log_search.groups_file is the source, the table kw is its copy
def sources():
	"""The kinds of related words, in the order they are used; the embedding list only when it is switched on."""
	s = log_config.current()
	return [x for x in s.sources if x != "emb" or s.embed]


def group_lines():
	"""[[line, its group or None]] of the file of the groups; [] when there is none."""
	try:
		with open(log_config.current().groups, encoding="utf-8", errors="surrogateescape", newline="\n") as f:
			lines = f.readlines()
	except FileNotFoundError:
		return []
	out = []
	for line in lines:
		try:
			from smk.base import local_rows, versions
			g = local_rows.read("keywords.jsonl", versions.loads(line))
		except ValueError:
			g = None
		out.append([line, g if isinstance(g, dict) and isinstance(g.get("words"), list) and g["words"] else None])
	return out


def keywords_stamp():
	"""Of the content of the file and the exclusions: a change of either makes the table anew."""
	try:
		with open(log_config.current().groups, "rb") as f:
			data = f.read()
	except OSError:
		data = b""
	return hashlib.sha1(data + log_config.current().stamp.encode()).hexdigest()


def group_project(g):
	return str(g.get("project") or "all")


def refused(project, text):
	"""TEXT may not stand in a word group of PROJECT."""
	kept = log_config.current().decide({}, None, "", text, project="" if project == "all" else project)
	return kept is None


def allowed_words(g):
	"""The words of the group G which the exclusions leave."""
	project = group_project(g)
	words = [str(w).lower().encode("utf-8", "replace").decode() for w in g["words"]]
	words = [w for w in words if not refused(project, w)]
	return [] if refused(project, " ".join(words)) else words


def sync_keywords(c):
	stamp = keywords_stamp()
	if meta(c, "kw_stamp") == stamp:
		return
	try:
		found = [g for _, g in group_lines() if g]
	except OSError:
		found = []
	rows = []
	for i, g in enumerate(found):
		words = allowed_words(g)
		rows += [(i, group_project(g), str(g.get("source", "hand")), w, words[0]) for w in words]
	if suspension.active():
		raise Stop(suspension.ERROR)
	with Write(c):
		c.execute("delete from kw")
		c.executemany("insert into kw values(?,?,?,?,?)", rows)
		put_meta(c, "kw_stamp", stamp)


def open_words():
	"""Rebuild the group table when the file or the exclusions changed; else only a read-only look."""
	try:
		c = sqlite3.connect(log_config.current().uri(), uri=True, timeout=1)
		old = meta(c, "kw_stamp") != keywords_stamp()
		c.close()
		if old:
			w = sqlite3.connect(log_config.current().db, timeout=0.1, isolation_level=None)
			try:
				w.execute("pragma secure_delete=on")
				tables(w)
				sync_keywords(w)
			finally:
				w.close()
	except (sqlite3.Error, Stop):
		pass  # busy or an old database: the next query does it


def change_groups(add, spec, project):
	"""--add "word = a, b" joins the group of that project which has WORD, else makes one; --remove takes words or the group out.
	Every other line of the file stays as it is, also one which cannot be read as a group."""
	head, _, rest = spec.partition("=")
	word = " ".join(head.lower().split())
	others = list(dict.fromkeys(" ".join(x.lower().split()) for x in rest.split(",") if x.strip()))
	if add:
		others = [x for x in others if x != word]
	if not word or (add and not others) or not all(re.fullmatch(r"[\w\- ]{2,40}", x) for x in [word] + others):
		return "usage: words --add \"WORD = other, other\" | --remove \"WORD [= other]\""
	conf = log_config.current()
	if add and refused(project, " ".join([word] + others)):
		return "refused: an excluded topic or an excluded project"
	os.makedirs(os.path.dirname(conf.groups), exist_ok=True)
	os.makedirs(os.path.dirname(conf.db), mode=0o700, exist_ok=True)
	with PC.state_files().locked(conf.db, 30, ".keywords", record=False):
		try:
			lines = group_lines()
		except OSError as e:
			return "the file of the groups cannot be read: %s" % e
		mine = [row for row in lines if row[1] and group_project(row[1]) == project and word in [str(w).lower() for w in row[1]["words"]]]
		today = time.strftime("%Y-%m-%d")
		if add:
			if not mine:
				if lines and not lines[-1][0].endswith("\n"):
					lines[-1][0] += "\n"
				lines.append(["", {"key": word, "words": [word], "project": project, "source": "hand", "date": today}])
			row = mine[0] if mine else lines[-1]
			have = [str(w).lower() for w in row[1]["words"]]
			row[1]["words"] += [x for x in others if x not in have]
			row[1]["date"] = today
			mine = [row]
		else:
			if not mine:
				return "no such group"
			for _, g in mine:
				g["words"] = [x for x in g["words"] if others and str(x).lower() not in others]
		for row in mine:
			from smk.base import local_rows
			if row[1]["words"]:
				row[1]["key"] = row[1]["words"][0]
			row[0] = json.dumps(local_rows.new("keywords.jsonl", row[1]), separators=(",", ":"), ensure_ascii=False) + "\n" if len(row[1]["words"]) > 1 else ""
		with open(conf.groups + ".tmp", "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
			f.writelines(line for line, _ in lines)
		PC.replace_atomic(conf.groups + ".tmp", conf.groups)
	return ""


def group_words(c, word, project):
	"""The other members of the groups which hold `word` (or a form of it): the project's groups first."""
	try:
		rows = c.execute("select gid, project, w from kw").fetchall()
	except sqlite3.Error:
		return []
	mine = {(p != project, g) for g, p, w in rows if (not project or p in ("all", project)) and (w == word or same(w, word))}
	out = []
	for _, gid in sorted(mine):
		out += [w for g, _, w in rows if g == gid and not same(w, word) and w not in out]
	return out


def related_words(c, word, project):
	"""[(other word, source)] in the order of SOURCES."""
	out, seen = [], {word}
	for src in sources():
		if src == "syn":
			got = group_words(c, word, project)
		else:
			if src == "emb" and meta(c, "emb_model") != log_config.current().model:
				continue  # the list of another model
			try:
				got = [r for r, s in c.execute("select r, score from related where w=? and src=? order by score desc", (word, src))
					   if src != "emb" or s >= log_config.current().emb_min][:ALTS]
			except sqlite3.Error:
				got = []
		for r in got:
			if r not in seen:
				seen.add(r)
				out.append((r, src))
	return out


def task_topics(values, tasks):
	"""Distinct topic words of the titles and bodies, with room for both in a bounded batch."""
	words = []
	for field in ("title", "text"):
		text = " ".join(values.get(task, {}).get(field) or "" for task in tasks)
		batch = re.findall(r"\b[^\W\d_]\w{2,}\b", text.lower())
		words.extend([w for w in dict.fromkeys(batch) if w not in STOP and w not in words and not re.fullmatch("[tq][0-9]+", w)][:8])
	return words


def plain_words(query):
	"""The words of a query which may be expanded: not quoted text, numbers, T123, Q123, file names or other names."""
	out = []
	bare = re.sub(r'"[^"]*"|(?<!\w)\'[^\']*\'|`[^`]*`', " ", query)
	for token in bare.split():
		token = token.strip(".,;:!?()[]")
		if re.fullmatch(r"[A-Za-z][a-z]{2,}|[A-Z]{3,}", token) and token.lower() not in STOP:
			out.append(token.lower())
	return out


def expansions(c, query, project):
	"""{query word, or two words of a group: [(other, source)]}"""
	words = plain_words(query)
	out = {}
	if "syn" in sources():
		for a, b in zip(words, words[1:]):
			got = group_words(c, f"{a} {b}", project)
			if got:
				out[f"{a} {b}"] = [(w, "syn") for w in got]
	for w in words:
		if not any(w in k.split() for k in out):
			out[w] = related_words(c, w, project)
	return {k: v for k, v in out.items() if v}

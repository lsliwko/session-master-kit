"""Score a project's labeled docs queries in the background. Only aggregates reach the panel."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time

from smk.dashboard import shared
from smk.search import paths, queries


def _cases(path):
	"""Reject the whole fixture if any query or answer is malformed."""
	rows = json.loads(path.read_text(encoding="utf-8"))
	if not isinstance(rows, list) or not rows:
		raise ValueError
	for row in rows:
		queries.text(row["query"])
		if not isinstance(row["expected"], list) or not row["expected"]:
			raise ValueError
		for answer in row["expected"]:
			queries.relative(answer["path"])
			queries.text(answer["contains"])
	return rows


def _hit(case, rows):
	"""One hit at most, using exactly the section text visible at the default CLI cap."""
	from smk.search import doc_search
	for path, _, _, heading, text, _ in rows[:3]:
		visible = doc_search.cap(text, 1500, case["query"]).casefold()
		for answer in case["expected"]:
			needle = answer["contains"].casefold()
			if answer["path"] == path and (needle in heading.casefold() or needle in visible):
				return True
	return False


def _score(hits, total):
	"""Keep a measured zero distinct from an unavailable ranker."""
	return dict(hits=hits, pct=round(100 * hits / total, 1))


def _now():
	"""Record the time of the measurement independently of dashboard refreshes."""
	return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _corpus(c, root):
	"""Ignore no-op index refreshes, but detect content changes and a different index owner."""
	meta = dict(c.execute("select k,v from meta"))
	if not meta.get("last_index") or not meta.get("root") or Path(meta["root"]).resolve() != root.resolve():
		raise ValueError
	# File identity is path, mtime and size on older indexes, plus a content stamp on newer ones.
	files = tuple(c.execute("select * from files order by path"))
	if not files:
		raise ValueError
	return meta.get("parser_sig"), files


class Worker:
	"""Measure keywords even without a model. Yield between model calls for priority jobs."""

	def __init__(self):
		"""Keep the last complete scores and their inputs only for this server lifetime."""
		self.result = self.key = self.signature = self.pending = self.tag = None
		self.due = 0

	def close(self):
		"""Release a paused read connection and the prepared section vectors."""
		if self.pending is not None:
			self.pending.close()
			self.pending = None

	def step(self, key, ready, interval=900, backoff=False):
		"""Return true to request another short tick while the embedding queue is idle."""
		if self.key != key:
			self.close()
			self.due = 0
			self.signature = self.tag = None
			self.key = key
		now = time.monotonic()
		if self.pending is None and now >= self.due:
			self.due = now + interval
			try:
				self._start()
			except Exception:
				self.result = dict(note="Docs benchmark unavailable. Check the docs index.")
				self.signature = None
		if self.pending is not None and backoff:
			self.close()
			self.due = 0
			self.result = dict(self.result, note="Local embeddings unavailable.")
		if self.pending is not None and ready:
			try:
				if next(self.pending, False):
					return True
			except Exception:
				self.result = dict(self.result, note="Local embeddings unavailable.")
			self.pending = None
		return False

	def _same_model(self):
		"""Check the digest outside the index snapshot in case a model name was reused."""
		if not self.key:
			return True
		if self.tag and self.result and self.result.get("semantic") is not None:
			try:
				provider = shared.P.get_provider("ollama")
				request = provider._local_embedding_request(self.key[1], time.monotonic() + 2)
				return provider._local_embedding_tag(request, self.key[2]) == self.tag
			except Exception:
				pass
		return False

	def _start(self):
		"""Read only the existing home index, never run indexing or log benchmark queries."""
		m = shared.M
		root = Path(m.PROJECT)
		fixture = root / "tools/rag/eval/doc-search-cases.json"
		if not fixture.is_file():
			self.signature = self.result = None
			return
		try:
			cases = _cases(fixture)
		except (ValueError, KeyError, TypeError, OSError):
			self.signature = None
			self.result = dict(note="Check the docs benchmark cases.")
			return
		from smk.search import doc_search
		rag = shared.P.env_rag_dir() or Path(m.STATE) / "rag"
		path = paths.indexes(m.PROJECT, m.CONFIG, rag, m.PROJECTS)["doc"]
		uri = shared.P.sqlite_ro_uri(path)
		same_model = self._same_model()
		with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as c:
			c.execute("begin")
			signature = (cases, _corpus(c, root))
			if self.signature == signature and same_model:
				return
			rows = [doc_search.search(c, case["query"], 3) for case in cases]
		keyword_hits = [_hit(case, found) for case, found in zip(cases, rows)]
		self.signature = signature
		self.result = dict(measured_at=_now(), total=len(cases), keyword=_score(sum(keyword_hits), len(cases)),
		                   model=self.key[2] if self.key else None, semantic=None, hybrid=None, vs_bm25=None,
		                   note="Waiting for local embeddings." if self.key else "Local embeddings disabled.")
		if self.key:
			self.pending = self._semantic(uri, root, rows, keyword_hits)

	def _semantic(self, uri, root, rows, keyword_hits):
		"""Only publish model scores if every case ran against the same corpus."""
		from smk.search import doc_hybrid
		cases, corpus = self.signature
		opts = dict(project=shared.M.PROJECT, config=shared.M.CONFIG, state=shared.M.STATE)
		semantic = hybrid = wins = losses = 0
		with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as c:
			if _corpus(c, root) != corpus:
				self.due = 0
				return
			prepared = doc_hybrid.prepare(c, **opts)
			if prepared is None:
				self.result = dict(self.result, note="Local embeddings unavailable.")
				return
			self.tag = prepared[1]
			for case, found, keyword_hit in zip(cases, rows, keyword_hits):
				yield True
				related, mixed = doc_hybrid.rank(c, case["query"], 3, found, prepared=prepared, **opts)
				if related is None or mixed is None:
					self.result = dict(self.result, note="Local embeddings unavailable.")
					return
				semantic += _hit(case, related)
				hybrid_hit = _hit(case, mixed)
				hybrid += hybrid_hit
				wins += hybrid_hit and not keyword_hit
				losses += keyword_hit and not hybrid_hit
			if _corpus(c, root) != corpus:
				self.due = 0
				return
		self.result = dict(self.result, measured_at=_now(), note="", semantic=_score(semantic, len(cases)),
		                   hybrid=_score(hybrid, len(cases)),
		                   vs_bm25=dict(wins=wins, losses=losses, ties=len(cases) - wins - losses))

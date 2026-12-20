"""Optional local docs retrieval. Embed only the query and reuse warmed, digest-matched sections."""
import array
from contextlib import closing
import heapq
import json
import math
import operator
from pathlib import Path
import sqlite3
import time

from smk.search import embedding_model, helper_llm, paths

_BUDGET = 2.0


def _target(state, config):
	"""Honor the same effective provider selection and dedicated model as the background warmer."""
	registry = helper_llm._providers()
	settings = registry.saved_settings(state, config)
	model = embedding_model(settings)
	if not model or settings.get("semantic_docs", True) is not True:
		return None
	enabled = [name for name in settings.get("enabled_providers") or [] if name in registry.PROVIDERS]
	if settings.get("follow_master_only", True) or not enabled:
		try:
			master = json.loads(Path(state, "master.json").read_text(encoding="utf-8")).get("provider")
		except FileNotFoundError:
			master = None
		enabled = [(master or registry.env_provider_hint() or registry.DEFAULT_PROVIDER).strip().lower()]
	if "ollama" in enabled:
		return registry.get_provider("ollama"), registry.ollama_base_url(), model
	return None


def _cached(c, cache, tag, deadline):
	"""Join by current section content, never by an obsolete path or a row in another index."""
	cursor = c.execute("select path,l1,l2,heading,text from chunks order by id")
	while True:
		rows = cursor.fetchmany(500)
		if not rows:
			return
		if time.monotonic() >= deadline:
			raise TimeoutError()
		keys = [helper_llm._key(tag, helper_llm.doc_chunk_text(row[3], row[4])) for row in rows]
		sql = "select key, dim, vec from emb where model=? and key in (%s)" % ",".join("?" * len(keys))
		found = {}
		for key, dim, blob in cache.execute(sql, [tag, *keys]):
			if isinstance(blob, bytes) and len(blob) == dim * 4 and dim:
				vector = array.array("f", blob)
				norm = math.hypot(*vector)
				if norm and math.isfinite(norm):
					found[key] = vector, norm
		for row, key in zip(rows, keys):
			if key in found:
				yield (tuple(row), *found[key])


def prepare(c, *, project, config, state, deadline=None):
	"""Return a reusable snapshot of available docs embeddings, or None when unavailable."""
	try:
		deadline = deadline if deadline is not None else time.monotonic() + _BUDGET
		target = _target(state, config)
		path = Path(paths.embedding(project, config, state))
		if not target or not path.is_file():
			return None
		provider, url, model = target
		request = provider._local_embedding_request(url, deadline)
		tag = provider._local_embedding_tag(request, model)
		if not tag:
			return None
		with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)) as cache:
			rows = list(_cached(c, cache, tag, deadline))
		if rows and time.monotonic() < deadline:
			return target, tag, rows
	except Exception:
		pass  # Settings, model or cache failures cannot block BM25.
	return None


def _fuse(keyword, semantic, k):
	"""Equal-weight reciprocal rank fusion, preferring the original keyword order on ties."""
	scores = {}
	for ranking in (keyword, semantic):
		seen = set()
		for position, row in enumerate(ranking, 1):
			key = tuple(row[:5])
			if key not in seen:
				seen.add(key)
				scores[key] = scores.get(key, 0) + 1 / (60 + position)
	return [(*key, scores[key]) for key in sorted(scores, key=scores.get, reverse=True)[:k]]


def _scores(rows, query, deadline):
	"""Compute cosine similarity for compatible, finite vectors in stable index order."""
	norm = math.hypot(*query)
	if not norm or not math.isfinite(norm):
		return
	for i, (row, vector, length) in enumerate(rows):
		if i % 100 == 0 and time.monotonic() >= deadline:
			raise TimeoutError()
		if len(vector) == len(query):
			score = sum(map(operator.mul, query, vector)) / (norm * length)
			if math.isfinite(score):
				yield (*row, score)


def rank(c, query, k, keyword_rows, *, project, config, state, prepared=None):
	"""Return (semantic, hybrid). An unavailable semantic ranking is None and leaves BM25 untouched."""
	keyword = keyword_rows[:k]
	fallback = None, keyword
	if k <= 0 or not query.strip():
		return fallback
	try:
		deadline = time.monotonic() + _BUDGET
		reuse = prepared is not None
		if not reuse:
			prepared = prepare(c, project=project, config=config, state=state, deadline=deadline)
		if not prepared:
			return fallback
		target, tag, rows = prepared
		if reuse and target != _target(state, config):
			return fallback
		provider, url, model = target
		request = provider._local_embedding_request(url, deadline)
		if reuse and provider._local_embedding_tag(request, model) != tag:
			return fallback
		reference, = provider.helper_embed(request, [query], model)
		semantic = heapq.nlargest(k, _scores(rows, reference, deadline), key=operator.itemgetter(5))
		if semantic and time.monotonic() < deadline:
			return semantic, _fuse(keyword, semantic, k)
	except Exception:
		pass  # Optional model requests must never prevent a keyword search.
	return fallback

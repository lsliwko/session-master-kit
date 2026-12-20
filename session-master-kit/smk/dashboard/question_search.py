"""Optional semantic matches for Questions. Keyword search remains independent of the model and cache."""
from collections import Counter
import math
import operator
import sqlite3
import threading
import time

from smk.dashboard import shared
from smk.search import embedding_model, helper_llm, paths

_BUDGET = 5.0
_busy = threading.Lock()
_last = (None, "", False)  # target, fallback reason, needs setup. Never retain queries or messages.


def _target(model):
	"""Identify the configuration that produced a result without retaining search content."""
	return shared.M.STATE, shared.P.ollama_base_url(), model


def switches(settings):
	"""Both searches keep keywords and default to adding local semantic ranks when available."""
	return {name: settings.get(name, True) is True for name in ("semantic_docs", "semantic_questions")}


def embedding_plan(*, rebuild=False):
	"""Read effective provider policy without collecting the dashboard or probing other providers."""
	try:
		settings = shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG)
		flags = switches(settings)
		model = embedding_model(settings)
		if not model or (not rebuild and not any(flags.values())):
			return None, False, False
		enabled = [p for p in settings.get("enabled_providers") or [] if p in shared.P.PROVIDERS]
		if settings.get("follow_master_only", True) or not enabled:
			master = (shared.M.read_lock() or {}).get("provider") or shared.P.env_provider_hint() or shared.P.DEFAULT_PROVIDER
			enabled = [master.strip().lower()]
		if "ollama" in enabled:
			return _target(model), flags["semantic_questions"], flags["semantic_docs"]
	except Exception:
		pass  # damaged or incomplete settings cannot opt a search in
	return None, False, False


def configured():
	"""Return a Questions target only when hybrid ranking is enabled for Questions."""
	key, questions, _ = embedding_plan()
	return key if questions else None


def status(settings):
	"""Report effective mode in SQLite using existing provider discovery and the last search, with no model calls."""
	model = embedding_model(settings)
	result = {"mode": "keyword", "model": model, "note": "", "needs_setup": True}
	flags = switches(settings)
	if not any(flags.values()):
		result.update(needs_setup=False, note="Both searches use keywords only.")
		return result
	provider = next((p for p in settings.get("providers_catalog", []) if p.get("id") == "ollama"), {})
	if "ollama" not in (settings.get("enabled_providers") or []):
		result["note"] = "Enable Ollama in Providers to use a local embedding model."
	elif not model:
		result["note"] = "Select an embedding model under Ollama in Providers."
	else:
		try:
			key = _target(model)
			shared.P.get_provider("ollama")._local_embedding_request(key[1], 0)
		except Exception:
			result["note"] = "Set Ollama to a local loopback address."
			return result
		last, reason, needs_setup = _last
		if provider.get("model_probe_timeout"):
			result.update(needs_setup=False, note="Ollama model discovery timed out. Retry shortly.")
		elif provider.get("model_discovery") == "unavailable":
			result["note"] = "Start local Ollama and retry."
		elif provider.get("model_discovery") in ("available", "empty") and not {model, model + ":latest"}.intersection(provider.get("installed_models") or []):
			result["note"] = f"Install {model} in local Ollama or select a different model."
		elif not flags["semantic_questions"]:
			result.update(needs_setup=False, note="Questions use keywords only.")
		elif last != key:
			result["needs_setup"] = False
			result["note"] = "Run a Questions search to verify local embeddings."
		elif reason:
			result["needs_setup"] = needs_setup
			result["note"] = reason
		else:
			result.update(mode="hybrid", needs_setup=False, note="Related results combine BM25 keyword ranks and local embeddings. Exact question IDs use keywords only.")
	return result


def passages(title, topic, messages):
	"""Use the same bounded text for scheduled indexing and interactive search."""
	heading = (title + " " + topic).strip()[:180]
	for msg in messages or [""]:
		plain = " ".join(msg.split())
		text = (heading + "\n" + plain).strip()[:helper_llm.SNIPPET_CHARS]
		if text:
			yield text, plain or heading


def local_vectors(key, texts, deadline, query=None, *, refresh=False):
	"""Return the uncached unit query and local unit passage vectors."""
	state, url, model = key
	provider = shared.P.get_provider("ollama")
	request = provider._local_embedding_request(url, deadline)
	tag = provider._local_embedding_tag(request, model)
	if not tag:
		return None

	def embed(_cfg, texts, timeout=None):
		"""Reject incomplete, empty or non-finite output before it reaches the shared cache."""
		nonlocal dimension
		vectors = provider.helper_embed(request, texts, model)
		if not vectors or len(vectors) != len(texts):
			raise ValueError("Invalid embedding count")
		for v in vectors:
			if (dimension is not None and len(v) != dimension) or not any(v) or not all(map(math.isfinite, v)):
				raise ValueError("Invalid embedding")
			dimension = len(v)
		return vectors

	dimension = None
	reference = helper_llm.unit_vector(embed(None, [query])[0]) if query is not None else None
	cfg = {"embed_model": tag, "embed_db": paths.embedding(shared.M.PROJECT, shared.M.CONFIG, state)}
	vectors = helper_llm.cached_embeddings(cfg, state, texts, deadline, batch=32, embed_fn=embed, db_timeout=0, compact=True,
	                                      refresh=refresh)
	for v in vectors:
		if dimension is not None and len(v) != dimension:
			raise sqlite3.DatabaseError("Invalid cached embeddings")
		dimension = len(v)
	return reference, vectors


def _matches(key, query, candidates):
	"""Find semantically related messages, including those with no shared search words."""
	deadline = time.monotonic() + _BUDGET
	entries = [(text, row, plain) for row, messages in candidates
	           for text, plain in passages(row["title"], row["topic"], messages)]
	texts = list(dict.fromkeys(text for text, _, _ in entries))
	data = local_vectors(key, texts, deadline, query)
	if data is None:
		return [], f"{key[2]} is unavailable locally. Select an installed embedding model."
	reference, vectors = data
	sumprod = getattr(math, "sumprod", None)
	scores = {}
	for text, vector in zip(texts, vectors):
		scores[text] = sumprod(reference, vector) if sumprod else sum(map(operator.mul, reference, vector))
	if time.monotonic() > deadline:
		raise TimeoutError()
	hits = []
	seen = set()
	# Avoid filling five places with unrelated matches when a few passages are much closer than the rest.
	cutoff = max(0.45, max(scores.values(), default=0) - 0.15)
	for text, row, plain in sorted(entries, key=lambda item: (scores[item[0]], item[1]["id"]), reverse=True):
		if scores[text] < cutoff or len(hits) == 5:
			break
		if row["id"] not in seen:
			hits.append(dict(row, snippet=row["snippet"] or plain[:240]))
			seen.add(row["id"])
	return hits, ""


def _bm25(keywords, corpus):
	"""Rank keyword matches over all in-scope conversations. Equal scores retain the original keyword order."""
	k1, b = 1.2, 0.75
	size = len(corpus)
	average = sum(length for length, _ in corpus.values()) / size
	frequency = Counter(word for _, counts in corpus.values() for word in counts)
	idf = {word: math.log1p((size - df + 0.5) / (df + 0.5)) for word, df in frequency.items()}

	def score(row):
		"""Use the complete thread length and only the query term counts collected during keyword search."""
		length, counts = corpus[row["id"]]
		norm = k1 * (1 - b + b * length / average)
		return math.fsum(idf[word] * count * (k1 + 1) / (count + norm) for word, count in counts.items())

	return sorted(keywords, key=score, reverse=True)


def _fuse(lexical, semantic):
	"""Equal-weight reciprocal rank fusion. Insert lexical rows first to preserve snippets and break ties."""
	rows, scores = {}, Counter()
	for ranking in (lexical, semantic):
		for rank, row in enumerate(ranking, 1):
			n = row["id"]
			rows.setdefault(n, row)
			scores[n] += 1 / (60 + rank)
	return [rows[n] for n in sorted(rows, key=scores.get, reverse=True)]


def combine(key, query, keywords, candidates, corpus):
	"""Fuse BM25 and semantic ranks only when local search finds qualifying conversations."""
	global _last
	if not _busy.acquire(blocking=False):
		_last = key, "Local search is busy. Retry shortly.", False
		return keywords
	needs_setup = False
	try:
		hits, reason = _matches(key, query, candidates)
		needs_setup = bool(reason)  # configured model not installed locally
	except (TimeoutError, helper_llm.HelperError):
		reason = "Local search timed out. Retry to continue filling the cache."
	except OSError:
		needs_setup = True
		reason = "Local Ollama is unavailable. Start it and retry."
	except sqlite3.Error:
		reason = "Embedding cache unavailable. Check the cache path and retry."
	except Exception:
		needs_setup = True
		reason = f"{key[2]} failed. Select a working local embedding model."
	finally:
		_busy.release()
	_last = key, reason, needs_setup
	if reason or not hits:
		return keywords
	return _fuse(_bm25(keywords, corpus), hits)

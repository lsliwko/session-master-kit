"""Sources for optional background embedding in the dashboard."""
import re
import time
from pathlib import Path

from smk.dashboard import question_search, shared
from smk.project.folders import list_excludes
from smk.search import helper_llm

_BATCH_BUDGET = 15.0


def question_texts(ids=None, progress=None):
	"""Yield search passages for a set of question IDs or for the whole ledger, including archives."""
	ledger = shared.ledger
	wanted = ids if ids is not None else {ev["id"] for ev in ledger.archived_question_events() if ev["event"] in ("add", "ask")}
	opened, answered, author, threads = ledger.question_snapshot(archive_ids=wanted)
	blocks = opened + answered + list(author.values())
	if ids is not None:
		blocks = [block for block in blocks if ledger.q_num(block) in ids]
	if progress:
		progress(0, len(blocks))
	for count, block in enumerate(blocks, 1):
		n = ledger.q_num(block)
		messages = [message["text"] for message in threads[n]["messages"]]
		for text, _ in question_search.passages(ledger.q_title(block), ledger.q_field(block, "Topic"), messages):
			yield text
		if progress:
			progress(count, len(blocks))


def doc_texts(progress=None):
	"""Read current Markdown directly, independent of the presence or age of the search index."""
	from smk import readers
	reader = readers.get_reader("markdown")
	root = Path(shared.M.PROJECT)
	docs = root / "docs"
	config = shared.M.CONFIG.get("doc_search") or {}
	exclude = tuple(config.get("exclude", ["docs/agent-status/", "docs/open-questions.md", "docs/open-tasks.md"]))
	record = getattr(shared.M, "PROJECT_RECORD", None)
	lists = list_excludes("home", record) if record else None
	files = []
	if not docs.is_symlink() and docs.is_dir():
		for path in docs.rglob("*.md"):
			rel = path.relative_to(root).as_posix()
			if not rel.startswith(exclude) and not (lists and re.search(lists, rel)) and not path.is_symlink() and path.is_file():
				files.append((path, rel))
	if progress:
		progress(0, len(files))
	for count, (path, rel) in enumerate(files, 1):
		try:
			source = readers.Source(rel, path.read_text(encoding="utf-8", errors="replace"))
			chunks = reader.parse(source).chunks
		except OSError:
			chunks = ()
		for _, _, heading, text in chunks:
			yield helper_llm.doc_chunk_text(heading, text)
		if progress:
			progress(count, len(files))


def warm_batch(key, texts, modes=None, *, rebuild=False):
	"""Cache a deduplicated batch, leaving retries and backoff to the background queue."""
	target, questions, docs = question_search.embedding_plan(rebuild=rebuild)
	if not key or key != target or (modes is not None and modes != (questions, docs)):
		raise ValueError("Local embedding settings changed")
	texts = list(dict.fromkeys(texts))
	if texts and question_search.local_vectors(key, texts, time.monotonic() + _BATCH_BUDGET, refresh=rebuild) is None:
		raise ValueError("Local embedding model unavailable")

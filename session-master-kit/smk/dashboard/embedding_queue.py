"""Warm the optional local embedding cache without adding work to a question writer."""
from contextlib import contextmanager
from itertools import chain, islice
import json
import os
from threading import Event, Lock, Thread
import time

from smk.dashboard import doc_benchmark, question_search, shared


_POLL = 5
_SWEEP = 15 * 60
_BATCH = 16
_lock = Lock()
_progress = None
_question_progress = None
_benchmark = None
_wake = None
_rebuild = None
_result = ""


def request_rebuild(key):
	"""Reserve one pass on the existing worker, including while it finishes a normal batch."""
	global _rebuild, _result
	with _lock:
		if _wake is None or _rebuild is not None:
			return False
		_rebuild, _result = key, ""
		_wake.set()
		return True


def rebuild_status():
	"""Report the last manual pass without exposing a cache path or provider settings."""
	with _lock:
		return dict(running=_rebuild is not None, message=_result)


def _rebuild_batches(sources, stop):
	"""Keep the final Questions batch separate so Docs discovery waits for its success."""
	_report(stop, 0, questions=True)
	completed = (0, None)

	def progress(processed, total):
		"""Stage whole questions until their last passages have been embedded."""
		nonlocal completed
		completed = processed, total
		if processed == 0:
			_report(stop, 0, total, questions=True)

	batch = []
	for text in sources.question_texts(progress=progress):
		# Reading one passage ahead lets a question end exactly on the batch boundary.
		if len(batch) == _BATCH:
			yield batch, completed
			batch = []
		batch.append(text)
	if batch:
		yield batch, completed
	docs = _documents(sources, stop)
	while batch := list(islice(docs, _BATCH)):
		yield batch, None


def _rebuild_all(key, stop, wake):
	"""Refresh both sources once, independently of the switches used for automatic scans."""
	global _rebuild, _result
	try:
		from smk.dashboard import embedding_sources as sources
		batches = _rebuild_batches(sources, stop)
		while not stop.is_set():
			batch, completed = next(batches, (None, None))
			if not batch or stop.is_set():
				break
			sources.warm_batch(key, batch, rebuild=True)
			if completed:
				_report(stop, *completed, questions=True)
			wake.wait(0.25)
			wake.clear()
		message = "Rebuilt embeddings for docs and Questions."
	except Exception:
		message = "Embedding rebuild failed. Check the local model and cache, then retry."
	_report(stop)
	with _lock:
		if not stop.is_set():
			_rebuild, _result = None, message


def settings_changed():
	"""Break the current worker's polling or retry delay after an embedding target change."""
	wake = _wake
	if wake is not None:
		wake.set()


def docs_benchmark():
	"""Return cached aggregate scores without reading the index or querying a model."""
	worker = _benchmark
	return worker.result if worker else None


def docs_progress():
	"""Copy the live file counts without making the panel wait for scanning or inference."""
	with _lock:
		return dict(_progress) if _progress else None


def question_progress():
	"""Copy the live Questions counts during a manual rebuild."""
	with _lock:
		return dict(_question_progress) if _question_progress else None


def _report(stop, processed=None, total=None, *, questions=False):
	"""Reject late updates from a stopped worker after a server restart."""
	global _progress, _question_progress
	with _lock:
		if stop is None or not stop.is_set():
			counts = None if processed is None else dict(processed=processed, total=total)
			_progress = None if questions else counts
			_question_progress = counts if questions else None


def _changes(previous):
	"""Read only appended revisions from either CLI or dashboard. Treat a new segment as a fresh tail."""
	path = shared.ledger.ledger_path()
	try:
		with open(path, "rb") as f:
			stat = os.fstat(f.fileno())
			current = (stat.st_size, stat.st_mtime_ns)
			if previous is None or current == previous:
				return current, set()
			if stat.st_size > previous[0]:
				f.seek(previous[0])
			tail = f.read(stat.st_size - f.tell())
	except FileNotFoundError:
		return (0, 0), set()
	# Only consume complete lines. Retry an unfinished final revision on the next poll.
	end = tail.rfind(b"\n") + 1
	current = (stat.st_size - len(tail) + end, stat.st_mtime_ns)
	ids = set()
	for line in tail[:end].splitlines():
		if not line:
			continue
		for ref in json.loads(line)["put"]:
			if ref.startswith("archive/"):
				ref = ref[8:]
			if ref.startswith("Q") and ref[1:].isdecimal():
				ids.add(int(ref[1:]))
	return current, ids


def _documents(sources, stop):
	"""Show discovery first. Leave the final file in progress until its last batch finishes."""
	_report(stop, 0)

	def progress(processed, total):
		"""Count files whose chunks have all been yielded."""
		if processed < total:
			_report(stop, processed, total)

	yield from sources.doc_texts(progress=progress)


class _Queue:
	"""Serve changed question IDs before the next batch of the regular scan."""

	def __init__(self, key, stop, questions=True, docs=True):
		"""Start with a catch-up scan after startup or a settings change."""
		self.key = key
		self.questions = questions
		self.docs = docs
		self.stop = stop
		self.cursor = None
		self.poll = self.sweep = 0
		self.pending = set()
		self.priority = iter(())
		self.bulk = iter(())

	def step(self, now):
		"""Process at most one batch and return the interruptible delay until the next tick."""
		from smk.dashboard import embedding_sources as sources
		if self.questions and now >= self.poll:
			cursor, changes = _changes(self.cursor)
			if self.cursor and cursor != self.cursor and cursor[0] <= self.cursor[0]:
				# A seal can move revisions between polls into history. Catch up from the snapshot.
				self.sweep = 0
				self.bulk = iter(())
				_report(self.stop)
			self.cursor = cursor
			self.pending.update(changes)
			self.poll = now + _POLL
		batch = list(islice(self.priority, _BATCH))
		if not batch and self.pending:
			self.priority = iter(sources.question_texts(self.pending))
			self.pending = set()
			batch = list(islice(self.priority, _BATCH))
		if not batch:
			batch = list(islice(self.bulk, _BATCH))
			if not batch and now >= self.sweep:
				_report(self.stop)
				self.bulk = chain(sources.question_texts() if self.questions else (),
				                  _documents(sources, self.stop) if self.docs else ())
				self.sweep = now + _SWEEP
				batch = list(islice(self.bulk, _BATCH))
		if not batch or self.stop.is_set():
			_report(self.stop)
			return _POLL
		sources.warm_batch(self.key, batch, (self.questions, self.docs))
		return 0.25


def _run(stop, wake):
	"""Cancel pending passages when disabled and retry unavailable local providers after a pause."""
	global _benchmark
	_benchmark = benchmark = doc_benchmark.Worker()
	queue = None
	while not stop.is_set():
		wake.clear()
		with _lock:
			requested = _rebuild
		if requested is not None:
			_report(stop)
			benchmark.close()
			_rebuild_all(requested, stop, wake)
			if not stop.is_set():
				_benchmark = benchmark = doc_benchmark.Worker()
			continue
		docs_key = None
		try:
			key, questions, docs = question_search.embedding_plan()
			docs_key = key if docs else None
			if queue is None or (key, questions, docs) != (queue.key, queue.questions, queue.docs):
				_report(stop)
				queue = _Queue(key, stop, questions, docs) if key else None
			delay = queue.step(time.monotonic()) if queue else _POLL
		except Exception:
			# Cache entries survive a failed batch. Revisit the current records on the next pass.
			_report(stop)
			queue = None
			delay = 60
		if not stop.is_set() and not wake.is_set() and benchmark.step(docs_key, ready=delay == _POLL, interval=_SWEEP, backoff=delay > _POLL):
			delay = 0.25
		if not stop.is_set():
			wake.wait(delay)
	benchmark.close()


@contextmanager
def running():
	"""Keep the worker within a single server lifetime, including automatic restarts."""
	global _benchmark, _wake, _rebuild, _result
	stop = Event()
	_wake = wake = Event()
	worker = Thread(target=_run, args=(stop, wake), name="dashboard-embeddings", daemon=True)
	worker.start()
	try:
		yield
	finally:
		with _lock:
			_wake = _rebuild = None
			_result = ""
			stop.set()
		wake.set()
		_benchmark = None
		_report(None)
		worker.join(timeout=3)

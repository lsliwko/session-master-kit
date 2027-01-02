"""Read + hash part of a full code-index scan in a pool of worker processes (spawn: the same on Windows, macOS and Linux).

The pool only returns {path: (state, stamp)} (smk_scan_worker.file_state); parsing and every database write stay in the caller."""
import contextlib
import importlib
import itertools
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor

MIN_FILES = 500		# a smaller scan is faster serial than the start of the workers
MAX_WORKERS = 4
HERE = os.path.dirname(os.path.abspath(__file__))
GONE, BIG, SKIP, OK = "gone", "big", "skip", "ok"	# the states of smk_scan_worker


def worker_count(files):
	"""Workers for FILES files: min(MAX_WORKERS, cpus), 0 when the scan is too small for a pool."""
	n = min(MAX_WORKERS, os.cpu_count() or 1)
	return n if n > 1 and files >= MIN_FILES else 0


@contextlib.contextmanager
def _workers_see_worker_module():
	"""Spawned workers get the sys.path of this process, and they re-import __main__ from its file: the entry scripts of the kit load the
	package through a loader that the workers do not have. So HERE is put on the path for the pool and the main module's file is hidden."""
	main = sys.modules.get("__main__")
	saved = {k: main.__dict__[k] for k in ("__file__", "__spec__") if main is not None and k in main.__dict__}
	sys.path.insert(0, HERE)
	if main is not None:
		main.__dict__.pop("__file__", None)
		main.__dict__["__spec__"] = None
	try:
		yield
	finally:
		if main is not None:
			main.__dict__.update(saved)
			if "__spec__" not in saved:
				main.__dict__.pop("__spec__", None)
		with contextlib.suppress(ValueError):
			sys.path.remove(HERE)


def scan(paths, limit):
	"""Return {path: (state, stamp)} for PATHS, or {} when no pool is wanted or it failed (the caller then reads serially)."""
	n = worker_count(len(paths))
	from smk.base import suspension
	if not n or suspension.active():
		return {}
	try:
		with _workers_see_worker_module():
			worker = importlib.import_module("smk_scan_worker")	# the top-level copy: the one that is pickled by name
			with ProcessPoolExecutor(n, mp_context=multiprocessing.get_context("spawn"),
									 initializer=worker.end_with_parent) as pool:
				return dict(zip(paths, pool.map(worker.file_state, paths, itertools.repeat(limit), chunksize=256)))
	except Exception:	# no spawn possible, a worker died, ...: the serial scan gives the same index
		return {}

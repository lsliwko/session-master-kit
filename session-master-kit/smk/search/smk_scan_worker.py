"""Worker side of the pooled code-index scan (scan_pool.py): the read + hash of one file.

Standard library only, no kit imports. A spawned worker has no kit loader, so it imports this file as the top-level module
`smk_scan_worker` from the folder that scan_pool.py puts on the sys.path of the workers. Plain strings and ints in and out."""
import hashlib
import multiprocessing
import os
import threading

GONE, BIG, SKIP, OK = "gone", "big", "skip", "ok"


def end_with_parent():
	"""Pool initializer: a worker ends when the process that started it dies, so none stays behind holding its pipes."""
	parent = multiprocessing.parent_process()
	if parent is not None:
		threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()


def file_state(path, limit):
	"""Return (state, stamp): GONE (unreadable), BIG (over LIMIT bytes), SKIP (binary or grew over LIMIT while read) or OK with
	the stamp `mtime_ns:size:sha256` that catalog.file_stamp makes for the same file."""
	try:
		st = os.stat(path)
		if st.st_size > limit:
			return BIG, None
		with open(path, "rb") as fh:
			raw = fh.read(limit + 1)
	except OSError:
		return GONE, None
	if len(raw) > limit or b"\0" in raw:
		return SKIP, None
	return OK, f"{st.st_mtime_ns}:{st.st_size}:{hashlib.sha256(raw).hexdigest()}"

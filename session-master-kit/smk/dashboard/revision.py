"""The ledger revision a waiting page asks for: cheap enough for every few seconds, no snapshot and no replay."""
import json
import os
import threading

from smk.base.binding import for_master
from smk.dashboard import api_core
from smk.dashboard import api_reads
from smk.dashboard import shared

WINDOW = 256 * 1024	# read of a ledger seen for the first time, from its end
_SEEN = {}	# path -> ((inode, size, mtime_ns), bytes read, revision)
_LOCK = threading.Lock()


def _newest(data, revision, any_row):
	"""The number of the last whole line of DATA that changes more than run records; ANY_ROW: every row counts."""
	for line in reversed(data.split(b"\n")):
		try:
			row = json.loads(line)
			if any_row or any(not key.startswith("R:") for key in row["put"]):
				return row["n"]
		except (ValueError, KeyError, TypeError, AttributeError):
			continue
	return revision


def ledger_revision(path):
	"""The number of the newest ledger row that is not only run records (0 without a ledger). Only appended bytes are read."""
	try:
		st = os.stat(path)
	except OSError:
		return 0
	stamp = st.st_ino, st.st_size, st.st_mtime_ns
	with _LOCK:
		kept = _SEEN.get(path)
		if kept and kept[0] == stamp:
			return kept[2]
		# the same file, only longer: the ledger is appended to; anything else is read anew
		follows = bool(kept) and kept[0][0] == st.st_ino and st.st_size > kept[0][1]
		start = kept[1] if follows else max(0, st.st_size - WINDOW)
		try:
			with open(path, "rb") as f:
				f.seek(start)
				data = f.read()
		except OSError:
			return kept[2] if kept else 0
		end = data.rfind(b"\n") + 1	# a half line waits for its end
		revision = _newest(data[:end], kept[2] if follows else None, False)
		if revision is None:
			revision = _newest(data[:end], 0, True)
		_SEEN[path] = stamp, start + end, revision
		return revision


def now():
	"""One text that changes with every ledger change a waiting page shows at once, and with the question topics."""
	try:
		from smk.ledger import question_topics
		topics = os.stat(for_master(question_topics, shared.submod).state_path()).st_mtime_ns
	except OSError:
		topics = 0
	try:
		return "%d.%d" % (ledger_revision(shared.ledger.ledger_path()), topics)
	except Exception:	# the panels answer also without it
		return None


def get_revision(ctx, _query):
	"""Has anything changed: a waiting page asks this instead of its panels. Reads no snapshot."""
	return {"revision": now(), "server_id": ctx.get("server_id"), "page_version": api_core._page_assets()[0],
	        "restart_error": ctx.get("restart_error", "")}


def get_panels(ctx, query):
	"""The panel read with the revision its data is at least as new as."""
	seen = now()	# before the data: a change in between is asked for again
	answer = api_reads.get_panels(ctx, query)
	answer["revision"] = seen
	return answer

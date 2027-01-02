"""The queue file as text, for the queue service: it reads and writes the file many times a minute, and most of its size is in jobs
that no longer change. A text read or written before is not parsed again, and a job that did not change is not encoded again.
The result is byte for byte that of json.loads and json.dumps. Beside the file each write notes which jobs are not finished
(<file>.live), so that a process which waits for a job need not read the queue."""
import hashlib
import json
import marshal
import os

from smk.base import platform_compat as PC, versions

_ON = [False]
_READ = [None]	# (digest of the file's bytes, the parsed queue as marshal bytes)
_READY = [None]	# (path, exact bytes, prepared queue as marshal bytes)
_JOBS = {}	# job id -> (digest of the job, its JSON text)
FINAL = ("done", "reported", "failed", "cancelled")
_PLAIN = (str, int, float, bool, type(None))


def keep():
	"""This process lives long: keep what it reads and writes."""
	_ON[0] = True


def kept():
	return _ON[0]


def drop():
	"""Forget all that was kept."""
	_ON[0], _READ[0] = False, None
	_READY[0] = None
	_JOBS.clear()


def decode(raw):
	"""json.loads of the bytes RAW; a copy of the last result when the bytes are the same."""
	if not _ON[0]:
		return versions.queue_loads(raw.decode("utf-8"))
	digest, last = hashlib.sha1(raw).digest(), _READ[0]
	if last and last[0] == digest:
		return marshal.loads(last[1])
	data = versions.queue_loads(raw.decode("utf-8"))
	_READ[0] = digest, marshal.dumps(data)
	return data


_KEY_BYTES = 2048


def _job(job):
	"""json.dumps(JOB), from the last time when the job is the same."""
	number, key = job.get("id"), marshal.dumps(job, 2)
	if len(key) > _KEY_BYTES:	# a large job: its digest, not its bytes, is kept
		key = ("sha1", hashlib.sha1(key).digest())
	last = _JOBS.get(number)
	if not last or last[0] != key:
		last = _JOBS[number] = key, json.dumps(job)
	return last[1]


def encode(state):
	"""json.dumps(STATE)."""
	jobs = state.get("jobs")
	if not _ON[0] or type(jobs) is not list or not all(type(j) is dict and type(j.get("id")) in _PLAIN for j in jobs) or not all(
	        type(k) is str for k in state):
		return json.dumps(state)
	text = "{%s}" % ", ".join("%s: %s" % (json.dumps(k), "[%s]" % ", ".join(map(_job, v)) if k == "jobs" else json.dumps(v))
	                          for k, v in state.items())
	for number in set(_JOBS) - {j.get("id") for j in jobs}:
		del _JOBS[number]
	return text


def _plain(value):
	"""True when a parse of the text of VALUE gives VALUE back, types included (no tuple, no key that is not text)."""
	kind = type(value)
	if kind is dict:
		return all(type(k) is str and (type(v) in _PLAIN or _plain(v)) for k, v in value.items())
	if kind is list:
		return all(type(v) in _PLAIN or _plain(v) for v in value)
	return kind in _PLAIN


def load(name, prepared):
	"""Prepare the service's read-only view once per exact file content. Writes still validate both sides."""
	raw, reused = None, False

	def read(content):
		nonlocal raw, reused
		raw = content
		last = _READY[0]
		if last and last[:2] == (name, raw):
			reused = True
			return marshal.loads(last[2])
		return decode(raw)

	status, state, _ = PC.state_files().load_json(name, dict, read if _ON[0] else decode)
	if status != "ok" or not isinstance(state.get("jobs"), list):
		return None
	if reused:
		return state
	state = prepared(state)
	if raw is not None:
		_READY[0] = name, raw, marshal.dumps(state, 2)
	return state


def written(name, state, text):
	"""TEXT, made of STATE, is the file NAME now: not parsed again when a parse would give STATE."""
	if _ON[0] and _plain(state):
		_READ[0] = hashlib.sha1(text.encode("utf-8")).digest(), marshal.dumps(state, 2)	# version 2 shares no list, as a parse
	_note_live(name, state)


def mark(name):
	"""What tells one content of the file NAME from the next: every write replaces it, and the last
	value tells a write in place which kept size and time. None without the file."""
	try:
		st = os.stat(name)
	except OSError:
		return None
	return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _note_live(name, state):
	"""Under the lock: note beside NAME, just written, which jobs of STATE are not finished. A failure is no failed write."""
	try:
		ids = [j.get("id") for j in state["jobs"] if j.get("state") not in FINAL]
		text = json.dumps({"of": mark(name), "ids": ids})
		PC.state_files().write_file(name + ".live", text, fsync=False, mode=0o600)
	except (OSError, KeyError, TypeError, AttributeError):	# the waiter then reads the queue itself
		pass


def unfinished(name, number, seen=None):
	"""The mark of the file NAME when job NUMBER is known to be unfinished in it without reading the file: it is the file of
	mark SEEN, or its note says so. None: read the queue."""
	now = mark(name)
	if now is None or now == seen:
		return now
	try:
		with open(name + ".live", encoding="utf-8") as f:
			note = json.load(f)
		if note["of"] == now and number in note["ids"]:
			return now
	except (OSError, ValueError, KeyError, TypeError):
		pass
	return None


class Codec:
	"""The queue file for state_files.update_json."""
	decode, encode, written = staticmethod(decode), staticmethod(encode), staticmethod(written)


def _condition(ref, pins):
	"""Convert command syntax at the persistence boundary."""
	number, equal, choice = ref.partition("=")
	if equal and number.startswith("Q") and number[1:].isdigit():
		return dict(question=int(number[1:]), prompt=pins[ref], chosen=choice)
	if ref[:1] in ("T", "Q") and ref[1:].isdigit():
		return {"task" if ref[0] == "T" else "question": int(ref[1:])}
	name, _, arg = ref.partition(" ")
	if name == "patch":
		path, _, folder = arg.rpartition(" in ")
		return dict(patch=path, folder=folder)
	if name not in ("date", "version", "job", "agent", "file"):
		raise ValueError("Unknown queue condition")
	return {name: int(arg) if name == "job" else arg}


def _ref(item, pins):
	from smk.base import versions
	if "prompt" in item:
		versions.check(item, "question:i prompt:s chosen:s")
		ref = "Q%d=%s" % (item["question"], item["chosen"])
		pins[ref] = item["prompt"]
		return ref
	if "patch" in item:
		versions.check(item, "patch:s folder:s")
		return "patch %s in %s" % (item["patch"], item["folder"])
	for name in ("task", "question", "job", "date", "version", "file", "agent"):
		if name in item:
			versions.check(item, name + (":i" if name in ("task", "question", "job") else ":s"))
			return {"task": "T", "question": "Q"}.get(name, name + " ") + str(item[name])
	raise ValueError("Unknown queue condition")


def _checked(state):
	"""Validate before decoding the versioned jobs or committing changes to them."""
	from smk.base import local_rows
	fields = local_rows.FIELDS
	local_rows.check(state, "queue.json")
	if "schema" in state:
		versions.check(local_rows.known(state, "queue.json"), fields["queue.json"])
		for place in state.get("kept", {}).values():
			spec = "agent:s since:e used:i cpus:i until:e"
			versions.check(local_rows.known(place, "queue reservation", spec), spec)
	for item in state.get("outbox", []):
		local_rows.check(item, "outbox item")
		if "schema" in item:
			versions.check(local_rows.known(item, "outbox item"), fields["outbox item"])
	for row in state.get("jobs", []):
		if isinstance(row, dict) and ("origin_home" in row or "origin_v" in row):
			root = row.get("origin_home")
			if type(row.get("origin_v")) is not int or row["origin_v"] != 1 or not isinstance(root, str) or not os.path.isabs(root) or os.path.realpath(root) != root:
				raise ValueError("invalid or unsupported queue job origin")
		if not isinstance(row, dict) or "schema" not in row:
			continue
		local_rows.check(row, "queue job")
		spec = fields["Each job"] + " " + fields["Job options and results"]
		versions.check(local_rows.known(row, "queue job", spec), spec)
		if "start" in row:
			versions.check(local_rows.known(row["start"], "start for agent or next"), fields["start for agent or next"])
	return state


def restore(state):
	"""Resolve references and passed indices only for individually versioned jobs."""
	_checked(state)
	for row in state.get("jobs", []):
		if not isinstance(row, dict) or "schema" not in row:
			continue
		if row.get("minutes") is None:
			row["minutes"] = float("inf")
		if "start" not in row:
			continue
		start = row["start"]
		pins, passed = {}, {}
		refs = [_ref(item, pins) for item in start["when"]]
		seen = set()
		for item in start["passed"]:
			versions.check(item, "index:i run_id?:s")
			index = item["index"]
			if not 0 <= index < len(refs) or index in seen:
				raise ValueError("Invalid queue pass index")
			seen.add(index)
			if refs[index] not in pins:
				passed[refs[index]] = item.get("run_id", True)
		start.update(when=refs, passed=passed, _pins=pins)
	return state


def persist(state, legacy):
	"""Keep historical jobs in their original generation."""
	jobs = []
	for row in state["jobs"]:
		if id(row) in legacy and "schema" not in row:
			jobs.append(row)
			continue
		job = dict(row, schema=1)
		if job.get("minutes") == float("inf"):
			job["minutes"] = None
		if "start" in job:
			start = job["start"] = dict(job["start"])
			pins, refs, passed = start.pop("_pins", {}), start["when"], start["passed"]
			start["when"] = [_condition(ref, pins) for ref in refs]
			start["passed"] = [dict(index=i, **({"run_id": passed[ref]} if isinstance(passed[ref], str) else {}))
			                   for i, ref in enumerate(refs) if ref in passed and ref not in pins]
		jobs.append(job)
	doc = dict(state, jobs=jobs, schema=1)
	if "schema" not in state:
		doc.setdefault("paused", False)
		doc.setdefault("paused_machines", [])
	if "outbox" in state:
		# Old receipts without a destination resolve it from the original job at delivery.
		doc["outbox"] = [dict(row, schema=1) if "state_dir" in row else row for row in state["outbox"]]
	return _checked(doc)

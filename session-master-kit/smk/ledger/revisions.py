"""Ordered ledger revisions. All writers run inside the project ledger lock."""
from collections.abc import MutableMapping
from hashlib import sha256
import json
import marshal
from pathlib import Path
import re
import sys
import threading
import weakref

from smk.base import platform_compat, versions
from smk.base.errors import KitError

state_files = platform_compat.state_files()
database_for = None	# set by the ledger store: PATH -> its SQLite database (the project ledger), None for other files
with_copies = None	# set by the ledger store: (PATH, database, keys, SAVE) -> SAVE(), then the projects' own copies follow


def _database(path):
	"""(module smk.ledger.database, database path) for the project ledger, else (None, None)."""
	db = database_for(path) if database_for else None
	if db is None:
		return None, None
	from smk.ledger import database
	return database, db


def encode(row):
	"""The wire representation is also used to stage and verify upgrades."""
	return (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def entry(state, *, by, project, ts, op, put, **metadata):
	"""Build one revision from the complete values produced by a checked command."""
	from smk.ledger import wire
	return dict(v=3, n=state.n + 1, by=by, project=project, ts=ts, op=op, put=wire.encode_put(state.stored, put, state.values), **metadata)


class State:
	"""Latest values and their revision numbers. Command semantics belong to writers."""

	def __init__(self):
		"""Initialize an empty ledger state with the first available IDs."""
		self.n = 0
		self.stored = {}	# original schema-tagged values, independent of the projected view
		self.values = {}
		self.versions = {}
		self.next_ids = dict(T=1, Q=1, M=1)

	def raw(self, key):
		"""Unmodified record for a snapshot or a database rebuild."""
		if key not in self.stored:
			value = self.values[key]
			return self.stored.get(key, value)
		return self.stored[key]

	def hydrate(self, values):
		"""Resolve the resident entries without loading deferred turns."""
		from smk.ledger import wire
		wire.hydrate(self, values)

	def apply(self, row):
		"""Require contiguous history. A skipped record could silently change a decision."""
		if (not isinstance(row, dict) or type(row.get("n")) is not int or row["n"] != self.n + 1
		        or not all(isinstance(row.get(k), str) and row[k] for k in ("ts", "by", "project", "op"))
		        or not isinstance(row.get("put"), dict) or not row["put"]
		        or not all(isinstance(key, str) and key for key in row["put"])):
			raise KitError(f"Invalid ledger revision. Expected v2 sequence {self.n + 1} or v3 at the same number.")
		from smk.ledger import wire
		wire.checked(row)
		put = row["put"]
		if row["v"] == 3:
			projected = wire.projection(put, self)
			self.stored.update(put)
		else:
			projected = put
			for key in put:
				self.stored.pop(key, None)
		for key, value in projected.items():
			number = re.fullmatch(r"([TQM])(\d+)", key)
			if number:
				kind = number[1]
				self.next_ids[kind] = max(self.next_ids[kind], int(number[2]) + 1)
			elif key in ("next/T", "next/Q", "next/M"):
				if type(value) is not int or value < 1:
					raise KitError(f"Invalid ID watermark at revision {row['n']}")
				self.next_ids[key[-1]] = max(self.next_ids[key[-1]], value)
			self.versions[key] = row["n"]
		self.values.update(projected)
		self.n = row["n"]


def _decode(line):
	"""Accept parsed rows for conversion and bytes or text for on-disk replay."""
	try:
		return versions.loads(line) if isinstance(line, (str, bytes)) else line
	except (ValueError, UnicodeError) as exc:
		raise KitError(f"Unreadable ledger revision ({exc})") from exc


def replay(lines, state=None, *, metrics=None):
	"""Replay a stream from its start or from the end of a verified snapshot."""
	state = state or State()
	for line in lines:
		row = _decode(line)
		state.apply(row)
		if metrics is not None and state.n == 1:
			metrics["first_ts"] = row["ts"]
	return state


def _complete(data):
	"""DATA without a last line that has no line end and is no whole revision: an append in progress, or one cut off by a crash
	(the line end is written last). A damaged line that ends with a line end stays and fails the replay."""
	if not data or data.endswith(b"\n"):
		return data
	start = data.rfind(b"\n") + 1
	try:
		if isinstance(json.loads(data[start:]), dict):
			return data
	except (ValueError, UnicodeError):
		pass
	return data[:start]


_CUT = {}	# project ledger path -> the cut-off last line the last read of it left out (smk.ledger.database completes or moves it)
_NOTICED = set()	# paths whose cut-off last line was reported in this process


def _active(path):
	"""Only a missing file means a new ledger. The project ledger is appended to in place, so there a cut-off last line is left
	out; other files are replaced whole and keep every byte."""
	try:
		data = state_files._read_bytes(str(path))
	except FileNotFoundError:
		_CUT.pop(str(path), None)
		return b""
	if not (database_for and database_for(path)):
		return data
	whole = _complete(data)
	if whole != data:
		_CUT[str(path)] = data[len(whole):]
	else:
		_CUT.pop(str(path), None)
	return whole


def cut_notice(path):
	"""One notice per process when the last read of PATH left out a cut-off last line."""
	if str(path) in _CUT and str(path) not in _NOTICED:
		_NOTICED.add(str(path))
		print("Ledger: the last line of %s has no line end and is no whole revision (a write in progress, or one cut off by a crash); "
		      "it is left out, and the next write moves it aside." % path, file=sys.stderr)


# Take the snapshot before the next command, so a failed snapshot never leaves
# the caller guessing whether its command has already been committed.
SEGMENT_BYTES = 4 * 1024 * 1024


def _parts(path, *, metrics=None, sealing=False):
	"""Read active first. A concurrent seal can make it overlap the last archive."""
	data = _active(path)
	if metrics is not None:
		metrics["active_bytes"] = len(data) if data or Path(path).is_file() else None
	folder = Path(str(path) + ".history")
	archives = sorted(folder.glob("*.jsonl"))
	end = 0
	for part in archives:
		match = re.fullmatch(r"(\d+)-(\d+)-([0-9a-f]{64})\.jsonl", part.name)
		if not match or int(match[1]) != end + 1 or int(match[2]) <= end:
			raise KitError(f"Broken ledger history at {part}")
		end = int(match[2])
	if data and archives:
		first = _decode(data.split(b"\n", 1)[0])
		if not isinstance(first, dict) or type(first.get("n")) is not int:
			raise KitError("Invalid active ledger sequence")
		if first["n"] <= end:
			# An interrupted seal or a reader racing one. Never silently skip
			# different values with the same sequence.
			overlap = next((p for p in archives if int(p.name.split("-")[0]) == first["n"]), None)
			sealed = _verified(overlap) if overlap else None
			if sealing and overlap == archives[-1] and sealed == data:
				# Resume an interrupted seal under the writer lock. Replay the tail exactly once.
				return archives[:-1], data
			if sealing or not sealed or not sealed.startswith(data):
				raise KitError("Active ledger conflicts with sealed history")
			data = b""
	return archives, data


def _verified(part):
	"""Verify a sealed segment on recovery or historical access."""
	data = state_files._read_bytes(str(part))
	if sha256(data).hexdigest() != part.stem.split("-")[-1]:
		raise KitError(f"Damaged ledger history at {part}")
	return data


class _Values(MutableMapping):
	"""Resolve older turns from their original revisions only when a view requests them."""

	def __init__(self, archives, doc, state, past=None):
		"""Load checkpoint values and index unresolved historical values by archive and revision.
		PAST (sidecar path, snapshot digest) names the file that holds all unresolved values at once."""
		self.values_by_key = doc["values"]
		self.state = state
		self.missing = {}
		self.past = past
		self.lock = threading.RLock()	# one state can be shared by the threads of a process
		for key in doc["past"]:
			n = doc["versions"][key]
			part = next(p for p in archives if int(p.name.split("-")[1]) >= n)
			self.missing[key] = (part, n)

	def __getitem__(self, key):
		"""Retrieve a value, loading the sidecar of old turns or else its verified archive when necessary."""
		with self.lock:
			if key in self.missing and self.past:
				for ref, value in _read_past(*self.past, self.missing).items():
					self._resolve(ref, value)
				self.past = None
			if key in self.missing:
				part, _ = self.missing[key]
				for line in _verified(part).splitlines():
					row = _decode(line)
					for ref, value in row["put"].items():
						if self.missing.get(ref) == (part, row["n"]):
							self._resolve(ref, value)
				if key in self.missing:
					raise KitError(f"Missing historical turn {key} in {part}")
			return self.values_by_key[key]

	def _resolve(self, key, value):
		"""Apply the same validation on sidecar and segment reads."""
		if isinstance(value, dict) and "schema" in value:
			from smk.ledger import wire
			wire.validate(key, value, self.state.versions[key])
			self.state.stored[key] = value
			value = wire.project(key, value, {})
		self[key] = value

	def __iter__(self):
		"""Iterate over resident and unresolved historical keys."""
		with self.lock:
			return iter([*self.values_by_key, *self.missing])

	def __len__(self):
		"""Count resident and unresolved historical values."""
		return len(self.values_by_key) + len(self.missing)

	def __setitem__(self, key, value):
		"""Store a value and clear any unresolved archive reference for its key."""
		with self.lock:
			self.missing.pop(key, None)
			self.values_by_key[key] = value

	def __delitem__(self, key):
		"""Delete a key from either the archive index or the resident values."""
		if key in self.missing:
			del self.missing[key]
		else:
			del self.values_by_key[key]


def _snapshot(archives, reader=None):
	"""Try snapshots newest first. A snapshot must describe this exact history prefix."""
	for i in reversed(range(len(archives))):
		try:
			raw = state_files._read_bytes(str(archives[i].with_suffix(".snapshot")))
			checksum, payload = raw.split(b"\n", 1)
			if checksum != sha256(payload).hexdigest().encode("ascii"):
				continue
			doc = versions.loads(payload)
			versions.check_version(doc, "v", (2, 3))
			if (doc["n"] != int(archives[i].name.split("-")[1])
			        or doc["history"] != [p.name for p in archives[:i + 1]]
			        or not all(isinstance(doc[k], dict) for k in ("values", "versions", "next_ids"))
			        or not isinstance(doc["past"], list) or doc["values"].keys() | set(doc["past"]) != doc["versions"].keys()
			        or set(doc["next_ids"]) != {"T", "Q", "M"}
			        or not all(type(v) is int and 0 < v <= doc["n"] for v in doc["versions"].values())
			        or not all(type(v) is int and v > 0 for v in doc["next_ids"].values())):
				continue
			state = State()
			state.n, state.versions, state.next_ids = doc["n"], doc["versions"], doc["next_ids"]
			state.hydrate(doc["values"])
			state.values = _Values(archives[:i + 1], doc, state, (archives[i].with_suffix(".past"), sha256(raw).hexdigest())) if doc["past"] else doc["values"]
			if reader is not None and i == len(archives) - 1:
				reader.snapshot = sha256(raw).digest()
			return state, i + 1
		except (OSError, ValueError, TypeError, KeyError):
			continue
	return State(), 0


def _read_past(path, snapshot, missing):
	"""Return the old turns stored beside a snapshot, or {} when the file is absent, damaged, written for another snapshot or
	incomplete. Then the turns are read from their sealed archives as before."""
	try:
		checksum, payload = state_files._read_bytes(str(path)).split(b"\n", 1)
		if checksum != sha256(payload).hexdigest().encode("ascii"):
			return {}
		doc = versions.loads(payload)
		versions.check_version(doc, "v", (2, 3))
		values = doc["values"]
		if (doc["snapshot"] != snapshot or not isinstance(values, dict)
		        or not set(missing) <= values.keys()):
			return {}
		return {key: values[key] for key in missing}
	except (OSError, ValueError, TypeError, KeyError):
		return {}


def _restore(archives, data, metrics=None, *, reader=None):
	"""Only replay segments after the last verified snapshot and the active tail."""
	state, start = _snapshot(archives, reader)
	if metrics is not None:
		metrics.update(snapshot_n=state.n, snapshot=archives[start - 1].with_suffix(".snapshot") if start else None)
	for part in archives[start:]:
		replay(_verified(part).splitlines(), state, metrics=metrics)
		if state.n != int(part.name.split("-")[1]):
			raise KitError(f"Incomplete ledger history at {part}")
	return replay(data.splitlines(), state, metrics=metrics)


def advanced(state, lines, past):
	"""STATE plus the later revisions LINES, as a new State with the PAST keys (old question turns) last; None when a revision
	changes an old turn that STATE holds: a full restore numbers the order anew."""
	new = State()
	new.n, new.values, new.versions, new.next_ids = state.n, dict(state.values), dict(state.versions), dict(state.next_ids)
	new.stored = dict(state.stored)
	last = {k: new.values.pop(k) for k in past if k in new.values}
	for line in lines:
		row = _decode(line)
		if any(re.fullmatch(r"Q\d+/\d+", k) and k in state.values for k in row["put"]):
			return None
		new.apply(row)
	new.values.update(last)
	return new


class _Own(MutableMapping):
	"""The values of a shared state for one writer: each value is copied when it is first read, so changes stay private."""

	def __init__(self, values):
		"""Take over the keys and their order; the values stay shared until they are read."""
		self.rows, self.shared = dict(values), set(values)

	def __getitem__(self, key):
		"""The writer's own copy of a value."""
		if key in self.shared:
			self.rows[key] = marshal.loads(marshal.dumps(self.rows[key]))	# plain JSON values: far cheaper than deepcopy
			self.shared.discard(key)
		return self.rows[key]

	def __contains__(self, key):
		"""Look up a key without copying its value."""
		return key in self.rows

	def __iter__(self):
		"""Iterate over the keys in the order of the shared state."""
		return iter(self.rows)

	def __len__(self):
		"""Count the values."""
		return len(self.rows)

	def __setitem__(self, key, value):
		"""Store a value of the writer."""
		self.shared.discard(key)
		self.rows[key] = value

	def __delitem__(self, key):
		"""Drop a value from this state only."""
		del self.rows[key]
		self.shared.discard(key)


def _private(state):
	"""A state the caller may change, without reading the ledger again."""
	own = State()
	own.n, own.values, own.versions, own.next_ids = state.n, _Own(state.values), dict(state.versions), dict(state.next_ids)
	own.stored = dict(state.stored)
	return own


_SHARED = {}	# path -> (inputs, state): the last shared restore of this process
_INPUTS = weakref.WeakKeyDictionary()	# state -> (history names, active bytes) it was restored from


def _snapshot_bytes(archives):
	"""Return the digest of the newest snapshot file (b"" without sealed history), or None when it cannot be read."""
	if not archives:
		return b""
	try:
		return sha256(state_files._read_bytes(str(archives[-1].with_suffix(".snapshot")))).digest()
	except OSError:
		return None


def load(path, *, metrics=None, fresh=False):
	"""Load current values without reading sealed history during normal startup.

	Readers in one process share a restore while the history names, the active bytes and the newest snapshot are unchanged, and
	must not modify it. FRESH returns a private restore: writers under the ledger lock use it for the state they hand on. From a
	database it is a copy of the shared restore when this process already holds one, else a restore of its own."""
	db, where = _database(path) if metrics is None else (None, None)
	if db:
		kept = not fresh or where in db._SHARED	# without a kept state a copy costs more than the restore
		state = db.load(path, where, cache=db._SHARED if kept else None)
		if state is not None:
			cut_notice(path)
			return _private(state) if fresh and kept else state
	archives, data = _parts(path, metrics=metrics)
	cut_notice(path)
	names = tuple(p.name for p in archives)
	snapshot = None if fresh or metrics is not None else _snapshot_bytes(archives)
	if snapshot is None:
		state = _restore(archives, data, metrics=metrics)
	else:
		inputs = (names, data, snapshot)
		hit = _SHARED.get(str(path))
		if hit and hit[0] == inputs:
			return hit[1]
		state = _restore(archives, data)
		_SHARED[str(path)] = (inputs, state)
	_INPUTS[state] = (names, data)
	return state


class _Read:
	"""One command's last restore. Recheck every input, including any lazy historical turns."""

	def __init__(self):
		"""Start without a reusable revision."""
		self.key = None

	def load(self, path):
		"""Reuse only identical bytes and the newest verified snapshot. Always redo recovery."""
		db, where = _database(path)
		if db:
			state = db.load(path, where, cache=self.__dict__.setdefault("db_cache", {}))
			if state is not None:
				self.key = self.snapshot = None	# no fact-cache key: those keys describe file inputs
				self.state, self.past = state, ()
				cut_notice(path)
				return state
		archives, data = _parts(path)
		cut_notice(path)
		key = (path, archives, data)
		if self.key == key and (not archives or self._same_snapshot(archives[-1])):
			for part in self.past:
				_verified(part)
			return self.state
		self.key = self.snapshot = None
		self.state = _restore(archives, data, reader=self)
		_INPUTS[self.state] = (tuple(p.name for p in archives), data)
		if not archives or self.snapshot is not None:
			self.key = key
			values = self.state.values
			self.past = {part for part, _ in values.missing.values()} if isinstance(values, _Values) else ()
		return self.state

	def _same_snapshot(self, part):
		"""An unavailable snapshot requires the normal fallback through sealed history."""
		try:
			return sha256(state_files._read_bytes(str(part.with_suffix(".snapshot")))).digest() == self.snapshot
		except OSError:
			return False


def parts(path):
	"""(sealed history files in order, bytes of the active file not in them), as `history` reads them."""
	return _parts(path)


def holds_request(data, rid):
	"""True when a whole revision among the lines DATA carries the request id RID; a cut-off line saved nothing."""
	for line in _complete(data).split(b"\n"):
		if rid.encode("ascii") in line:
			try:
				if json.loads(line).get("req") == rid:
					return True
			except (ValueError, AttributeError):
				pass
	return False


def request_sealed(path, rid, after):
	"""True when a sealed history file of PATH with revisions past AFTER carries the request id RID."""
	return any(holds_request(_verified(part), rid) for part in _parts(path)[0] if int(part.name.split("-")[1]) > after)


def rows_of(part):
	"""The revisions of one sealed history file, verified."""
	for line in _verified(part).splitlines():
		yield _decode(line)


def history(path, key=None, at=None, holding=None, after=0):
	"""Yield past revisions, optionally restricted to one record and sequence, or to those AFTER a sequence; with HOLDING only those whose
	line has these bytes."""
	archives, data = _parts(path)
	for part in [*archives, None]:
		if part and (after or at is not None):
			first, last, _ = part.stem.split("-")
			if int(last) <= after or at is not None and not int(first) <= at <= int(last):
				continue
		for line in (_verified(part) if part else data).splitlines():
			if holding is not None and holding not in line:
				continue
			row = _decode(line)
			if row["n"] > after and (at is None or at == row["n"]) and (key is None or key in row["put"]):
				yield row


def _seal(path, archives, data, state):
	"""Publish immutable history, then its verified snapshot, then clear the active file."""
	folder = Path(str(path) + ".history")
	first = _decode(data.split(b"\n", 1)[0])["n"]
	part = folder / f"{first:020d}-{state.n:020d}-{sha256(data).hexdigest()}.jsonl"
	if not part.exists():	# A previous seal may have published this immutable segment.
		state_files.write_file(str(part), data)
	if _verified(part) != data:
		raise KitError(f"Cannot verify sealed history at {part}")
	parts = archives + [part]
	values, past = {}, []
	for key in state.values:
		turn = re.fullmatch(r"(Q\d+)/(\d+)", key)
		if turn and int(turn[2]) < state.values.get(turn[1], {}).get("last", 0) - 1:
			past.append(key)
		else:
			values[key] = state.raw(key)
	version = 3 if state.stored else 2
	payload = encode(dict(v=version, n=state.n, history=[p.name for p in parts], values=values, past=past,
	                      versions=state.versions, next_ids=state.next_ids))
	checksum = sha256(payload).hexdigest().encode("ascii")
	state_files.write_file(str(part.with_suffix(".snapshot")), checksum + b"\n" + payload)
	if past:	# the old turns in one file, so a restore needs no sealed history for them
		side = encode(dict(v=version, snapshot=sha256(checksum + b"\n" + payload).hexdigest(), values={key: state.raw(key) for key in past}))
		state_files.write_file(str(part.with_suffix(".past")), sha256(side).hexdigest().encode("ascii") + b"\n" + side)
	check, count = _snapshot(parts)
	if count != len(parts) or check.values != state.values or vars(check) != vars(state):
		raise KitError(f"Cannot verify snapshot for {part}")
	state_files.write_file(str(path), b"")


def create_snapshot(path):
	"""Seal a nonempty active file under the caller's ledger lock without adding a revision."""
	db, where = _database(path)
	if db:
		return db.create_snapshot(path, where)
	archives, data = _parts(path, sealing=True)
	if not data:
		return False
	_seal(path, archives, data, _restore(archives, data))
	return True


def publish(path, row=None, *, base=None, **fields):
	"""Under the caller's lock, validate the next sequence and replace the active file.

	BASE is the caller's restore taken under the same lock. When the files still hold its exact inputs and no seal is due, only
	its sequence number is needed and the restore is not repeated; BASE itself is never changed."""
	db, where = _database(path)
	if db:
		save = lambda: db.publish(path, where, row, **fields)
		return with_copies(path, where, (row or fields)["put"], save) if with_copies else save()
	archives, data = _parts(path)
	if base is not None and len(data) < SEGMENT_BYTES and _INPUTS.get(base) == (tuple(p.name for p in archives), data):
		state = State()
		state.n = base.n
		state.stored = dict(base.stored)
		state.values = dict(base.values)
		state.versions = dict(base.versions)
	else:
		state = _restore(archives, data)
	if row is None:
		row = entry(state, **fields)
	if row.get("v") == 2 and state.stored or "gap" in state.values:
		raise KitError("Cannot append to a newer or incomplete ledger")
	if len(data) >= SEGMENT_BYTES:
		_private(state).apply(row)
		_seal(path, archives, data, state)
		data = b""
	state.apply(row)
	separator = b"\n" if data and not data.endswith(b"\n") else b""
	state_files.write_file(str(path), data + separator + encode(row))
	return row


def append(path, **fields):
	"""Append a checked command under the caller's lock."""
	return publish(path, **fields)

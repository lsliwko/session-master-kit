"""Ordered ledger revisions. All writers run inside the project ledger lock."""
from collections.abc import MutableMapping
from hashlib import sha256
import json
from pathlib import Path
import re

from smk.base import platform_compat
from smk.base.errors import KitError

state_files = platform_compat.state_files()


def encode(row):
	"""The wire representation is also used to stage and verify upgrades."""
	return (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def entry(state, *, by, project, ts, op, put, **metadata):
	"""Build one revision from the complete values produced by a checked command."""
	return dict(v=2, n=state.n + 1, by=by, project=project, ts=ts, op=op, put=put, **metadata)


class State:
	"""Latest values and their revision numbers. Command semantics belong to writers."""

	def __init__(self):
		"""Initialize an empty ledger state with the first available IDs."""
		self.n = 0
		self.values = {}
		self.versions = {}
		self.next_ids = dict(T=1, Q=1, M=1)

	def apply(self, row):
		"""Require contiguous history. A skipped record could silently change a decision."""
		if (not isinstance(row, dict) or row.get("v") != 2 or type(row.get("n")) is not int or row["n"] != self.n + 1
		        or not all(isinstance(row.get(k), str) and row[k] for k in ("ts", "by", "project", "op"))
		        or not isinstance(row.get("put"), dict) or not row["put"]
		        or not all(isinstance(key, str) and key for key in row["put"])):
			raise KitError(f"Invalid ledger revision. Expected v2 sequence {self.n + 1}.")
		for key, value in row["put"].items():
			number = re.fullmatch(r"([TQM])(\d+)", key)
			if number:
				kind = number[1]
				self.next_ids[kind] = max(self.next_ids[kind], int(number[2]) + 1)
			elif key in ("next/T", "next/Q", "next/M"):
				if type(value) is not int or value < 1:
					raise KitError(f"Invalid ID watermark at revision {row['n']}")
				self.next_ids[key[-1]] = max(self.next_ids[key[-1]], value)
			self.versions[key] = row["n"]
		self.values.update(row["put"])
		self.n = row["n"]


def _decode(line):
	"""Accept parsed rows for conversion and bytes or text for on-disk replay."""
	try:
		return json.loads(line) if isinstance(line, (str, bytes)) else line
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


def _active(path):
	"""Only a missing file means a new ledger."""
	try:
		return state_files._read_bytes(str(path))
	except FileNotFoundError:
		return b""


# Take the snapshot before the next command, so a failed snapshot never leaves
# the caller guessing whether its command has already been committed.
SEGMENT_BYTES = 4 * 1024 * 1024


def _parts(path, *, metrics=None):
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
			if not overlap or not _verified(overlap).startswith(data):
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

	def __init__(self, archives, doc):
		"""Load checkpoint values and index unresolved historical values by archive and revision."""
		self.values_by_key = doc["values"]
		self.missing = {}
		for key in doc["past"]:
			n = doc["versions"][key]
			part = next(p for p in archives if int(p.name.split("-")[1]) >= n)
			self.missing[key] = (part, n)

	def __getitem__(self, key):
		"""Retrieve a value, loading its verified archive when necessary."""
		if key in self.missing:
			part, _ = self.missing[key]
			for line in _verified(part).splitlines():
				row = _decode(line)
				for ref, value in row["put"].items():
					if self.missing.get(ref) == (part, row["n"]):
						self[ref] = value
			if key in self.missing:
				raise KitError(f"Missing historical turn {key} in {part}")
		return self.values_by_key[key]

	def __iter__(self):
		"""Iterate over resident and unresolved historical keys."""
		return iter([*self.values_by_key, *self.missing])

	def __len__(self):
		"""Count resident and unresolved historical values."""
		return len(self.values_by_key) + len(self.missing)

	def __setitem__(self, key, value):
		"""Store a value and clear any unresolved archive reference for its key."""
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
			doc = json.loads(payload)
			if (doc["v"] != 2 or doc["n"] != int(archives[i].name.split("-")[1])
			        or doc["history"] != [p.name for p in archives[:i + 1]]
			        or not all(isinstance(doc[k], dict) for k in ("values", "versions", "next_ids"))
			        or not isinstance(doc["past"], list) or doc["values"].keys() | set(doc["past"]) != doc["versions"].keys()
			        or set(doc["next_ids"]) != {"T", "Q", "M"}
			        or not all(type(v) is int and 0 < v <= doc["n"] for v in doc["versions"].values())
			        or not all(type(v) is int and v > 0 for v in doc["next_ids"].values())):
				continue
			state = State()
			state.n, state.versions, state.next_ids = doc["n"], doc["versions"], doc["next_ids"]
			state.values = _Values(archives[:i + 1], doc) if doc["past"] else doc["values"]
			if reader is not None and i == len(archives) - 1:
				reader.snapshot = raw
			return state, i + 1
		except (OSError, ValueError, TypeError, KeyError):
			continue
	return State(), 0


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


def load(path, *, metrics=None):
	"""Load current values without reading sealed history during normal startup."""
	return _restore(*_parts(path, metrics=metrics), metrics=metrics)


class _Read:
	"""One command's last restore. Recheck every input, including any lazy historical turns."""

	def __init__(self):
		"""Start without a reusable revision."""
		self.key = None

	def load(self, path):
		"""Reuse only identical bytes and the newest verified snapshot. Always redo recovery."""
		archives, data = _parts(path)
		key = (path, archives, data)
		if self.key == key and (not archives or self._same_snapshot(archives[-1])):
			for part in self.past:
				_verified(part)
			return self.state
		self.key = self.snapshot = None
		self.state = _restore(archives, data, reader=self)
		if not archives or self.snapshot is not None:
			self.key = key
			values = self.state.values
			self.past = {part for part, _ in values.missing.values()} if isinstance(values, _Values) else ()
		return self.state

	def _same_snapshot(self, part):
		"""An unavailable snapshot requires the normal fallback through sealed history."""
		try:
			return state_files._read_bytes(str(part.with_suffix(".snapshot"))) == self.snapshot
		except OSError:
			return False


def history(path, key=None, at=None):
	"""Yield past revisions, optionally restricted to one record and sequence."""
	archives, data = _parts(path)
	for part in [*archives, None]:
		if part and at is not None:
			first, last, _ = part.stem.split("-")
			if not int(first) <= at <= int(last):
				continue
		for line in (_verified(part) if part else data).splitlines():
			row = _decode(line)
			if (at is None or at == row["n"]) and (key is None or key in row["put"]):
				yield row


def _seal(path, archives, data, state):
	"""Publish immutable history, then its verified snapshot, then clear the active file."""
	folder = Path(str(path) + ".history")
	first = _decode(data.split(b"\n", 1)[0])["n"]
	part = folder / f"{first:020d}-{state.n:020d}-{sha256(data).hexdigest()}.jsonl"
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
			values[key] = state.values[key]
	payload = encode(dict(v=2, n=state.n, history=[p.name for p in parts], values=values, past=past,
	                      versions=state.versions, next_ids=state.next_ids))
	checksum = sha256(payload).hexdigest().encode("ascii")
	state_files.write_file(str(part.with_suffix(".snapshot")), checksum + b"\n" + payload)
	check, count = _snapshot(parts)
	if count != len(parts) or vars(check) != vars(state):
		raise KitError(f"Cannot verify snapshot for {part}")
	state_files.write_file(str(path), b"")


def publish(path, row=None, **fields):
	"""Under the caller's lock, validate the next sequence and replace the active file."""
	archives, data = _parts(path)
	state = _restore(archives, data)
	if row is None:
		row = entry(state, **fields)
	if len(data) >= SEGMENT_BYTES:
		_seal(path, archives, data, state)
		data = b""
	state.apply(row)
	separator = b"\n" if data and not data.endswith(b"\n") else b""
	state_files.write_file(str(path), data + separator + encode(row))
	return row


def append(path, **fields):
	"""Append a checked command under the caller's lock."""
	return publish(path, **fields)

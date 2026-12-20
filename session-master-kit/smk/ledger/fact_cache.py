"""Short-lived dashboard cache of verified ledger facts shared with answer writers."""
from contextlib import closing, contextmanager, ExitStack, suppress
from contextvars import ContextVar
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import shutil
import sqlite3
import threading
from weakref import finalize

from smk.base import platform_compat
from smk.base.errors import KitError
from smk.ledger import records, revisions
from smk.project import folders


current = ContextVar("question_fact_cache", default=None)
DATABASE_NAME = "shared_objects_cache.sqlite"


@contextmanager
def using(cache):
	"""Limit reuse to the question request or its one-shot writer."""
	token = current.set(cache)
	try:
		yield
	finally:
		current.reset(token)


def _ram_directory():
	"""Prefer an existing shared memory filesystem. Never create or mount one."""
	with suppress(OSError, ValueError):
		with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
			for line in mounts:
				info, _, fs = line.partition(" - ")
				if info.split()[4:5] == ["/dev/shm"] and fs.startswith(("tmpfs ", "ramfs ")):
					return Path("/dev/shm")
	return None


def _key(path, archives, data, snapshot=None):
	"""Identify the exact inputs, including any lazily loaded historical turns."""
	digest = sha256(os.fsencode(os.path.abspath(path)))
	digest.update(sha256(data).digest())
	if archives:
		try:
			for part in archives:
				revisions._verified(part)
				digest.update(part.name.encode())
			if snapshot is None:
				snapshot = revisions.state_files._read_bytes(str(archives[-1].with_suffix(".snapshot")))
		except (OSError, KitError):
			return None
		digest.update(sha256(snapshot).digest())
	return digest.digest()


class Cache:
	"""One replaceable projection per dashboard. Children only read via a private descriptor."""

	def __init__(self, descriptor=None, *, project=None):
		"""Create a dashboard cache or attach a read-only client using its descriptor."""
		self._lock = threading.Lock()
		self._project = project
		self._cleanup = ExitStack()
		finalize(self, self._cleanup.close)
		self._closed = False
		self._reader = descriptor is not None
		self.path = Path(descriptor[0]) if descriptor else None
		self._secret = bytes.fromhex(descriptor[1]) if descriptor else os.urandom(32)

	def descriptor(self):
		"""Send the path and integrity key only over the writer's private stdin."""
		path = self.path
		return (str(path), self._secret.hex()) if path else None

	def database_path(self):
		"""Let the dashboard inspect its empty cache before the first question read."""
		if self._reader or self._closed:
			return None
		if self.path is None:
			self._save(None, None)
		return self.path

	def get(self, key):
		"""Locked, missing, corrupt, or out-of-date entries are ordinary cache misses."""
		path = self.path
		if key is None or path is None:
			return None
		try:
			with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
				row = db.execute("SELECT tag, data FROM facts WHERE source=?", (key,)).fetchone()
			if row and isinstance(row[0], bytes) and isinstance(row[1], bytes):
				if hmac.compare_digest(row[0], hmac.digest(self._secret, key + row[1], "sha256")):
					return json.loads(row[1])
		except (OSError, sqlite3.Error, ValueError, RecursionError, MemoryError):
			pass
		return None

	def _write(self, path, key, data, tag):
		"""A single row bounds the cache across edits. Each operation owns its connection."""
		with closing(sqlite3.connect(path, timeout=0)) as db, db:
			db.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, source BLOB, data BLOB, tag BLOB)")
			if key is not None:
				db.execute("INSERT OR REPLACE INTO facts VALUES(1, ?, ?, ?)", (key, data, tag))

	def _save(self, key, rows):
		"""Never queue dashboard requests behind cache maintenance."""
		if self._reader or not self._lock.acquire(False):
			return
		try:
			if self._closed:
				return
			if key is None:
				if self.path:
					return
				data = tag = None
			else:
				data = revisions.encode(rows)
				tag = hmac.digest(self._secret, key + data, "sha256")
			if self.path:
				try:
					self._write(self.path, key, data, tag)
					return
				except (OSError, sqlite3.Error) as exc:
					# A reader still holds the previous revision. Leave its file in place.
					if isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc).lower() or "busy" in str(exc).lower()):
						return
					self._discard()
					bases = (None,)
			else:
				ram = _ram_directory()
				bases = (ram, None) if ram else (None,)
			for base in bases:
				try:
					folder = Path(folders.temp_folder(self._project or folders.find_project(), "ledger", dir=base)).absolute()
					self._cleanup.callback(shutil.rmtree, folder, ignore_errors=True)
					# Maintenance must leave an idle dashboard's cache alone even when SQLite is closed.
					guard = self._cleanup.enter_context((folder / "cache.lock").open("xb"))
					if not platform_compat.lock_try(guard):
						self._discard()
						continue
					path = folder / DATABASE_NAME
					self._write(path, key, data, tag)
					self.path = path
					return
				except (OSError, sqlite3.Error):
					self._discard()
		except (TypeError, ValueError, RecursionError, MemoryError, OverflowError):
			pass
		finally:
			self._lock.release()

	def events(self, path):
		"""On a miss derive facts from the same inputs. Recovery states stay uncached."""
		archives, data = revisions._parts(path)
		key = _key(path, archives, data)
		rows = self.get(key)
		if rows is not None:
			return rows
		reader = revisions._Read()
		rows = records.active(reader.load(path))
		if key is not None and reader.key and key == _key(*reader.key, reader.snapshot):
			self._save(key, rows)
		return rows

	def writer_events(self, reader):
		"""The writer may reuse facts only after independently restoring the same state."""
		if reader.key:
			return self.get(_key(*reader.key, reader.snapshot))
		return None

	def _discard(self):
		"""Release only the private directory owned by the dashboard."""
		self.path = None
		with suppress(OSError):
			self._cleanup.close()

	def close(self):
		"""Prevent late requests from recreating the cache during shutdown."""
		with self._lock:
			self._closed = True
			self._discard()

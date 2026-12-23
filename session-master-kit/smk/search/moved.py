"""An index never answers for a folder it was not built from, and a folder that cannot be read never empties one.

Used by code_search and doc_search: require_readable() before every scan, rebuild() before a full scan and before a query."""
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from smk.base.errors import KitError
from smk.base import platform_compat as PC


def require_readable(root):
	"""Refuse to scan a folder that is missing or cannot be read: the scan would find nothing and drop every indexed file."""
	try:
		os.listdir(root)
		os.stat(os.path.join(root, "."))  # listing alone does not show that the files can be opened
	except OSError as e:
		raise KitError("project folder missing or unreadable, index kept: %s (%s)" % (root, e.strerror), code=2)


def stored(db):
	"""The meta table of the database DB, read without writing; {} when there is none."""
	if not os.path.isfile(db):
		return {}
	for mode in ("mode=ro", "immutable=1"):
		try:
			with closing(sqlite3.connect(Path(os.path.abspath(db)).as_uri() + "?" + mode, uri=True, timeout=5)) as c:
				return dict(c.execute("select k, v from meta"))
		except sqlite3.OperationalError:
			continue
		except sqlite3.Error:
			break
	return {}


def other_folder(meta, root):
	"""The folder the index was built from when that is not ROOT, else None."""
	had = meta.get("root")
	if had and os.path.normcase(os.path.realpath(had)) != os.path.normcase(os.path.realpath(root)):
		return had
	return None


def note(db, root):
	"""What `index-watch.py status` says about the folder of the index DB; "" when there is nothing to say."""
	meta = stored(db)
	had = other_folder(meta, root)
	if had:
		return "built from another folder (%s), not rebuilt yet: queries do not answer from it" % had
	if meta.get("moved_at"):
		return "rebuilt for this folder %s (was %s)" % (meta["moved_at"], meta.get("moved_from"))
	return ""


def rebuild(projects, current, db, build, refusal=None):
	"""Replace the index DB of a project whose key now points to another folder; returns False when there is nothing to do.

	PROJECTS is the registry this process started with, CURRENT() reads it again. BUILD(path) indexes the folder into the new
	database PATH. Until the new content is in place, and whenever it may not be built (REFUSAL), this raises: no old lines."""
	if not projects:
		return False
	key = projects.current()
	root = projects.folder(key)
	had = other_folder(stored(db), root)
	if not had:
		return False
	why = "the index %s was built from %s, project %s is now %s; nothing is answered from it" % (db, had, key, root)
	now = current()
	if not refusal and (not now or now.rows.get(key, {}).get("folder") != root):
		refusal = "the project configuration changed, restart this process"
	# a copy of a home that runs with the original's index folder must not replace the original's index
	if not refusal and key == "home" and os.path.isfile(os.path.join(had, "session-master-kit", "master.py")) \
			and all(other_folder({"root": had}, row["folder"]) for row in projects.rows.values()):
		refusal = "that folder is still a home of its own and not a registered project"
	if refusal:
		raise KitError("%s (%s; `index --project %s --force-root` replaces it)" % (why, refusal, key), code=2)
	try:
		with PC.state_files().locked(db, wait=0):
			if other_folder(stored(db), root):  # another process may have finished it
				_replace(db, had, build)
	except PC.state_files().LockTimeout:
		raise KitError("the index of project %s is being rebuilt for the new folder; nothing is answered until it is done, try again" % key, code=2)
	except (OSError, sqlite3.Error) as e:
		raise KitError("%s (rebuild failed: %s)" % (why, e), code=2)
	return True


def _remove(db):
	"""Delete the database DB with its side files."""
	for suffix in ("", "-wal", "-shm", "-journal"):
		if os.path.exists(db + suffix):
			os.remove(db + suffix)


def _replace(db, had, build):
	"""Build beside DB, then copy over it in one SQLite transaction (safe with open connections, unlike a file rename)."""
	new = db + ".new"
	_remove(new)  # a killed rebuild
	try:
		build(new)
		with closing(sqlite3.connect(new)) as src:
			src.executemany("insert or replace into meta values(?, ?)", [("moved_from", had), ("moved_at", time.strftime("%Y-%m-%d %H:%M"))])
			src.commit()
			with closing(sqlite3.connect(db, timeout=30)) as dst:
				src.backup(dst)
	finally:
		_remove(new)

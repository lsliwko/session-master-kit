"""A ledger database that another connection keeps locked: a transaction that rolls back, and a write refused in one line."""
from contextlib import contextmanager
import os
import sqlite3
from types import SimpleNamespace

from smk.base.errors import KitError


def is_busy(ex):
	"""True for a database that another connection kept locked for the whole busy timeout."""
	return (getattr(ex, "sqlite_errorcode", None) or 0) & 255 == sqlite3.SQLITE_BUSY


@contextmanager
def transaction(con):
	"""BEGIN IMMEDIATE ... COMMIT; any error, also of the COMMIT, rolls back."""
	con.execute("BEGIN IMMEDIATE")
	try:
		yield con
		con.execute("COMMIT")
	except BaseException:
		if con.in_transaction:
			con.execute("ROLLBACK")
		raise


@contextmanager
def refusal(path, db, seconds, outcome="nothing was saved, run the command again"):
	"""Around one write of the ledger PATH, under the ledger lock: a database DB that stayed busy for SECONDS becomes a KitError.
	OUTCOME ends the message. A caller that appends a line sets `size`, the length of PATH before it; PATH is then cut back to it."""
	write = SimpleNamespace(size=None)
	try:
		yield write
	except sqlite3.OperationalError as ex:
		if not is_busy(ex):
			raise
		if write.size is not None:
			try:
				os.truncate(path, write.size)
			except OSError as failed:
				raise KitError("Ledger database: %s stayed busy and %s could not be cut back (%s): the change is in that file and "
				               "the next write takes it into the database; do not repeat the command." % (db, path, failed)) from ex
		raise KitError("Ledger database: %s stayed busy for %g s; %s." % (db, seconds, outcome)) from ex

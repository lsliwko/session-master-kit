"""Recorded SQLite connections with a planted failure: does a failed open close what it opened?"""
import contextlib
import sqlite3
from unittest import mock


@contextlib.contextmanager
def recorded(fail_at=None, error=None):
	"""Inside the block every sqlite3 connection is kept in the yielded list; statement number FAIL_AT (from 0, over all of them) raises ERROR."""
	opened, statements, real = [], [], sqlite3.connect

	class Recorded(sqlite3.Connection):
		"""A connection that counts its statements."""
		def execute(self, *args):
			"""Count, then fail or run."""
			self._count()
			return super().execute(*args)

		def executescript(self, script):
			"""Count, then fail or run."""
			self._count()
			return super().executescript(script)

		def _count(self):
			statements.append(self)
			if len(statements) - 1 == fail_at:
				raise error

	def connect(*args, **options):
		"""sqlite3.connect with the recording class."""
		opened.append(real(*args, factory=Recorded, **options))
		return opened[-1]

	with mock.patch.object(sqlite3, "connect", connect):
		yield opened, statements


def is_open(con):
	"""Whether CON still takes commands."""
	try:
		con.cursor().close()
	except sqlite3.ProgrammingError:
		return False
	return True


def check_open(case, connect, count):
	"""CONNECT() runs COUNT statements and returns an open connection; a failure in any of them, Ctrl-C too, closes it and comes out unchanged."""
	with recorded() as (opened, statements):
		con = connect()
	case.assertEqual((len(opened), len(statements), is_open(con)), (1, count, True))
	con.close()
	for error in (sqlite3.DatabaseError("planted"), KeyboardInterrupt()):
		for fail_at in range(count):
			with case.subTest(error=type(error).__name__, statement=fail_at), recorded(fail_at, error) as (opened, _):
				with case.assertRaises(type(error)) as raised:
					connect()
				case.assertIs(raised.exception, error)
				case.assertEqual([is_open(c) for c in opened], [False])

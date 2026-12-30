"""Command table, dispatch and the commands that combine several areas (level 10)."""
from contextlib import contextmanager

from smk.base.errors import KitError


@contextmanager
def command_errors():
	"""Render a library refusal at a command boundary, preserving its exit status."""
	try:
		yield
	except KitError as ex:
		import sys
		if str(ex):
			print(ex, file=sys.stderr)
		sys.exit(ex.code)

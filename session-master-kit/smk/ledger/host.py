"""The names the ledger reads from the layers above it (project record, locks, inbox, plugin events, optional file modules).

The entry file `ledger.py` registers one resolver; the ledger asks for a name when it needs it, so the package imports nothing from a higher layer."""

from contextlib import contextmanager
from contextvars import ContextVar

_read_scope = ContextVar("ledger_read_scope", default={})
_resolver = None
_loader = None
provider_usable = check_message = message_reminders = read_registry = None


def register(resolver, usable=None, check=None, reminders=None, registry=None):
	"""Register master name lookup and callbacks for quota checks, agent messages and registry reads."""
	global _resolver, provider_usable, check_message, message_reminders, read_registry
	_resolver = resolver
	provider_usable, check_message, message_reminders = usable, check, reminders
	read_registry = registry


@contextmanager
def read_scope(**values):
	"""Resolve project-specific replay inputs for this request without changing the host of concurrent readers."""
	token = _read_scope.set(values)
	try:
		yield
	finally:
		_read_scope.reset(token)


def up(name):
	"""The current value of the master name NAME."""
	scope = _read_scope.get()
	if name in scope:
		return scope[name]
	if _resolver is None:
		raise RuntimeError("the ledger has no host: load it through ledger.py")
	return _resolver(name)


def get(name, default=None):
	"""The value of the master name NAME, DEFAULT when master has no such name."""
	try:
		return up(name)
	except AttributeError:
		return default


def has(name):
	"""True when master has the name NAME."""
	try:
		up(name)
	except AttributeError:
		return False
	return True


def progress_plugin():
	"""Return the enabled progress implementation selected by the host, if available."""
	return next((r["task_progress"] for r in get("load_plugins", list)()
	             if r.get("state") == "loaded" and "task_progress" in r), None)


def submod(name):
	"""The file module NAME of the kit folder (question_pictures, agent_messages, ...), loaded on first use."""
	return up("_submod")(name)


def set_loader(loader):
	"""Set LOADER, a function that imports the module `smk.ledger.NAME` of this copy of the package and returns it."""
	global _loader
	_loader = loader


class _Lazy:
	"""Stands for the module NAME of the package; the module is loaded when the first attribute is read."""

	def __init__(self, name):
		"""Remember NAME."""
		self._name = name

	def __getattr__(self, attr):
		"""Load the module and return its attribute ATTR."""
		mod = _loader(self._name) if _loader is not None else __import__("smk.ledger." + self._name, fromlist=["x"])
		return getattr(mod, attr)


def lazy(name):
	"""The module NAME of the package, loaded on first use (a command that never needs it does not read the file)."""
	return _Lazy(name)

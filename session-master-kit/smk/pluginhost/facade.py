"""Facade of the module `master`: answers every name that master.py had before its code moved into modules, for reads, assignments, patches and
deletions alike. The owner of a name is listed in names.py; the value is never copied, so a replaced name reaches every user."""
import importlib
import sys
import types
import weakref

from smk.base import flat
from smk.pluginhost import names

_MODS = weakref.WeakKeyDictionary()  # facade -> {module name: module}: a master keeps the modules it imported, whatever a master loaded later puts into sys.modules
_MODS_NONE = {}
_SERVICE = ("smk.session.", "smk.agents.", "smk.pluginhost.", "smk.hooks.", "smk.cli.")


def owner(name):
	"""(module, attribute) that holds the master name NAME, or None."""
	mod = names.OWNER.get(name)
	return (mod, names.RENAMED.get(name, name)) if mod else None


def lazy_module(name):
	"""The file module (ledger, reporting, installer, ...) that exports NAME lazily, or None."""
	return names.SUBMOD_EXPORTS.get(name) or names.LAZY_FUNCS.get(name)


def _mods(facade):
	"""The module cache of FACADE (a Facade or None for the PEP 562 fallback of an entry file)."""
	return _MODS.setdefault(facade, {}) if facade is not None else _MODS_NONE


def _mod(facade, name):
	"""The module NAME as this facade first imported it."""
	cache = _mods(facade)
	mod = cache.get(name)
	if mod is None:
		mod = cache[name] = importlib.import_module(name)
	return mod


def module(name, facade=None):
	"""The module NAME as the master FACADE imported it (a master that is not known falls back to the plain import)."""
	return _mod(facade, name) if facade is not None else importlib.import_module(name)


def resolve(name, facade=None):
	"""The current value of the master name NAME; AttributeError when master has no such name."""
	own = owner(name)
	if own:
		return getattr(_mod(facade, own[0]), own[1])
	if name in names.STDLIB:
		return importlib.import_module(name)
	if name == "open":
		from smk.base import platform_compat
		return platform_compat.text_open
	if name == "_submod":
		return flat.submod
	if name == "_SUBMODS":
		return flat.MODS
	mod = lazy_module(name)
	if mod:
		return getattr(flat.submod(mod), name)
	raise AttributeError("module 'master' has no attribute %r" % name)


def _service_modules(name):
	"""The loaded service modules that have a variable NAME of their own (the standard modules and `open` are copied into each of them)."""
	return [m for k, m in list(sys.modules.items()) if k.startswith(_SERVICE) and m is not None and name in vars(m)]


class Facade(types.ModuleType):
	"""A module object that stands for master.py: the names of the moved code are read from and written to their owner modules."""

	def __getattr__(self, name):
		"""Called for a name that is not in the module itself."""
		return resolve(name, self)

	def __setattr__(self, name, value):
		"""Assign in the owner module, so that every user of the name sees the value."""
		own = owner(name)
		if own:
			setattr(_mod(self, own[0]), own[1], value)
			return
		mod = lazy_module(name)
		if mod:
			setattr(flat.submod(mod), name, value)
			return
		if name in names.STDLIB or name == "open":
			for m in _service_modules(name):
				setattr(m, name, value)
		super().__setattr__(name, value)

	def __delattr__(self, name):
		"""Delete in the owner module (mock.patch.object deletes first and sets the old value when the name is missing)."""
		own = owner(name)
		if own:
			delattr(_mod(self, own[0]), own[1])
			return
		mod = lazy_module(name)
		if mod:
			delattr(flat.submod(mod), name)
			return
		if name in names.STDLIB or name == "open":
			for m in _service_modules(name):
				delattr(m, name)
		super().__delattr__(name)

	def __dir__(self):
		"""Every name of master: its own, the owned names, the lazy exports and the standard modules."""
		owned = {n for n in names.OWNER if hasattr(_mod(self, names.OWNER[n]), names.RENAMED.get(n, n))}
		return sorted(set(vars(self)) | owned | set(names.SUBMOD_EXPORTS) | set(names.LAZY_FUNCS) | set(names.STDLIB) | {"open"})


def import_all(facade=None):
	"""Import every module that owns a master name now (a master loaded later in the same process replaces the modules in sys.modules; this one keeps its own)."""
	for mod in sorted(set(names.OWNER.values())):
		_mod(facade, mod)


def attach_facade(module, eager=True):
	"""Make MODULE (the module object of master.py, however it was loaded) a Facade and the `M` of the file modules. EAGER imports all owner modules at once,
	which keeps several masters in one process apart; the entry file of a running program leaves them to be imported on first use."""
	module.__class__ = Facade
	flat.MASTER = module
	if eager:
		import_all(module)
	return module


def stand_in():
	"""A facade module that is not master.py itself, for file modules that run before a loader attached the facade."""
	return Facade("master")

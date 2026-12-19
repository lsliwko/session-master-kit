"""Old module names of the dashboard files: a read or write of a name on the old module goes to the module of the package that owns it."""
import importlib
import sys
import types

from smk.dashboard import names

_LEGACY = {}	# old file -> its forwarding module, for names that stand for a whole old file (`_metrics`, `_view`)
_FILE_NAMES = {"_metrics": "dashboard_metrics.py", "_view": "dashboard_render.py"}


def _module(name):
	"""The module of the package called NAME (loaded on first use)."""
	return importlib.import_module("smk.dashboard." + name)


class Forwarding(types.ModuleType):
	"""The module object of an old dashboard file: its names are read from and written to their owner modules."""

	def _owner(self, name):
		"""The module of the package that owns NAME of this old file, or None."""
		if name in names.SHARED:
			return "shared"
		return names.owner_of(self._smk_file, name)

	def _holders(self, name):
		"""The loaded modules of the package that read the standard module NAME as a global, when the old file imported it."""
		if name not in names.IMPORTED.get(self._smk_file, "").split():
			return []
		return [m for m in map(_module, names.modules(self._smk_file)) if name in vars(m)]

	def __getattr__(self, name):
		"""Called for a name that is not in the module itself."""
		if name.startswith("_smk_"):
			raise AttributeError(name)
		if name == "D" and self._smk_file == "dashboard_api_v2.py":
			return legacy("dashboard.py")	# the old api module read the dashboard globals through D
		if name == "bind":
			return bind	# the package imports its own modules; the names a caller supplies replace the owners' names
		if name in _FILE_NAMES and self._smk_file == "dashboard.py":
			return legacy(_FILE_NAMES[name])
		own = self._owner(name)
		if own:
			return getattr(_module(own), name)
		for mod in self._holders(name):
			return getattr(mod, name)
		raise AttributeError("module %r has no attribute %r" % (self.__name__, name))

	def __setattr__(self, name, value):
		"""Assign in the owner module, so that every user of the name sees the value."""
		if name == "D" and self._smk_file == "dashboard_api_v2.py":
			bind(vars(value) if hasattr(value, "__dict__") else dict(value))	# the old api module took the dashboard's names from D
			return
		own = None if name.startswith("_smk_") else self._owner(name)
		if own:
			setattr(_module(own), name, value)
			return
		holders = [] if name.startswith("_smk_") else self._holders(name)
		for mod in holders:
			setattr(mod, name, value)
		if not holders:
			super().__setattr__(name, value)

	def __delattr__(self, name):
		"""Delete in the owner module (mock.patch.object deletes first and sets the old value when the name is missing)."""
		if name == "D" and self._smk_file == "dashboard_api_v2.py":
			return	# the names a caller bound stay until the next bind
		own = self._owner(name)
		if own:
			delattr(_module(own), name)
			return
		holders = self._holders(name)
		for mod in holders:
			delattr(mod, name)
		if not holders:
			super().__delattr__(name)

	def __dir__(self):
		"""The own names and every owned name."""
		return sorted(set(vars(self)) | set(names.all_names(self._smk_file)))


def bind(dashboard_globals):
	"""Old `bind` of the api module: every name of the dict that the dashboard owns is set in its owner module when it differs."""
	for key, value in dict(dashboard_globals).items():
		if key.startswith("__"):
			continue
		own = "shared" if key in names.SHARED else names.owner_of("dashboard.py", key)
		# Reading an unbound shared name would build the context before the caller's value is set.
		if own and (own == "shared" or getattr(_module(own), key, None) is not value):
			setattr(_module(own), key, value)


def attach(module, file):
	"""Make MODULE (the module object of the old file FILE) forward the names that moved into the package."""
	module.__class__ = Forwarding
	module.__dict__["_smk_file"] = file
	return module


def getter(file):
	"""A module-level `__getattr__` for the old file FILE (reads work on any module object, also one a loader did not register)."""
	probe = Forwarding("probe")
	probe.__dict__["_smk_file"] = file

	def module_getattr(name):
		"""Resolve a legacy attribute through the forwarding module."""
		return Forwarding.__getattr__(probe, name)
	return module_getattr


def legacy(file):
	"""A forwarding module that stands for the old file FILE as a whole."""
	if file not in _LEGACY:
		_LEGACY[file] = attach(types.ModuleType(file[:-3]), file)
	return _LEGACY[file]


def reset():
	"""Forget the modules of the package, so that the next import builds a fresh project context (a file loaded again starts new state).
	Context names that a caller had set (a test's stand-in master) are kept."""
	old = sys.modules.get("smk.dashboard.shared")
	keep = old.set_by_caller() if old is not None and hasattr(old, "set_by_caller") else {}
	for key in [k for k in sys.modules if k.startswith("smk.dashboard.") and k != "smk.dashboard.forward"]:
		del sys.modules[key]
	pkg = sys.modules.get("smk.dashboard")
	for key, value in list(vars(pkg).items()) if pkg else ():
		if isinstance(value, types.ModuleType) and key != "forward" and value.__name__.startswith("smk.dashboard."):
			delattr(pkg, key)
	_LEGACY.clear()
	if keep:
		shared = _module("shared")
		for key, value in keep.items():
			setattr(shared, key, value)


def main(argv=None):
	"""Command line entry point of dashboard.py."""
	return importlib.import_module("smk.dashboard.server").main(argv)

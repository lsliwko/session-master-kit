"""Compatibility for path-loaded provider entries, old adapters and additional kit folders."""
import builtins
import importlib
import os
import sys
import types

from .view import KIT_DIR, _PACKAGE, loader


def extension(path, name):
	"""Skip the extra compile and execution of an unchanged starter. Any edit takes the full legacy path."""
	try:
		with open(path, "rb") as stream:
			source = stream.read()
	except FileNotFoundError:
		return False
	starter = ('"""Compatibility import for smk.providers.%s."""\n'
	           'from smk.providers.compat import forward as _forward\n\n'
	           '_forward(globals(), "%s")\n') % (name, name)
	return source.replace(b"\r\n", b"\n") != starter.encode("utf-8")


def legacy_base(module, base):
	"""Only the extension being executed sees its kit's provider_base. Never change process imports."""
	original = builtins.__import__

	def legacy_import(name, globals=None, locals=None, fromlist=(), level=0):
		"""Resolve legacy absolute imports against the base of this installation."""
		if not level and name == "provider_base":
			return base
		return original(name, globals, locals, fromlist, level)

	module.__builtins__ = dict(vars(builtins), __import__=legacy_import)


def adapter(package, name):
	"""Import a registered adapter relative to the package of its kit."""
	return importlib.import_module("." + name, package)


class Entry(types.ModuleType):
	"""A path loader may retain its own module object. Direct all edits to the actual module."""

	def __dir__(self):
		"""Keep the registry entry's original name list for introspection."""
		return self.__dir_names__() if hasattr(self, "__dir_names__") else dir(self.__target__)

	@property
	def __dict__(self):
		"""Let patchers find and restore local names instead of deleting them as inherited attributes."""
		return vars(self.__target__)

	def __setattr__(self, name, value):
		if name.startswith("__"):
			super().__setattr__(name, value)
		else:
			setattr(self.__target__, name, value)

	def __delattr__(self, name):
		if name.startswith("__"):
			super().__delattr__(name)
		else:
			delattr(self.__target__, name)


def _entry(namespace, target):
	"""Use the same live attributes for path loaders with and without a sys.modules entry."""
	def attach_facade(module):
		"""The path loader provides the module when it has finished execution."""
		module.__class__ = Entry

	if namespace.get("__spec__") is None:	# runpy.run_path returns a copy of the original globals
		namespace.update((key, value) for key, value in vars(target).items() if not key.startswith("__"))
		return None
	namespace.update(__target__=target, __getattr__=lambda name: getattr(target, name), attach_facade=attach_facade)
	key = namespace["__name__"]
	module = sys.modules.get(key)
	if module is not None and vars(module) is namespace:
		attach_facade(module)
		return module


def forward(namespace, name):
	"""A starter executed by the registry can have local extensions after the import."""
	package = namespace.get("__legacy_package__")
	if package:
		real = adapter(package, name)
		namespace.update((k, v) for k, v in vars(real).items() if not k.startswith("__"))
		namespace["__adapter__"] = real
		return
	kit = os.path.dirname(os.path.dirname(os.path.abspath(namespace["__file__"])))
	if kit == KIT_DIR:
		package = __package__
		# A registry still running from before the update already owns a base class.
		base = sys.modules.get("smk_provider_base:" + kit)
		if base is not None:
			sys.modules.setdefault(package + ".base", base)
	else:
		package = loader().providers(kit).__target__.__name__
	real = adapter(package, name)
	if _entry(namespace, real) is not None:
		sys.modules[namespace["__name__"]] = real


def export(namespace):
	"""Expose the historical registry interface and alias imports of its adapters."""
	def names():
		"""The old entry exposes the registry API without the package's child modules."""
		children = {n for n, value in vars(_PACKAGE).items() if isinstance(value, types.ModuleType)
		            and value.__name__.startswith(_PACKAGE.__name__ + ".")}
		return sorted(set(namespace) | (set(dir(_PACKAGE)) - children))

	namespace["__dir__"] = namespace["__dir_names__"] = names
	namespace["__all__"] = [n for n in names() if not n.startswith("_") and n not in _PACKAGE._LAZY]
	if _entry(namespace, _PACKAGE) is not None and namespace["__name__"] == "providers":
		for name in ("base", *_PACKAGE.PROVIDER_INSTANCES):
			mod = sys.modules.get(_PACKAGE.__name__ + "." + name)
			if mod is not None:
				sys.modules[namespace["__name__"] + "." + name] = mod

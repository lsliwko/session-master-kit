"""Load a moved module for an old file name, with the same binding rules as kit_loader.load and master._submod."""
import importlib
import os
import sys


class _Namespace:
	"""A loader may execute a file without registering its module. Keep assignments and injected names in that file's globals."""

	def __init__(self, namespace):
		"""Expose the supplied globals as attributes without copying them."""
		self.__dict__ = namespace


def load(namespace, target):
	"""Re-export the package module on import. A private load by path gets its own instance, including the caller's M."""
	# A starter supplying its own kit directory keeps its original module identity and file path.
	# This also keeps patches on a module registered by a plugin under its plain file name.
	keep_path = "_KIT" in namespace
	name = namespace["__name__"]
	module = sys.modules.get(name)
	if module is None or vars(module) is not namespace:
		module = _Namespace(namespace)
	elif not keep_path and name == os.path.splitext(os.path.basename(namespace["__file__"]))[0] and "M" not in namespace:
		real = importlib.import_module(target)
		namespace.update({k: v for k, v in vars(real).items() if not k.startswith("__")})
		sys.modules[name] = real
		return
	path = os.path.join(os.path.dirname(os.path.abspath(namespace["__file__"])), *target.split(".")) + ".py"
	spec = sys.modules["smk_kit_loader"].spec(name, path)
	if not keep_path:
		namespace["__file__"] = path
	spec.loader.exec_module(module)

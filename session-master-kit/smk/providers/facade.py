"""Module class of providers/__init__.py: a name assigned to or deleted from the registry module also reaches the modules of this package that hold it,
so a patch on the registry is seen by every function that uses the name."""
import types

from smk.providers.view import loaded


def _holders(name):
	"""Yield the loaded modules of this package that have a module-level NAME."""
	for mod in loaded():
		if name in vars(mod):
			yield mod


class Registry(types.ModuleType):
	"""The module providers/__init__.py: assignments and deletions go to the owner modules as well."""

	def __setattr__(self, name, value):
		"""Assign NAME here and in every module that holds it."""
		for mod in list(_holders(name)):
			setattr(mod, name, value)
		super().__setattr__(name, value)

	def __delattr__(self, name):
		"""Delete NAME here and in every module that holds it."""
		for mod in list(_holders(name)):
			delattr(mod, name)
		super().__delattr__(name)


def attach(module):
	"""Make MODULE (the module object of providers/__init__.py) a Registry."""
	if type(module) is types.ModuleType:
		module.__class__ = Registry

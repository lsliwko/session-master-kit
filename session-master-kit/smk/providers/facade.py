"""Assignments and deletions on the registry reach every helper that uses the name."""
import types

from .view import loaded


def _holders(name):
	"""Yield the loaded modules of this package that have a module-level NAME."""
	for mod in loaded():
		if name in vars(mod):
			yield mod


class Registry(types.ModuleType):
	"""Assignments and deletions on smk.providers reach the modules that use the name."""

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
	"""Make the package a Registry."""
	if type(module) is types.ModuleType:
		module.__class__ = Registry

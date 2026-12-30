"""The view of the provider registry that provider files and plugins reach as `self.P`, and the kit folder and loader of the process."""
import os
import sys

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))	# the kit folder that holds this package
_PACKAGE = sys.modules[__name__.rpartition(".")[0]]	# this copy of the package: a second kit folder in the process has its own
MODULES = ("registry", "files", "detection", "environment", "models", "protocol", "discovery", "transcripts", "limits")	# the modules of this package, lowest first


def loader():
	"""Return the installed loader, or the local one for a regular package import."""
	if "smk_kit_loader" in sys.modules:
		return sys.modules["smk_kit_loader"]
	import kit_loader
	return kit_loader


def loaded():
	"""The loaded modules of this copy of the package, lowest first."""
	out = []
	for key in MODULES:
		mod = vars(_PACKAGE).get(key) or sys.modules.get(_PACKAGE.__name__ + "." + key)	# a module still running has no attribute on the package yet
		if mod is not None:
			out.append(mod)
	return out


class View(object):
	"""Live view of the names of this package: the current value of a name is read at every access, so a patch stays visible."""

	def __getattr__(self, name):
		"""Return the module-level name NAME of the first module of the package that has it."""
		for mod in loaded():
			if name in vars(mod):
				return vars(mod)[name]
		raise AttributeError(name)

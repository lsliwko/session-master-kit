"""Module class for a thin hook script that is loaded in a process (tests, tools): the names of the hook code stay assignable and patchable on
the script's module (the script answers reads by its module-level __getattr__), as before the code moved to smk/hooks."""
import json
import os
import sys
import types


class Forward(types.ModuleType):
	"""Module of a hook script: an assignment or deletion also reaches the module of the hook code."""

	def __setattr__(self, name, value):
		"""Assign NAME in the hook code (and here when the script holds the name itself)."""
		impl = self.__dict__.get("_impl")
		if impl is not None and name != "_impl" and not name.startswith("__"):
			setattr(impl, name, value)
		super().__setattr__(name, value)

	def __delattr__(self, name):
		"""Delete NAME from the hook code and from the script."""
		impl = self.__dict__.get("_impl")
		if impl is not None and hasattr(impl, name):
			delattr(impl, name)
		if name in self.__dict__:
			super().__delattr__(name)

	def __dir__(self):
		"""The names of the script and of the hook code."""
		return sorted(set(self.__dict__) | set(dir(self.__dict__["_impl"])))


def adopt(module, impl):
	"""Make MODULE (the module object of a hook script) forward to IMPL (the module of its code)."""
	module.__dict__["_impl"] = impl
	module.__class__ = Forward


LOG_LIMIT = 65536


def fail_open(where):
	"""Record the current failure without payload data or a lock wait. Always allow the hook to continue."""
	try:
		from smk import project
		from smk.base import platform_compat as PC, timefmt
		path = os.path.join(project.current.state, "hook-errors.log")
		kind = type(sys.exc_info()[1]).__name__
		line = " ".join(("%s %s %s" % (timefmt.format_utc(), where, kind)).split())[:300]
		data = (line + "\n").encode("utf-8")
		with PC.state_files().locked(path, 0):
			with open(path, "ab") as f:
				if f.tell() + len(data) > LOG_LIMIT:
					f.truncate(0)
				f.write(data)
	except Exception:
		pass
	return 0


def run(function):
	"""Run a hook. Invalid host input is a no-op, internal errors leave a diagnostic."""
	try:
		return function() or 0
	except json.JSONDecodeError:
		return 0
	except Exception:
		return fail_open(getattr(function, "__module__", "") + "." + getattr(function, "__name__", type(function).__name__))

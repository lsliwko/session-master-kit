"""Compatibility import for smk.providers.base."""
import sys

if "smk" not in sys.modules:	# a script loading this file first by path under -I
	import importlib.util
	import os
	_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "__init__.py")
	_spec = importlib.util.spec_from_file_location("_provider_entry", _path)
	_prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	try:
		_spec.loader.exec_module(importlib.util.module_from_spec(_spec))
	finally:
		sys.dont_write_bytecode = _prev

from smk.providers.compat import forward as _forward

_forward(globals(), "base")

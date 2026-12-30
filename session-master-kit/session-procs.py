#!/usr/bin/env python3
"""Compatibility entry for smk.cli.session_procs."""
import importlib.util
import os
import sys


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
_KIT = os.path.dirname(os.path.abspath(__file__))

HERE = _KIT
_spec = _KL.spec("master", os.path.join(HERE, "master.py"))
M = importlib.util.module_from_spec(_spec)
_prev_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_spec.loader.exec_module(M)
M.attach_facade(M)
sys.dont_write_bytecode = _prev_bytecode

exec(_KL.code(os.path.join(_KIT, "smk", "cli", "session_procs.py")))

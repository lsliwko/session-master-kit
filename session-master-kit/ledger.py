#!/usr/bin/env python3
"""Old module name of the ledger for plugins and `_submod("ledger")`: the code lives in the package smk.ledger; every name is exported unchanged."""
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
_KL.install()
_KIT = os.path.dirname(os.path.abspath(__file__))
exec(_KL.code(os.path.join(_KIT, "smk", "ledger", "legacy.py")))

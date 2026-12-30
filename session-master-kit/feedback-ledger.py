#!/usr/bin/env python3
"""Compatibility entry for smk.upkeep.feedback_ledger."""
import os
import sys

try:
	sys.stdout.reconfigure(encoding="utf-8", errors="replace")	# cp1252 consoles
except Exception:
	pass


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
_SCRIPT = os.path.abspath(__file__)
_KIT = os.path.dirname(_SCRIPT)
exec(_KL.code(os.path.join(_KIT, "smk", "upkeep", "feedback_ledger.py")))

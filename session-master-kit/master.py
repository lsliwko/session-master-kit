#!/usr/bin/env python3
"""Provider-neutral master session lock for supported AI coding assistants in one project (help: master.py --help; the command table: smk/cli/table.py)."""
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
if __name__ == "__main__" and sys.argv[1:2] == ["gate"]:
	from smk.gate import shield
	shield.raise_shield(_KL)	# before any other module: another person reads what this process prints
if __name__ == "__main__":
	import gc
	gc.set_threshold(50000)  # one command makes few reference cycles; the default threshold collects again and again while the ledger loads
if __name__ == "__main__" and sys.argv[1:2] in (["t-release"], ["hook-status"]):
	_KL.CACHE_WRITES = False  # Dry runs and rejected selections leave a cold cache untouched.
_KIT = os.path.dirname(os.path.abspath(__file__))
exec(_KL.code(os.path.join(_KIT, "smk", "cli", "master_entry.py")))

#!/usr/bin/env python3
"""Compatibility entry for smk.install.install_check."""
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
if __name__ == "__main__":
	import runpy
	_kit_loader()	# Python 3.12+ gate
	runpy.run_path(os.path.join(os.path.dirname(__file__), "smk", "install", "install_check.py"), run_name="__main__")
else:
	_kit_loader().install()
	from smk.base.entry import load as _load_entry
	_load_entry(globals(), "smk.install.install_check")

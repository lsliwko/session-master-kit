#!/usr/bin/env python3
"""Entry for smk.session.shared_queue (one heavy job at a time on a shared machine, with a visible waiting list)."""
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
from smk.base.entry import load as _load_entry  # noqa: E402
from smk.cli import command_errors  # noqa: E402
with command_errors():
	_load_entry(globals(), "smk.session.shared_queue")
if __name__ == "__main__":
	sys.exit(main())  # noqa: F821  (loaded above)

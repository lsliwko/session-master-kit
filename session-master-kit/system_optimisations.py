"""Compatibility entry for smk.upkeep.system_optimisations."""
import os as _os
import sys as _sys

_KIT = _os.path.dirname(_os.path.abspath(__file__))
_KL = _sys.modules.get("smk_kit_loader")
if _KL is None:
	_KL = type(_sys)("smk_kit_loader")
	_KL.__file__ = _os.path.join(_KIT, "kit_loader.py")
	with open(_KL.__file__, encoding="utf-8") as _f:
		exec(compile(_f.read(), _KL.__file__, "exec"), _KL.__dict__)
	_sys.modules["smk_kit_loader"] = _KL
_KL.install()
from smk.base.entry import load as _load_entry  # noqa: E402
_load_entry(globals(), "smk.upkeep.system_optimisations")

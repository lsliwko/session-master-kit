"""Old place of the dashboard value formatting: the code is in smk/dashboard/render.py; reads and writes of its names go there."""
import os
import sys

_KIT = os.path.dirname(os.path.abspath(__file__))
_KL = sys.modules.get("smk_kit_loader")
if _KL is None or getattr(_KL, "KIT_DIR", _KIT) != _KIT:	# the compiled-code loader of this folder, run once per process; it makes `import smk` work
	_KL = type(sys)("smk_kit_loader")
	_KL.__file__ = os.path.join(_KIT, "kit_loader.py")
	with open(_KL.__file__, encoding="utf-8") as _f:
		exec(compile(_f.read(), _KL.__file__, "exec"), _KL.__dict__)
	sys.modules["smk_kit_loader"] = _KL
_KL.install()
_KL.claim("smk.dashboard")
from smk.dashboard import forward  # noqa: E402

__getattr__ = forward.getter('dashboard_render.py')


def attach_facade(module, eager=True):
	"""Called by the loaders of the kit with the module object: names that moved into smk/dashboard are then also assignable here."""
	return forward.attach(module, 'dashboard_render.py')


_me = sys.modules.get(__name__)
if _me is not None and vars(_me) is globals():
	attach_facade(_me)

"""Old place of the dashboard index requests: the code is in smk/dashboard/index.py. Also the worker of the search MCP server (`python dashboard_index.py KIND OP`)."""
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
from smk.dashboard.index import MAX_LIMIT, MAX_PICK, MAX_QUERY_LENGTH, MAX_SOURCE_LINES, QUERY_OPS, SCRIPTS, query_options, run  # noqa: E402,F401

__getattr__ = forward.getter('dashboard_index.py')


def attach_facade(module, eager=True):
	"""Called by the loaders of the kit with the module object: names that moved into smk/dashboard are then also assignable here."""
	return forward.attach(module, 'dashboard_index.py')


_me = sys.modules.get(__name__)
if _me is not None and vars(_me) is globals():
	attach_facade(_me)


if __name__ == "__main__":
	print(__import__("json").dumps(run(sys.argv[1], sys.argv[2], __import__("json").load(sys.stdin), resolve_project="--resolve-project" in sys.argv[3:])))

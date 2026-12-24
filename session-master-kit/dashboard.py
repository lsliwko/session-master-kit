#!/usr/bin/env python3
"""Zero-dependency local usage & orchestration dashboard for session-master-kit.

Usage:
  python3 -I session-master-kit/dashboard.py [--port N]             # run live HTTP dashboard (auto-refresh 5.00 s)
  python3 -I session-master-kit/dashboard.py --json                 # print live JSON snapshot to stdout
  python3 -I session-master-kit/dashboard.py --self-test            # provider self-test: one line per provider in use, exit 1 on a gap
"""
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
import subprocess  # noqa: E402,F401  (names that older callers read from this module)
import time  # noqa: E402,F401
from smk.dashboard import forward  # noqa: E402

forward.reset()	# a file executed again starts with a fresh project context

__getattr__ = forward.getter('dashboard.py')


def attach_facade(module, eager=True):
	"""Called by the loaders of the kit with the module object: names that moved into smk/dashboard are then also assignable here."""
	return forward.attach(module, 'dashboard.py')


_me = sys.modules.get(__name__)
if _me is not None and vars(_me) is globals():
	attach_facade(_me)


if __name__ == "__main__":
	from smk.cli import command_errors
	if "--generation" in sys.argv:	# a server started for a record: one without a guard gets one
		from smk.session import server_guard
		_env = {k: v for k, v in os.environ.items() if k != "SESSION_MASTER_REPLACEMENT_READY"}
		_state = _KL.kit_state(_KIT)
		server_guard.adopt(os.path.join(_KIT, "kit_cli.py"), [sys.executable, "-I", os.path.join(_KIT, "dashboard.py")], _state,
		                   os.path.dirname(_KIT), _env, os.path.join(_state, "dashboard-auto.log"))
	with command_errors():
		code = forward.main()
		if not code and "--generation" in sys.argv:	# a normal end (page, Ctrl-C, replaced): its guard does not start it again
			from smk.session import server_guard
			server_guard.ended(_KL.kit_state(_KIT))
		sys.exit(code)

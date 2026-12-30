#!/usr/bin/env python3
"""Compatibility entry for smk.hooks.hook_client."""
import os
import sys
import time

T0 = time.monotonic()
BUDGET = float(os.environ.get("SMK_HOOK_BUDGET") or 5.0)	# seconds of the whole call (hook.sh: 1 after a curl timeout); hosts stop a hook at 8 s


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


KIT = os.path.dirname(os.path.abspath(__file__))
SAFETY = ("hook", "write-gate", "codex-patch")	# as smk/session/hook_calls.py, which a broken kit may not load


def _load_client():
	"""Load the client in this script so a patched transport is visible to main()."""
	path = os.path.join(KIT, "smk", "hooks", "hook_client.py")
	if __name__ == "__main__" and len(sys.argv) == 4:
		exec(_kit_loader().code(path), globals())
	else:
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), globals())


if __name__ == "__main__":
	_name = sys.argv[1] if len(sys.argv) > 1 else ""
	try:
		_load_client()
		code = main(sys.argv[1:])
	except BaseException as ex:	# the error goes to the hook log; only a safety check that could not run refuses the call
		if isinstance(ex, SystemExit) and _name not in SAFETY:
			raise
		code = 2 if _name in SAFETY else 0
		try:
			from smk.hooks import served
			state = os.environ.get("SESSION_MASTER_DIR") or _kit_loader().kit_state(KIT)	# no smk.session.home here: it may be what failed
			try:
				from smk.session import home
				state = home.STATE
			except Exception:
				pass
			log(state, "client-error", "%s: %s: %s" % (_name, type(ex).__name__, ex))
			# a guard keeps its check: its script runs here with the input (not a second time after it ran out of time)
			if _name in served.GUARDS and INPUT and type(ex).__name__ != "TimeoutExpired":
				code, _out, _err = _run_local(_name, INPUT[0])
				sys.stdout.buffer.write(_out)
				sys.stderr.buffer.write(_err)
		except Exception:
			pass
	if _name in SAFETY and code not in (0, 2):
		sys.stderr.write("BLOCKED: the safety check '%s' could not run (exit code %s). Try again; if it stays, report it to the master.\n" % (_name, code))
		code = 2
	sys.exit(code)
else:
	_load_client()

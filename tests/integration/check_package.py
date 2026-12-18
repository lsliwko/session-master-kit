#!/usr/bin/env python3
"""Packaged install: the wheel contains every kit file and its console commands work in a fresh environment (offline)."""
import os
import shutil
import sys
from itlib import Skip, ROOT, run, tkit, wrap

PROBE = "import sys,pip,setuptools;sys.exit(tuple(map(int,setuptools.__version__.split('.')[:2]))<(70,1))"


def _c_wheel():
	"""tests/integration/wheel.py passes on the first installed Python that has pip and setuptools 70.1 or newer."""
	for name in [sys.executable] + ["python3.%d" % minor for minor in range(14, 7, -1)]:
		exe = shutil.which(name)
		if exe and run([exe, "-I", "-c", PROBE])[0] == 0:
			rc, out = run([exe, "-I", os.path.join(ROOT, "tests", "integration", "wheel.py")], timeout=170)
			assert rc == 0, out[-600:]
			return "wheel built, installed and started with " + exe
	raise Skip("no Python with pip and setuptools 70.1 or newer")


def installed_commands():
	"""Exercise the installed ledger commands with no external programs on PATH."""
	smoke = tkit.load_path("smoke_install", os.path.join(ROOT, "tests", "smoke", "test_install.py"))
	smoke.Install.check_install(("q-list", "t-list"))
	return "installed q-list, t-list and version"


CHECKS = [("installed_commands", wrap(installed_commands)), ("package_wheel", wrap(_c_wheel))]

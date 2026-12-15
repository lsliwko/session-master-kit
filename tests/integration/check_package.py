#!/usr/bin/env python3
"""Packaged install: the wheel contains every kit file and its console commands work in a fresh environment (offline)."""
import os
import shutil
import sys
from itlib import Skip, ROOT, run, wrap

PROBE = "import sys,pip,setuptools;sys.exit(tuple(map(int,setuptools.__version__.split('.')[:2]))<(70,1))"


def _c_wheel():
	"""tests/test-setup-cli.py --wheel passes on the first installed Python that has pip and setuptools 70.1 or newer."""
	for name in [sys.executable] + ["python3.%d" % minor for minor in range(14, 7, -1)]:
		exe = shutil.which(name)
		if exe and run([exe, "-I", "-c", PROBE])[0] == 0:
			rc, out = run([exe, "-I", os.path.join(ROOT, "tests", "test-setup-cli.py"), "--wheel"], timeout=170)
			assert rc == 0, out[-600:]
			return "wheel built, installed and started with " + exe
	raise Skip("no Python with pip and setuptools 70.1 or newer")


CHECKS = [("package_wheel", wrap(_c_wheel))]

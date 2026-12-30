#!/usr/bin/env python3
"""benchmark/live_ab.py change-tax check (any OS, stdlib only, no model calls): a correct TAX_RATE of 0.25 passes
whatever its spelling (trailing comment, 0.250, annotation), and a wrong value still fails.
Usage: python3 test-kit-live-ab-tax.py KIT_PROJECT_ROOT"""
import os
import runpy
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
lab = runpy.run_path(os.path.join(SRC, "benchmark", "live_ab.py"))

CASES = [
	("TAX_RATE = 0.25", True),
	("TAX_RATE = 0.25  # was 0.20", True),
	("TAX_RATE = 0.250", True),
	("TAX_RATE: float = 0.25", True),
	("TAX_RATE = 0.20", False),
	("TAX_RATE = 0.30  # 0.25", False),
]

for line, expected in CASES:
	with tempfile.TemporaryDirectory() as project:
		lab["build_fixture"](project)
		path = os.path.join(project, "shop", "catalog.py")
		with open(path, encoding="utf-8") as f:
			text = f.read()
		assert "TAX_RATE = 0.20\n" in text
		with open(path, "w", encoding="utf-8") as f:
			f.write(text.replace("TAX_RATE = 0.20\n", line + "\n", 1))
		got = lab["check_tax"](project, "")
		ok(got is expected, "check_tax for %r is %s" % (line, expected), "got %r" % (got,))

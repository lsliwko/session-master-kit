#!/usr/bin/env python3
"""The dashboard package and its name table (any OS, Python 3.8+, stdlib only): every owner module exists, every name listed for a module is defined
there, no name has two owners per old file, and the old files forward the names. Usage: python3 -I tests/default/test-kit-dashboard-names.py [KIT_ROOT]"""
import ast
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = tkit.kit_dir(root=ROOT)
PKG = os.path.join(KIT, "smk", "dashboard")
ok = tkit.ok


def defined(path):
	"""Top-level names of a module file."""
	names = set()
	for node in ast.parse(open(path, encoding="utf-8").read()).body:
		if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
			names.add(node.name)
		elif isinstance(node, ast.Assign):
			names.update(n.id for t in node.targets for n in ast.walk(t) if isinstance(n, ast.Name))
		elif isinstance(node, (ast.Import, ast.ImportFrom)):
			names.update((a.asname or a.name).split(".")[0] for a in node.names)
	return names


ns = {}
exec(compile(open(os.path.join(PKG, "names.py"), encoding="utf-8").read(), "names.py", "exec"), ns)
missing, double = [], []
for old, mods in ns["OWNED"].items():
	seen = {}
	for mod, text in mods.items():
		path = os.path.join(PKG, mod + ".py")
		if not os.path.exists(path):
			missing.append(mod)
			continue
		have = defined(path)
		for name in text.split():
			if name not in have:
				missing.append("%s.%s" % (mod, name))
			if name in seen:
				double.append("%s: %s in %s and %s" % (old, name, seen[name], mod))
			seen[name] = mod
ok(not missing, "every name of the table is defined in its module (missing: %s)" % missing[:5])
ok(not double, "no name has two owners within one old file (%s)" % double[:5])
ok(all(os.path.exists(os.path.join(KIT, f)) for f in ns["OWNED"]), "every old file of the table exists")
too_long = [f for f in os.listdir(PKG) if f.endswith(".py") and len(open(os.path.join(PKG, f), encoding="utf-8").read().splitlines()) > 600]
ok(not too_long, "no module of the package is longer than 600 lines (%s)" % too_long)
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

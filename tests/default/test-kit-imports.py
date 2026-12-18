#!/usr/bin/env python3
"""Import direction of the package smk (any OS, Python 3.8+, stdlib only): every module sits in a layer, an import points to the same package or a
lower layer, no `import *`, no `exec`, no private name across packages, every folder is a package.
Usage: python3 -I tests/default/test-kit-imports.py [KIT_ROOT]"""
import ast
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SMK = os.path.join(tkit.kit_dir(root=ROOT), "smk")
ok = tkit.ok

# Imports must stay in the same package or point to a lower layer.
LEVELS = {"base": 0, "project": 1, "providers": 2, "readers": 2, "ledger": 3, "session": 4, "agents": 5, "copies": 5, "usage": 5, "search": 5,
          "workers": 5, "upkeep": 6, "pluginhost": 6, "hooks": 7, "dashboard": 7, "install": 7, "cli": 7}


def modules():
	"""Yield (dotted name, path, is package) of every Python file below smk."""
	for base, dirs, files in os.walk(SMK):
		dirs[:] = sorted(d for d in dirs if d != "__pycache__")
		for name in sorted(files):
			if name.endswith(".py"):
				rel = os.path.relpath(os.path.join(base, name), os.path.dirname(SMK))[:-3].split(os.sep)
				yield ".".join(rel[:-1] if rel[-1] == "__init__" else rel), os.path.join(base, name), rel[-1] == "__init__"


def imports(name, path, is_package, tree):
	"""Yield (dotted name of an imported smk module, imported names, line) for every import of TREE; relative imports are resolved."""
	package = name if is_package else name.rpartition(".")[0]
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			for alias in node.names:
				if alias.name == "smk" or alias.name.startswith("smk."):
					yield alias.name, [], node.lineno
		elif isinstance(node, ast.ImportFrom):
			if node.level:
				parts = package.split(".")[:len(package.split(".")) - node.level + 1]
				target = ".".join(parts + ([node.module] if node.module else []))
			else:
				target = node.module or ""
			if target == "smk":
				for alias in node.names:
					yield "smk." + alias.name, [alias.name], node.lineno
			elif target.startswith("smk."):
				yield target, [a.name for a in node.names], node.lineno
		elif isinstance(node, ast.Call) and node.args:
			fn = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
			arg = node.args[0]
			if fn in ("import_module", "__import__") and isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("smk."):
				yield arg.value, [], node.lineno


def group(dotted):
	"""Package folder (second part of the dotted name) of a module name, "" for smk itself."""
	parts = dotted.split(".")
	return parts[1] if len(parts) > 1 else ""


def entry_targets():
	"""Resolve legacy file names to their package targets without executing a script."""
	folder = os.path.dirname(SMK)
	targets = {}
	for filename in os.listdir(folder):
		if not filename.endswith(".py"):
			continue
		with open(os.path.join(folder, filename), encoding="utf-8") as f:
			source = f.read()
		match = re.search(r'_load_entry\(globals\(\), "(smk\.\w+\.\w+)"\)', source)
		if match:
			targets[filename[:-3]] = match[1]
		elif "from smk.dashboard import forward" in source:
			targets[filename[:-3]] = "smk.dashboard"
		elif "from smk.ledger import host" in source:
			targets[filename[:-3]] = "smk.ledger"
	return targets


entries = entry_targets()
found, problems = 0, []
for name, path, is_package in modules():
	found += 1
	with open(path, encoding="utf-8") as f:
		text = f.read()
	tree = ast.parse(text, path)
	mine = group(name)
	if mine and mine not in LEVELS:
		problems.append("%s: package folder %s has no layer" % (name, mine))
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("exec", "eval") and mine:
			problems.append("%s:%d %s()" % (name, node.lineno, node.func.id))
		if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
			fn = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
			if fn in ("_submod", "submod"):
				# A named service call through the host may cross packages at its level, but cannot load a higher layer.
				target = entries.get(node.args[0].value)
				if target and LEVELS.get(mine, -1) < LEVELS.get(group(target), 99):
					problems.append("%s:%d loads %s through the host (upward)" % (name, node.lineno, target))
		if mine != "cli" and isinstance(node, ast.Call):
			if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "sys" and node.func.attr == "exit":
				problems.append("%s:%d sys.exit outside the CLI" % (name, node.lineno))
		if mine != "cli" and isinstance(node, ast.Raise):
			exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
			if isinstance(exc, ast.Name) and exc.id == "SystemExit":
				problems.append("%s:%d SystemExit outside the CLI" % (name, node.lineno))
	for target, names, line in imports(name, path, is_package, tree):
		if "*" in names:
			problems.append("%s:%d import *" % (name, line))
		other = group(target)
		if not other or other == mine:
			continue
		if other not in LEVELS:
			problems.append("%s:%d imports %s, which has no layer" % (name, line, target))
		elif LEVELS.get(mine, -1) <= LEVELS[other]:
			problems.append("%s:%d imports %s (upward or sideways)" % (name, line, target))
		for n in names:
			if n.startswith("_"):
				problems.append("%s:%d imports the private name %s from %s" % (name, line, n, target))

ok(found > 50, "the package smk has its modules (%d files)" % found)
ok(not problems, "every import of smk points down or stays in its package; no upward loads, import *, exec, private names or library exits", "; ".join(problems[:10]))
missing = [os.path.relpath(base, SMK) for base, dirs, files in os.walk(SMK) if "__pycache__" not in base and "__init__.py" not in files and any(f.endswith(".py") for f in files)]
ok(not missing, "every folder with Python files in smk/ is a package", ", ".join(missing))

# ---- smk/project: imports only the base layer, names no provider, builds the Project record ----
project_imports, project_provider_uses = {}, []
for name, path, is_package in modules():
	if group(name) == "project":
		with open(path, encoding="utf-8") as f:
			tree = ast.parse(f.read(), path)
		project_imports[name] = {group(t) for t, _n, _l in imports(name, path, is_package, tree)} - {"project", ""}
		for node in ast.walk(tree):
			if isinstance(node, (ast.Import, ast.ImportFrom)) and "provider" in ast.dump(node).lower():
				project_provider_uses.append(name)
			if isinstance(node, ast.Constant) and isinstance(node.value, str) and "providers/__init__" in node.value:
				project_provider_uses.append(name)
ok({"smk.project", "smk.project.folders", "smk.project.config", "smk.project.record", "smk.project.registry"} <= set(project_imports),
   "smk/project has folders, config, record and registry")
ok(all(v <= {"base"} for v in project_imports.values()), "smk/project imports only the base layer", str(project_imports))
ok(not project_provider_uses, "smk/project imports no provider module", str(project_provider_uses))
PROBE = (
	"import sys\n"
	"sys.path.insert(0, sys.argv[1])\n"
	"import kit_loader\n"
	"kit_loader.install()\n"
	"from smk import project\n"
	"assert project.current is None\n"
	"rec = project.build(sys.argv[1])\n"
	"assert project.current is rec\n"
	"print(rec.path, rec.kit_rel, rec.state, sorted(rec.config), rec.registry, rec.name, sep='|')\n"
)
tmp = tkit.temp_dir("kit-project-")
kit = os.path.join(tmp, "proj", "session-master-kit")
tkit.copy_kit(kit, src=tkit.kit_dir(root=ROOT))
tkit.write(os.path.join(kit, "session-master-config.json"), '{state_dir: "st", project_name: "Named",}')
code, out, err = tkit.run_script("-c", PROBE, kit, env=tkit.clean_env(SESSION_MASTER_STATE_ROOT=os.path.join(tmp, "root")), cwd=tmp)
ok(code == 0 and out.strip() == "|".join([os.path.join(tmp, "proj"), "session-master-kit", os.path.join(tmp, "proj", "st"), "['project_name', 'state_dir']", "None", "Named"]),
   "smk.project.build gives the record of an installed kit: project, kit place, state folder, configuration, name", out + err)

# ---- no import cycle among the modules (imports at module level; an import inside a function runs later and is not an edge) ----
files = {name: (path, is_package) for name, path, is_package in modules()}
graph = {}
for name, (path, is_package) in files.items():
	with open(path, encoding="utf-8") as f:
		tree = ast.parse(f.read(), path)
	edges = set()
	for node in tree.body + [n for top in tree.body if isinstance(top, (ast.If, ast.Try)) for n in ast.walk(top) if isinstance(n, (ast.Import, ast.ImportFrom))]:
		if isinstance(node, (ast.Import, ast.ImportFrom)):
			for target, names, _line in imports(name, path, is_package, ast.Module(body=[node], type_ignores=[])):
				subs = [target + "." + n for n in names if target + "." + n in files]
				edges.update(subs)
				if not subs or len(subs) < len(names):	# `from smk.project import folders` needs the module folders, not the code of the package file
					edges.add(target)
	graph[name] = {e for e in edges if e in files and e != name}
order, state, cycle = [], {}, []


def visit(node, trail):
	"""Depth-first search; the first cycle found goes into CYCLE."""
	state[node] = 1
	for nxt in sorted(graph[node]):
		if state.get(nxt) == 1 and not cycle:
			cycle.extend(trail[trail.index(nxt):] + [node, nxt] if nxt in trail else [node, nxt])
		elif nxt not in state:
			visit(nxt, trail + [node])
	state[node] = 2


for node in sorted(graph):
	if node not in state:
		visit(node, [])
ok(not cycle, "the modules of smk import each other without a cycle", " -> ".join(cycle))

# ---- no undefined name: every global name a function reads is defined, imported or built in in its own module (a path that runs rarely would raise NameError) ----
import builtins
import symtable


def undefined(path):
	"""Names that the code of the module file PATH reads as globals although the module neither assigns nor imports them."""
	with open(path, encoding="utf-8") as f:
		top = symtable.symtable(f.read(), path, "exec")
	defined = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()} | set(dir(builtins))
	defined |= {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__builtins__", "__loader__"}
	missing, stack = {}, [top]
	while stack:
		table = stack.pop()
		stack.extend(table.get_children())
		for sym in table.get_symbols():
			name = sym.get_name()
			if sym.is_referenced() and name not in defined and (table is top or sym.is_global() or (not sym.is_local() and not sym.is_free() and not sym.is_parameter())):
				missing.setdefault(name, table.get_name())
	return missing


lost_names = {}
for name, (path, _is_package) in files.items():
	found_missing = undefined(path)
	if found_missing:
		lost_names[name] = sorted(found_missing)
ok(not lost_names, "every global name that a module reads is defined, imported or built in there (open included)", str(lost_names)[:400])

ok(group("smk.base.platform_compat") == "base" and LEVELS["base"] == min(LEVELS.values()), "the layer table starts with base")
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

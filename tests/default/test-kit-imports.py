#!/usr/bin/env python3
"""Import direction of the kit (any OS, Python 3.12+, stdlib only): every module sits in a layer, an import points to the same package or a
lower layer except for listed dependencies, no `import *`, no `exec` outside bootstrap code, no private name across packages, every smk folder is a package.
Usage: python3 -I tests/default/test-kit-imports.py [KIT_ROOT]"""
import ast
import importlib.util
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
LEVELS = {"base": 0, "project": 1, "providers": 2, "readers": 2, "ledger": 3, "session": 4, "copies": 5, "usage": 5, "search": 5,
          "agents": 6, "upkeep": 7, "jobqueue": 7, "pluginhost": 7.5, "gate": 7.5, "install": 8, "hooks": 9, "dashboard": 9, "cli": 10}


def modules():
	"""Yield (dotted name, path, is package) of every Python file in the kit."""
	for base, dirs, files in os.walk(os.path.dirname(SMK)):
		skip = ("__pycache__", "plugins", "briefs", ".state") if base == os.path.dirname(SMK) else ("__pycache__",)
		dirs[:] = sorted(d for d in dirs if d not in skip)
		for name in sorted(files):
			if name.endswith(".py"):
				rel = os.path.relpath(os.path.join(base, name), os.path.dirname(SMK))[:-3].split(os.sep)
				yield ".".join(rel[:-1] if rel[-1] == "__init__" else rel), os.path.join(base, name), rel[-1] == "__init__"


def local(target):
	"""An importable name from this kit, including the file names used by plugins."""
	return target.split(".")[0] in entries or target.split(".")[0] in ("smk", "tools")


def imports(name, path, is_package, tree):
	"""Yield (dotted name of an imported smk module, imported names, line) for every import of TREE; relative imports are resolved."""
	package = name if is_package else name.rpartition(".")[0]
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			for alias in node.names:
				if local(alias.name):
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
			elif local(target):
				yield target, [a.name for a in node.names], node.lineno
		elif isinstance(node, ast.Call) and node.args:
			fn = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
			arg = node.args[0]
			if fn in ("import_module", "__import__") and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
				target = arg.value
				if fn == "import_module" and target.startswith("."):
					base = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "package"), None)
					if isinstance(base, ast.Constant) and isinstance(base.value, str):
						target = importlib.util.resolve_name(target, base.value)
					elif isinstance(base, ast.Name) and base.id == "__package__":
						target = importlib.util.resolve_name(target, package)
				if local(target):
					yield target, [], node.lineno


def group(dotted):
	"""Layer owner of a package, tool, adapter or compatibility file."""
	if dotted == "providers" or dotted.startswith("providers."):
		return "providers"
	if dotted.startswith("tools."):
		return "pluginhost" if dotted.startswith("tools.plugins.") else "cli"
	if dotted == "smk":
		return ""
	parts = entries.get(dotted, dotted).split(".")
	return parts[1] if parts[0] == "smk" and len(parts) > 1 else "unknown"


def entry_targets():
	"""Resolve each old file to the package it starts. Standalone files have an explicit owner."""
	folder = os.path.dirname(SMK)
	targets = {"kit_loader": "smk.base", "smk_kit_loader": "smk.base", "git_guard": "smk.session", "quotes-check": "smk.cli",
	           "providers": "smk.providers", "provider_base": "smk.providers", "readers": "smk.readers"}
	for filename in os.listdir(folder):
		if not filename.endswith(".py"):
			continue
		source = tkit.read(os.path.join(folder, filename))
		match = re.search(r'(?:_load_entry\(globals\(\), |importlib\.import_module\()"(smk\.\w+\.\w+)"', source)
		path = re.search(r'os\.path\.join\(\w+, "smk", "(\w+)", "(\w+)\.py"\)', source)
		if match:
			targets[filename[:-3]] = match[1]
		elif path:
			targets[filename[:-3]] = "smk.%s.%s" % path.groups()
		elif "from smk.dashboard import forward" in source:
			targets[filename[:-3]] = "smk.dashboard"
	return targets


# Existing cross-layer edges. Each exception covers only this caller and this dependency.
KNOWN_IMPORTS = {
	("code-search", "smk.cli.command_errors"),
	("doc-search", "smk.cli.command_errors"),
	("index-watch", "smk.cli.command_errors"),
	("log-search", "smk.cli.command_errors"),
	("session-stats", "smk.cli.command_errors"),
	("shared-queue", "smk.cli.command_errors"),
	("dashboard", "smk.cli.command_errors"),
	("smk.agents.agent_run", "smk.jobqueue.agent_job"),
	("smk.agents.agent_run", "smk.upkeep.batch"),
}
KNOWN_LOADS = {
	("smk.ledger.legacy", "agent_messages"),
	("smk.ledger.legacy", "provider_quota"),
	("smk.upkeep.handover_render", "installer"),
	("smk.usage.model_quality", "master"),
	("smk.dashboard.shared", "master"),
	("smk.hooks.codex_patch", "master"),
	("smk.hooks.main_context", "master"),
	("smk.install.installer", "master"),
	("smk.install.installer", "kit_cli"),
	("smk.search.helper_llm", "provider_quota"),
}


def host_targets(entries):
	"""Resolve master facade names using its owner table, without importing the facade."""
	tree = ast.parse(tkit.read(os.path.join(SMK, "pluginhost", "names.py")))
	tables = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
	          if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
	          and node.targets[0].id in ("OWNER", "SUBMOD_EXPORTS", "LAZY_FUNCS")}
	targets = {key: entries[value] for table in ("SUBMOD_EXPORTS", "LAZY_FUNCS") for key, value in tables[table].items()}
	targets.update(tables["OWNER"])
	return targets


# Existing ledger callbacks registered at the entry boundary. New upward lookups require an explicit dependency here.
HOST_CALLBACKS = {
	"append": "GUARD PROJECT PROJECTS ack_matching current_fence_token kit_version lock_ex owner_state read_lock verify_owner_fence q_options",
	"archive": "CONFIG STATE post read_lock task_category",
	"chat": "KIT_REL PROJECT PROJECTS plugin_event post q_options",
	"entries": "CONFIG P PROJECT PROJECTS STATE",
	"field_cmds": "P PROJECTS STATE master_blocks plugin_event run_stats session_pid",
	"format": "CONFIG",
	"history": "PROJECT PROJECTS STATE",
	"imports": "q_default",
	"item_facts": "P PROJECTS STATE",
	"items": "PROJECTS",
	"merge": "PROJECTS post",
	"similar": "KIT_DIR P PROJECT STATE lock_ex",
	"outcomes": "PROJECT_RECORD REPO TOOLING",
	"places": "PROJECT_RECORD REPO TOOLING",
	"progress": "P current_fence_token kit_version",
	"project_history": "PROJECT_RECORD",
	"question_cmds": "CONFIG P PROJECT PROJECTS plugin_event post project_for_tasks q_default q_ok q_options read_lock",
	"script_actions": "PROJECTS _owner_mismatch owner_state read_lock session_pid",
	"seen": "STATE lock_ex session_pid",
	"replay": "PROJECTS STATE kit_version q_options read_procs status_final",
	"stats": "LEDGER",
	"store": "KIT_FOLDER LOCK_WAIT P PROJECT REPO STATE TOOLING _under master_blocks session_pid",
	"task_cmds": "CONFIG GUARD KIT_DIR P PROJECT PROJECTS STATE ack_matching kit_version lock_ex plugin_event plugin_report read_lock session_provider verify_owner_fence",
	"timing": "TOOLING entry_key read_procs status_abspath status_dirs",
	"token_sums": "CONFIG",
	"views": "CONFIG PROJECT_RECORD REPO STATE _read_json",
}
HOST_CALLBACKS = {("smk.ledger." + module, name) for module, names in HOST_CALLBACKS.items() for name in names.split()}

# These generic loaders resolve targets at runtime at the compatibility or entry boundaries.
COMPUTED_LOADS = {
	("smk.providers.compat", "import_module", "'.' + name"),  # registered adapter in this kit's provider package
	("smk.cli.master_entry", "import_module", "'smk.hooks.' + mod"),
	("smk.ledger.legacy", "import_module", "'smk.ledger.' + module"),
	("smk.base.entry", "import_module", "target"),
	("smk.dashboard.forward", "import_module", "'smk.dashboard.' + name"),
	("smk.dashboard.shared", "_load_file", "name"),
	("smk.hooks.served", "import_module", "'smk.hooks.' + mod"),
	("smk.install.install_check", "import_module", "'.'.join(parts[:-1] if parts[-1] == '__init__' else parts)"),
	("smk.ledger.host", "__import__", "'smk.ledger.' + self._name"),
	("smk.pluginhost.facade", "import_module", "name"),
	("smk.pluginhost.facade", "submod", "mod"),
}
COMPUTED_LOADS = {(module, fn, ast.dump(ast.parse(arg, mode="eval").body)) for module, fn, arg in COMPUTED_LOADS}


def load_problems(name, tree, entries, owners):
	"""Check named compatibility loads and master lookups, including targets that are not package imports."""
	for node in ast.walk(tree):
		if not isinstance(node, ast.Call) or not node.args:
			continue
		fn = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
		host = isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "host" and fn in ("up", "get", "has")
		by_path = fn in ("load", "spec") and isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) in ("_KL", "M._KL", "KL")
		if (by_path or fn == "spec_from_file_location") and len(node.args) >= 2:
			# Literal file loads, including os.path.join(..., "name.py") and kit / "name.py".
			path = node.args[1]
			leaf = next((a.value for a in ast.walk(path) if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.endswith(".py") and a.value != ".py"), None)
			if not leaf or any(isinstance(a, ast.Constant) and a.value == "smk" for a in ast.walk(path)):
				continue
			arg = ast.Constant(leaf[:-3])
		elif host or fn in ("submod", "_submod", "_load_file", "_optional", "import_module", "__import__"):
			arg = node.args[0]
		else:
			continue
		where = "%s:%d" % (name, node.lineno)
		if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
			if (name, fn, ast.dump(arg)) not in COMPUTED_LOADS:
				yield "%s unclassified dynamic %s target" % (where, fn)
			continue
		if host:
			target = owners.get(arg.value)
		else:
			target = entries.get(arg.value)
			if fn in ("import_module", "__import__") and not target:
				# Package imports are checked by imports(); ordinary stdlib imports have no kit layer.
				if not os.path.isfile(os.path.join(os.path.dirname(SMK), arg.value + ".py")):
					continue
		if not target:
			yield "%s unclassified %s target %r" % (where, fn, arg.value)
			continue
		mine, other = group(name), group(target)
		upward = LEVELS.get(mine, -1) < LEVELS.get(other, 99)
		sideways_import = not host and mine != other and LEVELS.get(mine) == LEVELS.get(other)
		if fn not in ("import_module", "__import__") and not host and (name, arg.value) in KNOWN_LOADS:
			continue
		if (upward or sideways_import) and (not host or (name, arg.value) not in HOST_CALLBACKS):
			yield "%s %s(%r) loads %s (%s)" % (where, fn, arg.value, target, "upward" if upward else "sideways import")


entries = entry_targets()
owners = host_targets(entries)


# Only entry points may exit. Bootstrap files execute their own loader or a package source file by path.
def bootstrap(name, node):
	if "." in name:
		return False
	if node.func.id != "exec" or not node.args or not isinstance(node.args[0], ast.Call):
		return False
	fn = node.args[0].func
	return (isinstance(fn, ast.Name) and fn.id == "compile") or (isinstance(fn, ast.Attribute) and fn.attr == "code")


found, problems = 0, []
trees = {}
for name, path, is_package in modules():
	found += 1
	with open(path, encoding="utf-8") as f:
		text = f.read()
	tree = trees[name] = ast.parse(text, path)
	mine = group(name)
	library = mine != "cli" and name != "smk.upkeep.feedback_ledger" and (name.startswith(("smk.", "providers.", "tools.")) or name == "providers")
	if mine and mine not in LEVELS:
		problems.append("%s: package folder %s has no layer" % (name, mine))
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("exec", "eval") and not bootstrap(name, node):
			problems.append("%s:%d %s()" % (name, node.lineno, node.func.id))
		if library and isinstance(node, ast.Call):
			if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "sys" and node.func.attr == "exit":
				problems.append("%s:%d sys.exit outside the CLI" % (name, node.lineno))
		if library and isinstance(node, ast.Raise):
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
			parts = [target + "." + n for n in names] or [target]
			for part in parts:
				if (name, part) not in KNOWN_IMPORTS:
					problems.append("%s:%d imports %s (upward or sideways)" % (name, line, part))
		for n in names:
			if n.startswith("_"):
				problems.append("%s:%d imports the private name %s from %s" % (name, line, n, target))
	problems.extend(load_problems(name, tree, entries, owners))

ok(found > 50, "the kit has its modules (%d files)" % found)
ok(not problems, "the kit respects import directions and library boundaries outside listed exceptions", "; ".join(problems[:10]))
missing = [os.path.relpath(base, SMK) for base, dirs, files in os.walk(SMK) if "__pycache__" not in base and "__init__.py" not in files and any(f.endswith(".py") for f in files)]
ok(not missing, "every folder with Python files in smk/ is a package", ", ".join(missing))

# ---- documentation inventory: each package and each Python module must be listed exactly once ----
inventory = tkit.read(os.path.join(ROOT, "ARCHITECTURE.md")).partition("<summary>Module inventory</summary>")[2].partition("</details>")[0]
documented = []
for package, row in re.findall(r"^\| `(\w+)` \| (.*?) \|$", inventory, re.M):
	documented.append(("smk." + package, True))
	documented.extend(("smk." + package + "." + module, False) for module in re.findall(r"`(\w+)`", row))
actual = {(name, is_package) for name, path, is_package in modules() if name.startswith("smk.")}
unlisted = sorted(actual - set(documented))
extra = sorted(set(documented) - actual)
ok(not unlisted and not extra and len(documented) == len(set(documented)), "ARCHITECTURE.md lists every smk package and module exactly once",
   "unlisted: %s; extra: %s; duplicate rows or modules: %d" % (unlisted, extra, len(documented) - len(set(documented))))

ok(not list(load_problems("smk.agents.registry", ast.parse('_submod("ledger")'), entries, owners))
   and not list(load_problems("smk.ledger.replay", ast.parse('host.up("q_options")'), entries, owners))
   and all(list(load_problems("smk.base.flat", ast.parse(call), entries, owners)) for call in
           ('_submod("machine_runs")', 'host.up("q_options")', 'import_module("agent_run")', '_submod("unknown_service")', '_submod(target)')),
   "the named load checker accepts a lower layer and catches upward, unknown and unclassified dynamic targets")
ok([target for target, names, line in imports("smk.base.flat", "", False, ast.parse('import_module("..dashboard", __package__)'))] == ["smk.dashboard"],
   "relative dynamic imports resolve to their package target")

# ---- smk/project: imports only the base layer, names no provider, builds the Project record ----
project_imports, project_provider_uses = {}, []
for name, path, is_package in modules():
	if group(name) == "project":
		tree = trees[name]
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
	tree = trees[name]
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
ok(not cycle, "the modules of the kit import each other without a cycle", " -> ".join(cycle))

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


# Names supplied by package code in the starter's namespace.
INJECTED = {"installer": {"cli"}, "provider_quota": {"main"}, "shared-queue": {"main"}, "build-stale": {"main"},
            "hook_client": {"main", "INPUT", "_run_local", "log"}}
lost_names = {}
for name, (path, _is_package) in files.items():
	found_missing = set(undefined(path)) - INJECTED.get(name, set())
	if found_missing:
		lost_names[name] = sorted(found_missing)
ok(not lost_names, "every global name that a module reads is defined, imported or built in there (open included)", str(lost_names)[:400])

ok(group("smk.base.platform_compat") == "base" and LEVELS["base"] == min(LEVELS.values()), "the layer table starts with base")
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)

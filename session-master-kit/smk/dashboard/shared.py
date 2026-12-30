"""The project context of the dashboard: the master facade, the provider registry and the optional helper modules.

The names M, P, PQ, MQ, PST, TP, CT and PC are built on first use, so importing a module of the package costs nothing until it needs the project.
A name that a caller has set before that (a test, a stand-in) stays."""
from smk.base.binding import for_master
from smk.ledger import access
import importlib.util
import os
import sys

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = KIT_DIR
_NAMES = ("PC", "M", "P", "PQ", "MQ", "PST", "TP", "CT")
_built = [False]
_made = set()	# the names _build created itself


def loader_module():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(KIT_DIR, "kit_loader.py")
		spec = importlib.util.spec_from_file_location("smk_kit_loader", path)
		mod = importlib.util.module_from_spec(spec)
		sys.modules["smk_kit_loader"] = mod
		spec.loader.exec_module(mod)
		sys.modules["smk_kit_loader"] = mod
	return mod


_kit_loader = loader_module	# the name the old dashboard files had
_KL = loader_module()


def _load_file(name):
	"""Load the kit module NAME from this folder under a private name, without writing bytecode."""
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = _KL.spec("smk_" + name, os.path.join(KIT_DIR, name + ".py"))
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		if hasattr(mod, "attach_facade"):	# master.py: assignments reach the modules that own the names
			mod.attach_facade(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


_load = _load_file	# the name tests replace; the project context uses _load_file


def _load_task_progress_plugin():
	"""Use only the implementation that successfully registered its commands with this master."""
	master = globals()["M"]
	if not hasattr(master, "flat"):
		return None
	return access.current(master.flat.submod).api.progress_plugin()


def _optional(name):
	"""The kit module NAME when its file exists in this folder, else None."""
	return _load_file(name) if os.path.isfile(os.path.join(KIT_DIR, name + ".py")) else None


def _providers():
	"""The provider registry loaded from this folder, for a project context that has no master facade with one."""
	return _KL.providers(KIT_DIR)


def _build():
	"""Create the project context once; names that a caller has set before stay."""
	_built[0] = True
	g = globals()
	before = {n for n in _NAMES if n in g}
	if "PC" not in g:
		from smk.base import platform_compat
		g["PC"] = platform_compat
	if "M" not in g:
		g["M"] = _load_file("master")
	if "P" not in g:
		g["P"] = getattr(g["M"], "P", None) or _providers()
	if "PQ" not in g:
		g["PQ"] = _optional("provider_quota")
	if "MQ" not in g:
		g["MQ"] = _optional("model_quality")
	if "PST" not in g:
		g["PST"] = _optional("provider_self_test")
	if "TP" not in g:
		g["TP"] = _load_task_progress_plugin()
	if "CT" not in g:
		g["CT"] = _optional("context_tuning")
	_made.update(n for n in _NAMES if n in g and n not in before)


def set_by_caller():
	"""The context names that a caller set (a test, a stand-in), not the ones built here."""
	return {n: globals()[n] for n in _NAMES if n in globals() and n not in _made}


def bound(name):
	"""The project context name NAME (M, P, ...) when a caller or an earlier use has set it, else None; never builds the context."""
	return globals().get(name)


def __getattr__(name):
	"""PEP 562: the first read of a context name builds the whole context."""
	if name in ("submod", "ledger", "reporting"):
		if "M" not in globals():
			_build()
		submod = globals()["M"].flat.submod  # keep the project's loader when another master is loaded
		if name == "ledger":
			globals()[name] = access.current(submod).api
		elif name == "submod":
			globals()[name] = submod
		else:
			from smk.usage import reporting
			globals()[name] = for_master(reporting, submod)
		return globals()[name]
	if name in _NAMES and not _built[0]:
		_build()
		if name in globals():
			return globals()[name]
	raise AttributeError("module %r has no attribute %r" % (__name__, name))


_SETTINGS_SEEN = [None]	# the settings files as the last refresh_projects() saw them


def refresh_projects():
	"""Take the project list of the settings files again when one of them changed, so a project registered while the server runs
	is known to filters and statistics. True when the list changed. A file that cannot be read or used keeps the old list."""
	master = bound("M")
	record = getattr(master, "PROJECT_RECORD", None)
	if record is None:
		return False
	from smk.project import config as config_mod, folders, record as records
	paths = config_mod.config_paths(record.path, record.kit_dir)
	seen = []
	for path in paths:
		try:
			s = os.stat(path)
			seen.append((path, s.st_ino, s.st_size, s.st_mtime_ns))
		except OSError:
			seen.append((path,))
	if seen == _SETTINGS_SEEN[0]:
		return False
	_SETTINGS_SEEN[0] = seen
	names = ("projects", "project_aliases")
	try:
		merged = {}
		for path in paths:
			if os.path.exists(path):
				merged.update(config_mod.json5_load(path))
		merged = folders.usable(record.path, merged)
		if all(merged.get(n) == master.CONFIG.get(n) for n in names):
			return False
		config = dict(master.CONFIG, **{n: merged.get(n) or {} for n in names})
		old = master.PROJECTS
		new = records.registry_of(record.kit_dir, config, master.STATE, record.path)
		if new is None and old is not None:	# the last project folder is gone
			new = type(old)(record.path, master.STATE, dict(config, projects={}), folders.env_rag_dir())
	except Exception as ex:
		sys.stderr.write("session-master: the changed project list is not used: %s\n" % str(ex)[:200])
		return False
	for n in names:
		for target in (master.CONFIG, record.config):
			if merged.get(n) is None:
				target.pop(n, None)
			else:
				target[n] = merged[n]
	if old is None:
		record._registry, record._registry_built = new, True
		master.PROJECTS = new
	else:	# the same object stays: many places hold it
		new.config = master.CONFIG
		old.__dict__.update(new.__dict__)
	from smk.agents import status_files
	status_files._PLACES.clear()
	return True


def _listed():
	"""The list of project names of the serving installation, or None."""
	try:
		return (globals().get("ledger") or __getattr__("ledger")).project_names()
	except AttributeError:
		return None


def listed_row(value):
	"""The list row of a project filter VALUE (key, name, alias or folder name), or None."""
	lst = _listed() if value and value != "all" else None	# no filter: the list is not loaded
	return lst.find(value) if lst else None


def listed_label(row):
	"""What the rows of the list ROW are called."""
	return _listed().label(row)


def name_rows(items):
	"""With a list, give every task or question row its canonical name: the one rule of `--project` (label, else stored ID)."""
	lst = _listed()
	if lst:
		for item in items:
			item["project"] = lst.read(item.get("project"), item.get("project_id"))


def known_projects():
	"""The end of a refusal: the known names, "" without a list."""
	lst = _listed()
	return "; known: " + ", ".join(lst.known()) if lst else ""

"""Module loader of the kit: loads a Python file by path and keeps its compiled code in <kit folder>/.state/pycache/.

Every script starts with `python3 -I`, which keeps the kit folder off sys.path, so each file carries the same short `_kit_loader()`
function that runs this file once per process; everything else is loaded through spec() / load() / code().

Cache file: key (Python's bytecode magic number, hash of path + source text), hash of the data, marshalled code object. The source is
read at every load and the key is compared, not a size or time: a changed source never runs old code. A cache file that is missing,
damaged or made for other source, and a folder that cannot be written, mean compiling as without a cache. Only files of this kit
folder are cached, and only in a folder named session-master-kit (not in site-packages). Nothing is written next to a source file.
The package `smk` of this folder is found by PackageFinder (install() puts it on sys.meta_path) and cached the same way; it is the same
for every script of the process, and a process holds one package: the first kit folder that calls install() owns the name `smk`.
Python's -B flag does not switch the cache off: it is about __pycache__ folders, and Apple's /usr/bin/python3 always has it set.
Keep this file small: it is the one kit module that is compiled at every start.
"""
import importlib.util
import marshal
import os
import sys
from importlib.machinery import SourceFileLoader

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(KIT_DIR, ".state", "pycache")
CACHE_WRITES = True


def _cache_file(path):
	"""Cache file of the source file PATH, or None when PATH is not cached."""
	path, base, tag = os.path.abspath(path), KIT_DIR + os.sep, sys.implementation.cache_tag
	if not tag or os.path.basename(KIT_DIR) != "session-master-kit" or not os.path.normcase(path).startswith(os.path.normcase(base)):
		return None
	return os.path.join(CACHE_DIR, "%s.%s-%d.bin" % (path[len(base):].replace(os.sep, "."), tag, sys.flags.optimize))


def _read(file, key):
	"""Code object stored in the cache file FILE, or None when its key is not KEY or its data is damaged."""
	try:
		with open(file, "rb") as f:
			data = f.read()
		n = len(key)
		if data[:n] == key and data[n:n + 8] == importlib.util.source_hash(data[n + 8:]):
			return marshal.loads(data[n + 8:])
	except Exception:
		pass
	return None


def _write(file, key, code):
	"""Store CODE in the cache file FILE; a failure (read-only folder, full disk, file in use) is ignored.
	No temporary file is needed: _read() refuses a file that is written in part or by two processes at once."""
	ignore = os.path.join(CACHE_DIR, ".gitignore")
	try:
		os.makedirs(CACHE_DIR, exist_ok=True)
		if not os.path.isfile(ignore) or not os.path.getsize(ignore):
			with open(ignore, "wb") as f:
				f.write(b"*\n")
		data = marshal.dumps(code)
		with open(file, "wb") as f:
			f.write(key + importlib.util.source_hash(data) + data)
	except Exception:
		pass


class _Loader(SourceFileLoader):
	"""Source loader with the cache of this module in place of Python's __pycache__."""

	def get_code(self, fullname):
		"""Return the code object of the source file, from the cache when it was made from exactly this source."""
		path = self.get_filename(fullname)
		source = self.get_data(path)
		file = _cache_file(path)
		key = importlib.util.MAGIC_NUMBER + importlib.util.source_hash(os.fsencode(path) + b"\0" + source)
		code = _read(file, key) if file else None
		if code is None:
			code = self.source_to_code(source, path)
			if file and CACHE_WRITES:
				_write(file, key, code)
		return code


def code(path):
	"""Code object of the Python file PATH."""
	return _Loader("smk_code", path).get_code("smk_code")


def spec(name, path):
	"""Module spec of the Python file PATH under the module name NAME (like importlib.util.spec_from_file_location, with the cache)."""
	return importlib.util.spec_from_file_location(name, path, loader=_Loader(name, path))


def load(name, path, shared=False, attrs=None):
	"""Run the Python file PATH as module NAME and return it; SHARED keeps one instance per process in sys.modules; ATTRS are set on the module before it runs."""
	if shared and name in sys.modules:
		return sys.modules[name]
	sp = spec(name, path)
	mod = importlib.util.module_from_spec(sp)
	for key, value in (attrs or {}).items():
		setattr(mod, key, value)
	if shared:
		sys.modules[name] = mod
	sp.loader.exec_module(mod)
	if hasattr(mod, "attach_facade"):	# master.py: the module object is known only here
		mod.attach_facade(mod)
	return sys.modules.get(name, mod) if shared else mod	# a module that replaces itself in sys.modules (a re-export file) hands out its target


def providers(kit=None):
	"""The provider registry (providers/__init__.py) of the kit folder KIT (default: this folder): run once per process, whoever asks."""
	prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
	try:
		kit = kit or KIT_DIR
		return load("session_master_providers:" + kit, os.path.join(kit, "providers", "__init__.py"), shared=True)
	finally:
		sys.dont_write_bytecode = prev


class PackageFinder:
	"""Finds the modules of the package smk in the kit folder KIT and gives them the loader with the compiled-code cache."""

	def __init__(self, kit):
		"""Search for modules under the supplied kit directory."""
		self.kit = kit

	def find_spec(self, name, path=None, target=None):
		"""Spec of the module NAME when it is smk or below, else None."""
		if name != "smk" and not name.startswith("smk."):
			return None
		base = os.path.join(self.kit, *name.split("."))
		init = os.path.join(base, "__init__.py")
		if os.path.isfile(init):
			return importlib.util.spec_from_file_location(name, init, loader=_Loader(name, init), submodule_search_locations=[base])
		return spec(name, base + ".py") if os.path.isfile(base + ".py") else None


def install():
	"""Make `import smk...` work in this process with the package of this folder. A process holds one package: when the finder of another
	folder is in place and that folder still has its package, it stays."""
	for finder in sys.meta_path:
		if type(finder).__name__ == "PackageFinder":	# another copy of this file has its own class
			if finder.kit == KIT_DIR or "smk" in sys.modules or os.path.isfile(os.path.join(finder.kit, "smk", "__init__.py")):
				return
			sys.meta_path.remove(finder)	# its folder is gone
			break
	sys.meta_path.insert(0, PackageFinder(KIT_DIR))


def claim(prefix):
	"""Make the modules of the package PREFIX (such as "smk.dashboard") come from this folder: modules of the package loaded from another
	folder are dropped and this folder's finder goes first. A process of one kit folder never needs this."""
	own = os.path.join(KIT_DIR, "smk")
	for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + ".")]:
		if not (getattr(sys.modules[name], "__file__", None) or "").startswith(own + os.sep):
			del sys.modules[name]
	for finder in sys.meta_path:
		if type(finder).__name__ == "PackageFinder" and finder.kit == KIT_DIR:
			return
	sys.meta_path.insert(0, PackageFinder(KIT_DIR))

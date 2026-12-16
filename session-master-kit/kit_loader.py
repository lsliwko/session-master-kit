"""Module loader of the kit: loads a Python file by path and keeps its compiled code in <kit folder>/.state/pycache/.

Every script starts with `python3 -I`, which keeps the kit folder off sys.path, so each file carries the same short `_kit_loader()`
function that runs this file once per process; everything else is loaded through spec() / load() / code().

Cache file: key (Python's bytecode magic number, hash of path + source text), hash of the data, marshalled code object. The source is
read at every load and the key is compared, not a size or time: a changed source never runs old code. A cache file that is missing,
damaged or made for other source, and a folder that cannot be written, mean compiling as without a cache. Only files of this kit
folder are cached, and only in a folder named session-master-kit (not in site-packages). Nothing is written next to a source file.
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


def load(name, path, shared=False):
	"""Run the Python file PATH as module NAME and return it; SHARED keeps one instance per process in sys.modules."""
	if shared and name in sys.modules:
		return sys.modules[name]
	sp = spec(name, path)
	mod = importlib.util.module_from_spec(sp)
	if shared:
		sys.modules[name] = mod
	sp.loader.exec_module(mod)
	return mod

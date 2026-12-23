"""Module loader of the kit: loads a Python file by path and keeps its compiled code in kit_state()/pycache/, outside the project.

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

Python version gate: the kit needs Python 3.12 or newer, and this file is the first kit code every script runs, so it checks the version.
This file and the entry scripts must still parse on Python 3.8. On an older Python, python_gate() starts the same command again with a
3.12+ interpreter: $SESSION_MASTER_PYTHON, else the one the installer recorded (PYTHON_FILE), else python3.N (N >= 12) on PATH or in the
usual install folders, on Windows from the py launcher's list. Hook commands therefore keep calling `python3` / `py -3`. When none is
found, one line goes to stderr and the exit code is 1: a command fails; a hook host shows it as a hook error and goes on (exit 2 would
block the tool call); the status line prints a short text. The run is noted in OLD_RUN_FILE for `master.py platform-check`.
"""
import importlib.util
import marshal
import os
import sys
from importlib.machinery import SourceFileLoader

KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def side_folder(folder):
	"""The folder outside the projects that holds the locks, backups and other side files of the files in FOLDER.

	The name is made of the real path alone ("/" becomes "+"), below the machine folder of the default state folders: every process gets
	the same answer, whatever its state folder is, and hook.sh and hook.cmd build it without another program. A path with a "+" of its
	own, or a very long one, gets a hash (hook.sh and hook.cmd then leave the call to hook_client.py). Writes nothing."""
	real = os.path.realpath(folder)
	if sys.platform == "darwin":	# its disks take both spellings of an accented letter for one name
		import unicodedata
		real = unicodedata.normalize("NFC", real)
	name = real.replace("\\", "/").replace(":", "").strip("/").replace("/", "+") if os.name == "nt" else real.strip("/").replace("/", "+")
	if "+" in real or len(os.fsencode(name)) > 200:
		import hashlib
		if sys.platform in ("darwin", "win32"):	# these disks take either letter case for one folder
			real, name = real.lower(), name.lower()
		name = "%s+%s" % (name[-40:], hashlib.sha256(os.fsencode(real)).hexdigest()[:16])
	root = os.environ.get("SESSION_MASTER_STATE_ROOT") or os.path.join("~", ".cache", "claude-master")
	return os.path.join(os.path.abspath(os.path.expanduser(root)), "machine", "files", name or "root")


def kit_state(kit_dir=KIT_DIR):
	"""The folder of the running files of the kit in KIT_DIR: compiled code, server records and logs, install marker."""
	return side_folder(kit_dir)


CACHE_DIR = os.path.join(kit_state(), "pycache")
CACHE_WRITES = True
MIN_PYTHON = (3, 12)
PYTHON_DIR = os.path.join(kit_state(), "python")
PYTHON_FILE = os.path.join(PYTHON_DIR, "interpreter.txt")	# one absolute path, written by the installer
OLD_RUN_FILE = os.path.join(PYTHON_DIR, "old-run.txt")	# the last run that found no 3.12+ interpreter
_RESTARTED = "SESSION_MASTER_PYTHON_RESTARTED"


def py_launcher_pythons(out):
	"""Paths of the 3.12+ interpreters in the text OUT of `py -0p` (Windows py launcher), oldest first."""
	import re
	found = sorted((int(m.group(1)), m.group(2)) for m in re.finditer(r"(?m)^\s*-(?:V:)?3\.(\d+)\S*\s+(?:\*\s+)?(\S.*?)\s*$", out))
	return [p for minor, p in found if minor >= MIN_PYTHON[1]]


def find_python():
	"""Path of a Python 3.12+ interpreter for a run on an older Python, or "" when none is found (see the module text)."""
	import shutil
	path = os.environ.get("SESSION_MASTER_PYTHON", "")
	if path:
		return path
	try:
		with open(PYTHON_FILE, encoding="utf-8") as f:
			path = f.read().strip()
		if os.path.isfile(path):
			return path
	except (OSError, ValueError):
		pass
	if os.name == "nt":
		try:
			import subprocess
			out = subprocess.run(["py", "-0p"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout.decode("utf-8", "replace")
			found = [p for p in py_launcher_pythons(out) if os.path.isfile(p)]
			if found:
				return found[-1]
		except Exception:
			pass
	dirs = os.environ.get("PATH", "").split(os.pathsep) + ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]
	for minor in range(30, MIN_PYTHON[1] - 1, -1):
		name = "python3.%d" % minor
		path = shutil.which(name, path=os.pathsep.join(dirs + ["/Library/Frameworks/Python.framework/Versions/3.%d/bin" % minor]))
		if path:
			return path
	return ""


def python_gate(argv=None):
	"""Return on Python 3.12+. On an older Python run the command again with find_python() and exit with its code, else stop (module text)."""
	if sys.version_info >= MIN_PYTHON:
		os.environ.pop(_RESTARTED, None)	# programs started from here get the gate again
		return
	argv = list(sys.argv if argv is None else argv)
	script = os.path.basename(argv[0]) if argv else ""
	hook = script.endswith("-hook.py") or (script in ("master.py", "feedback-ledger.py") and argv[1:2] and argv[1].endswith("hook"))
	target = "" if os.environ.get(_RESTARTED) or not argv or not os.path.isfile(argv[0]) else find_python()
	if target:
		flags = (["-I"] if sys.flags.isolated else []) + (["-B"] if sys.flags.dont_write_bytecode else []) + (["-X", "utf8"] if sys.flags.utf8_mode else [])
		os.environ[_RESTARTED] = target
		if os.name == "nt":	# exec on Windows ends this process before the new one is done: the host would see an early exit
			import subprocess
			sys.exit(subprocess.call([target] + flags + argv))
		os.execv(target, [target] + flags + argv)
	version = "%d.%d.%d" % sys.version_info[:3]
	where = os.environ.get(_RESTARTED) or sys.executable
	try:
		import time
		os.makedirs(PYTHON_DIR, exist_ok=True)
		with open(OLD_RUN_FILE, "w", encoding="utf-8") as f:
			f.write("%s Python %s %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), version, where, " ".join([script] + argv[1:2])))
	except Exception:
		pass
	if script == "statusline.py":
		print("SMK: Python 3.12+ needed")
		sys.exit(0)
	sys.exit("session-master-kit%s: Python %d.%d or newer needed, this is Python %s (%s); install Python 3.12+ or set SESSION_MASTER_PYTHON"
	         " to its path, then run `master.py platform-check`" % (" hook skipped" if hook else "", MIN_PYTHON[0], MIN_PYTHON[1], version, where))


python_gate()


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
	try:
		os.makedirs(CACHE_DIR, exist_ok=True)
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

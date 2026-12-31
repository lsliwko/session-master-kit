"""Shared helper of the kit's test files; it is the one place that knows where kit files are.

A test file reaches it without a package and without leaving a trace on `sys.path` (`python3 -I` does not put the tests folder on the
path, and the file also runs from a sandbox copy or an unpacked release):

    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import kit as tkit  # noqa: E402
    sys.path.pop(0)

The file is no test: the runners only take `test*` files from tests/default and the integration runner lists its own files.
Standard library only, Python 3.12+. Plain functions, no framework.

    load("master")                  fresh module object of a kit module, by its public name
    load_path(name, path)           the same for any file (plugins, examples, files of a kit copy)
    kit_text("master")              source text of a kit file; kit_path(...) its path
    master_files() / master_text()  every source file that makes up the module `master`, and their text (the module's code is spread over
                                    several files; a test never names one of them)
    master_source(needle)           the path of the master source file that contains NEEDLE (to read or to patch a piece of code)
    temp_project(prefix)            a temporary project with a state folder and a clean environment
    project_master(project, state)  a master stand-in with a real Project record for temporary paths
    copy_kit(dest)                  copy of the kit tree; copy_modules(dest, names) copies single modules
    ok(cond, what) / failures()     PASS / FAIL lines, count of failed checks
    run_script(path, args, ...)     run a Python file in isolated mode; free_port(), write(), read()
    side(file, suffix, env)         place of a side file outside the project; kit_state(kit, env) the folder of a kit's running files
    kept(file, kind, env)           the backups of a project file, oldest first
    drop_ledger_database(...)       delete the project ledger's database after a test edits or empties the ledger file by hand
"""
import atexit
from contextlib import contextmanager, ExitStack
import importlib.util
import json
import os
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import uuid
from xml.parsers.expat import ExpatError

TESTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS)


def _set_box():
	"""Name the box of this process, the folders in which it may change kit databases and state files (KIT_TEST_SANDBOX). A test gets a new
	folder, which also takes its temporary files and those of its children; KIT_TEST_BOX tells a test that the mark it got is a test's."""
	script = os.path.basename(sys.argv[0])
	mark = os.environ.get("KIT_TEST_SANDBOX")
	if script.startswith("run"):	# a runner only marks the whole run; each test file makes its own box
		os.environ.setdefault("KIT_TEST_SANDBOX", os.path.realpath(tempfile.gettempdir()))
		return
	if mark and (mark == os.environ.get("KIT_TEST_BOX") or not script.startswith(("test-", "test_", "live_"))):
		return
	box = tempfile.mkdtemp(prefix="b")
	atexit.register(shutil.rmtree, box, True)	# registered first, so it runs after the clean-ups inside the box
	own = [os.path.realpath(box)]
	# the folder which tests/run-parallel.py made for this one file, with its copy of the kit, state and home
	work = os.environ.get("SMK_TEST_SANDBOX")
	if work and os.path.realpath(ROOT).startswith(os.path.realpath(work) + os.sep):
		own.append(os.path.realpath(work))
	os.environ["KIT_TEST_SANDBOX"] = os.environ["KIT_TEST_BOX"] = os.pathsep.join(own)
	os.environ["TMPDIR"] = os.environ["TEMP"] = os.environ["TMP"] = box
	tempfile.tempdir = None


# from here on a write to a kit database or state file outside the box is refused (smk/base/sandbox.py), also in started programs
_set_box()
os.environ.setdefault("KIT_TEST_LIVE", os.environ.get("SESSION_MASTER_DIR", ""))
# a plain Python child which never calls the loader reads guard_site/sitecustomize.py (not with -I, -E or -S)
_site = os.path.join(TESTS, "guard_site")
os.environ["PYTHONPATH"] = os.pathsep.join([_site, *(p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p != _site)])
# an import of a kit module in this checkout may name it as the project, whose .smk then gets its .gitignore: made before the guard stands
_hidden = os.path.join(ROOT, ".smk", ".gitignore")
if not (os.path.isfile(_hidden) and os.path.getsize(_hidden)):
	try:
		os.makedirs(os.path.dirname(_hidden), exist_ok=True)
		with open(_hidden, "a", encoding="utf-8") as _f:
			_f.write("*\n")
	except (OSError, RuntimeError):	# a read-only checkout; RuntimeError: a guard which this process inherited refuses it
		pass
# a test never writes into the caller's index folders, nor works as the caller's project (runner and direct runs); the state folder
# goes with isolate_home() below, so that a child keeps the one its test gave it
for _name in ("SESSION_MASTER_RAG_DIR", "CLAUDE_RAG_DIR", "SESSION_MASTER_PROJECT_ID", "SESSION_MASTER_PROJECT_DIR"):
	os.environ.pop(_name, None)
os.environ.setdefault("SMK_NO_TOOL_HINTS", "1")	# no test sees the tools of this machine
os.environ.setdefault("SESSION_MASTER_WORK_ZONE", "off")	# fixtures write in temp folders; test-kit-work-folders.py tests the checks
os.environ.setdefault("SESSION_MASTER_SERVER", "off")	# writes run in-process; the server checks turn it on for their own copy
KIT_FOLDER = "session-master-kit"
KIT = os.path.join(ROOT, KIT_FOLDER)

# Public module name -> file below the kit folder, for names that are not simply NAME.py (the single place to change when files move).
_spec = importlib.util.spec_from_file_location("kit_test_sandbox", os.path.join(KIT, "smk", "base", "sandbox.py"))
if os.path.isfile(_spec.origin):	# not in an unpacked older release
	sandbox = importlib.util.module_from_spec(_spec)
	_spec.loader.exec_module(sandbox)
	sandbox.guard()
_FILES = {"providers": "providers/__init__.py", "readers": "readers/__init__.py"}
# Modules that moved into the package smk: the new place is used when the kit folder has it (a folder of an older version has the old one).
_MOVED = {"platform_compat": "smk/base/platform_compat.py", "state_files": "smk/base/state_files.py", "readers": "smk/readers/__init__.py"}
# Project-owned or generated entries of a kit folder: never copied (a test creates its own plugins/, state and configuration).
_SKIP = ("__pycache__", ".state", "plugins", "briefs", "*.pyc", "session-master-config.json", "session-master.json",
         "session-master.example.json", ".DS_Store")
_failures = [0]


def kit_dir(root=None, folder=None):
	"""Return the kit folder: FOLDER when given, else the kit folder of the checkout ROOT, else the one of this file's checkout."""
	if folder is not None:
		return str(folder)
	return os.path.join(str(root), KIT_FOLDER) if root is not None else KIT


def kit_path(name, root=None, folder=None):
	"""Return the path of the kit file NAME as a string: a public module name ("master", "providers"), a file name ("master.py") or a
	relative path ("providers/claude.py"), below the kit folder FOLDER or of the checkout ROOT (default: this file's checkout)."""
	rel = _FILES.get(name)
	if rel is None:
		rel = name if name.endswith(".py") or "/" in name else name + ".py"
	base = kit_dir(root, folder)
	moved = _MOVED.get(name if name in _MOVED else rel[:-3])
	if moved and os.path.isfile(os.path.join(base, *moved.split("/"))):
		rel = moved
	elif rel.startswith("readers/") and os.path.isdir(os.path.join(base, "smk", "readers")):
		rel = "smk/" + rel
	return os.path.join(base, *rel.split("/"))


# Kit folders that are not part of the module `master` (provider registry, readers, installer data, platform code).
_NOT_MASTER = ("smk/readers/", "smk/project/", "smk/install/", "smk/copies/", "smk/usage/", "smk/search/", "smk/upkeep/",
               "smk/base/entry.py", "smk/base/platform_compat.py", "smk/base/state_files.py", "smk/__init__.py")


def master_files(root=None, folder=None):
	"""Return the paths (sorted, as strings) of every source file of the module `master` in the kit folder: master.py, the parts
	master_*.py of a tree that still has them, and the modules below smk/ that carry master's code. The one place that knows the layout."""
	base = kit_dir(root, folder)
	found = [os.path.join(base, n) for n in sorted(os.listdir(base)) if n == "master.py" or (n.startswith("master_") and n.endswith(".py"))]
	smk = os.path.join(base, "smk")
	for d, dirs, files in os.walk(smk):
		dirs[:] = sorted(x for x in dirs if x != "__pycache__")
		for n in sorted(files):
			rel = os.path.relpath(os.path.join(d, n), base).replace(os.sep, "/")
			if n.endswith(".py") and not rel.startswith(_NOT_MASTER):
				found.append(os.path.join(d, n))
	return found


def master_text(root=None, folder=None):
	"""Return the source text of the whole module `master` (the files of master_files, one after the other)."""
	texts = []
	for path in master_files(root, folder):
		with open(path, encoding="utf-8") as f:
			texts.append(f.read())
	return "\n".join(texts)


def master_source(needle, root=None, folder=None):
	"""Return the path of the master source file that contains the text NEEDLE; fail when no file or more than one file has it."""
	hits = []
	for path in master_files(root, folder):
		with open(path, encoding="utf-8") as f:
			if needle in f.read():
				hits.append(path)
	if len(hits) != 1:
		raise AssertionError("%d master source files contain %r: %s" % (len(hits), needle, ", ".join(hits) or "none"))
	return hits[0]


def kit_text(name, root=None, folder=None):
	"""Return the source text of the kit file NAME (see kit_path)."""
	with open(kit_path(name, root, folder), encoding="utf-8") as f:
		return f.read()


def load_path(name, path, register=None, attrs=None, package=None):
	"""Execute the Python file PATH as a fresh module object NAME and return it; module state is built anew at every call.

	REGISTER: True puts it into sys.modules under NAME before it runs, a string registers it under that key, None does not register.
	ATTRS: attributes set on the module before its code runs. PACKAGE: search locations when the file is a package's __init__."""
	spec = importlib.util.spec_from_file_location(name, str(path), submodule_search_locations=package)
	mod = importlib.util.module_from_spec(spec)
	if register:
		sys.modules[name if register is True else register] = mod
	for key, value in (attrs or {}).items():
		setattr(mod, key, value)
	spec.loader.exec_module(mod)
	if hasattr(mod, "attach_facade"):	# master.py: its names live in modules of the package; the loader gives the module its facade
		mod.attach_facade(mod)
	return mod


def load(name, root=None, alias=None, register=None, attrs=None, folder=None):
	"""Return a fresh module object of the kit module NAME (public name); ALIAS is its module name (default kit_NAME).
	The kit folder is FOLDER, or that of the checkout ROOT, or that of this file's checkout."""
	return load_path(alias or "kit_" + name.replace("/", "_").replace(".py", ""), kit_path(name, root, folder), register, attrs)


def signal_fixture(pid, sig, marker, group=False):
	"""Signal a detached test process only while its command still names this fixture's unique path."""
	if type(pid) is not int or pid <= 0 or pid == os.getpid() or not os.path.isabs(marker):
		return False
	pc = load("platform_compat")
	if not pc.names_path(pc.command_line_of(pid) or "", marker):
		return False
	try:
		if group:
			if os.getpgid(pid) != pid:
				return False
			os.killpg(pid, sig)
		else:
			os.kill(pid, sig)
	except ProcessLookupError:
		return False
	return True


def project_module(name):
	"""Return the already imported module smk.project.<name> (the provider registry imports it); imports it when missing."""
	import importlib
	return importlib.import_module("smk.project." + name)


def kit_loader(path=None, name="smk_kit_loader"):
	"""Return the `kit_loader` bootstrap module (file PATH, default: this checkout's) as module NAME, executed without touching sys.path."""
	path = str(path or kit_path("kit_loader"))
	mod = type(sys)(name)
	mod.__file__ = path
	with open(path, "rb") as f:
		exec(compile(f.read(), path, "exec"), mod.__dict__)
	return mod


def ok(cond, what, detail="", extra=""):
	"""Print PASS or FAIL for one check and count the failures; DETAIL or EXTRA (for example command output) is printed only on FAIL."""
	print(("PASS " if cond else "FAIL ") + str(what))
	if not cond:
		_failures[0] += 1
		if detail or extra:
			print("    " + str(detail or extra).replace("\n", "\n    "))


def failures():
	"""Return the number of failed checks so far."""
	return _failures[0]


def worker_count():
	"""Use the CPUs available to this device, with a lower ceiling for Windows process creation."""
	cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
	if hasattr(os, "sched_getaffinity"):
		cpus = min(cpus, len(os.sched_getaffinity(0)))
	return max(1, min(cpus, 8 if os.name == "nt" else 12))


def wait_for_capacity(stopping):
	"""Optionally hold new work on busy shared hosts, outside the test's timeout."""
	limit = os.environ.get("SMK_TEST_MAX_LOAD")
	if limit and hasattr(os, "getloadavg"):
		try:
			limit = float(limit)
		except ValueError:
			return
		while not stopping() and os.getloadavg()[0] >= limit > 0:
			time.sleep(0.5)


def timings(pack):
	"""Read optional scheduling hints. A missing or stale entry never excludes a test."""
	try:
		with open(os.path.join(TESTS, "timings.json"), encoding="utf-8") as f:
			return json.load(f)[pack]
	except (OSError, ValueError, KeyError):
		return {}


def load_shard(loader, tests, pattern):
	"""unittest load_tests hook for files whose cases have independent fixtures."""
	import unittest
	part = os.environ.pop("SMK_UNIT_SHARD", "")
	if not part:
		return tests
	index, count = map(int, part.split("/"))

	def cases(suite):
		"""Flatten the loader's stable class and method order."""
		for case in suite:
			if isinstance(case, unittest.TestSuite):
				yield from cases(case)
			else:
				yield case

	return unittest.TestSuite(list(cases(tests))[index::count])


def free_port(avoid=(8765,)):
	"""Return a free TCP port on 127.0.0.1 that is not in AVOID."""
	while True:
		with socket.socket() as s:
			s.bind(("127.0.0.1", 0))
			port = s.getsockname()[1]
		if port not in avoid:
			return port


def temp_dir(prefix="kit-"):
	"""Create a temporary folder that is removed when the process ends, also after a failed run; return its path."""
	path = tempfile.mkdtemp(prefix=prefix)
	atexit.register(shutil.rmtree, path, ignore_errors=True)
	return path


# Every variable that names a state, cache, project, ledger or transcript folder (or file) that the kit or a host CLI reads.
FOLDER_ENVS = (
	"SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR", "CODEX_MASTER_DIR", "GEMINI_MASTER_DIR", "SESSION_MASTER_STATE_ROOT",
	"SESSION_MASTER_RAG_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_COPY", "SESSION_MASTER_SEARCH_PREFIX",
	"SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR", "GEMINI_PROJECT_DIR", "DEVIN_PROJECT_DIR",
	"SESSION_MASTER_PROJECT_ID", "AGENT_ROOT", "SMK_AGENT_WORK", "TASK_LOOP_WORK_DIR", "FEEDBACK_DIR", "WRITE_GATE_FLAG",
	"MASTER_LEDGER_FILE", "MASTER_QUESTIONS_FILE", "MASTER_TASKS_FILE", "SMK_QUEUE_DIR", "SMK_QUEUE_SETTINGS",
	"CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_HOME", "COPILOT_HOME", "KIMI_CODE_HOME", "OLLAMA_MODELS", "SESSION_MASTER_OLLAMA_MODELS",
	"CLAUDE_TRANSCRIPTS_DIR", "CODEX_TRANSCRIPTS_DIR", "GEMINI_TRANSCRIPTS_DIR", "GEMINI_CLI_TRANSCRIPTS_DIR", "ANTIGRAVITY_BRAIN_DIR",
	"SESSION_MASTER_CLAUDE_SESSIONS_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
)


def isolate_home(folder):
	"""Keep default and machine-wide state in the disposable test home, including for child CLIs."""
	os.environ["HOME"] = os.environ["USERPROFILE"] = folder
	for key in (*FOLDER_ENVS, "SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SMK_QUEUE_RUN"):
		os.environ.pop(key, None)
	for key in ("APPDATA", "LOCALAPPDATA"):	# Windows: the profile folders follow the test home
		if key in os.environ:
			os.environ[key] = os.path.join(folder, key)
	os.environ["SMK_TEST_ISOLATED"] = folder


# Each script that imports this file is isolated, whatever its name. The one that must see the caller's real state sets
# `sys.SMK_TEST_USES_REAL_STATE = True` before the import (an attribute of its process only: children are isolated again).
# A child of an isolated process keeps the home and state folders its parent gave it, unless it is a test file itself.
if not getattr(sys, "SMK_TEST_USES_REAL_STATE", False) and (
		os.path.basename(sys.argv[0]).startswith(("test-", "test_", "live_"))
		or not os.path.isdir(os.environ.get("SMK_TEST_ISOLATED", ""))):
	isolate_home(temp_dir("kit-test-home-"))


def _storage_command(*args):
	"""Run a native storage command outside the test process group."""
	return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
	                      stderr=subprocess.PIPE, timeout=300, start_new_session=True).stdout


@contextmanager
def _defer_storage_signals():
	"""Finish acquiring or releasing a mount before delivering a stop signal."""
	handlers, pending = {}, []
	if threading.current_thread() is threading.main_thread():
		for number in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
			handler = signal.getsignal(number)
			if handler != signal.SIG_IGN and number not in handlers:
				handlers[number] = handler
				signal.signal(number, lambda signum, frame: pending.append((signum, frame)))
	try:
		yield
	finally:
		for number, handler in handlers.items():
			signal.signal(number, handler)
		if pending:
			number, frame = pending[0]
			handler = handlers[number]
			if callable(handler):
				handler(number, frame)
			else:
				raise SystemExit(128 + number)


def _tmpfs_parent():
	"""Find a writable, executable tmpfs with room for test sandboxes (including container mounts)."""
	try:
		with open("/proc/self/mountinfo", encoding="utf-8") as stream:
			mounts = []
			for line in stream:
				left, right = line.split(" - ", 1)
				fields = left.split()
				path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
				mounts.append((path, right.split()[0], fields[5].split(",")))
	except (OSError, ValueError, IndexError):
		return None
	for candidate in (tempfile.gettempdir(), "/tmp", "/dev/shm"):
		path = os.path.realpath(candidate)
		covering = [m for m in mounts if os.path.commonpath((m[0], path)) == m[0]]
		if not covering:
			continue
		_, kind, options = max(covering, key=lambda m: len(m[0]))
		if kind == "tmpfs" and "noexec" not in options and "ro" not in options:
			try:
				if os.access(path, os.W_OK | os.X_OK) and shutil.disk_usage(path).free >= 256 * 1024**2:
					return path
			except OSError:
				pass
	return None


def _release_storage(command, retry):
	"""Release only a mount created by this run, retrying if the normal detach fails."""
	try:
		_storage_command(*command)
	except (OSError, subprocess.SubprocessError):
		try:
			_storage_command(*retry)
		except (OSError, subprocess.SubprocessError) as ex:
			print("WARNING: could not release test storage: %s" % ex, file=sys.stderr)
			return False
	return True


def _unmount_test_tmpfs(path):
	"""Remove the mount point only after the tmpfs has been unmounted."""
	if _release_storage(("umount", path), ("umount", "-l", path)):
		os.rmdir(path)


def _linux_test_storage(owned):
	"""Use an existing tmpfs, or try a private 2 GiB mount (no privilege escalation)."""
	parent = _tmpfs_parent()
	if parent:
		root = tempfile.mkdtemp(prefix="smk-ram-", dir=parent)
		owned.callback(shutil.rmtree, root, ignore_errors=True)
		return root
	root = tempfile.mkdtemp(prefix="smk-ram-")
	try:
		_storage_command("mount", "-t", "tmpfs", "-o", "size=2g,mode=0700,uid=%d,gid=%d,exec" %
		                 (os.getuid(), os.getgid()), "tmpfs", root)
	except (OSError, subprocess.SubprocessError):
		if os.path.ismount(root):
			_unmount_test_tmpfs(root)
		else:
			os.rmdir(root)
		raise
	owned.callback(_unmount_test_tmpfs, root)
	return root


def _mac_test_storage(owned):
	"""Attach a private 2 GiB RAM disk and find its actual volume mount point."""
	output = _storage_command("hdiutil", "attach", "-nomount", "ram://4194304")
	device = output.decode("utf-8", "replace").split()
	if not device or not re.fullmatch(r"/dev/disk\d+", device[0]):
		raise ValueError("hdiutil did not return a disk device")
	device = device[0]
	owned.callback(_release_storage, ("hdiutil", "detach", device), ("hdiutil", "detach", "-force", device))
	_storage_command("diskutil", "eraseVolume", "HFS+", "SMK-" + uuid.uuid4().hex[:12], device)
	try:
		info = plistlib.loads(_storage_command("diskutil", "info", "-plist", device))
	except (plistlib.InvalidFileException, ExpatError) as ex:
		raise ValueError("diskutil did not return volume information") from ex
	parent = info.get("MountPoint") if isinstance(info, dict) else None
	if not parent or not os.path.isabs(parent):
		raise ValueError("RAM disk has no mount point")
	root = tempfile.mkdtemp(prefix="smk-", dir=parent)
	owned.callback(shutil.rmtree, root, ignore_errors=True)
	return root


@contextmanager
def test_temp_storage(enabled):
	"""Opt into RAM-backed temp files for the lifetime of a runner and its children."""
	if not enabled:
		yield
		return
	owned = ExitStack()
	root = None
	previous = {key: os.environ.get(key) for key in ("TMPDIR", "TEMP", "TMP")}
	previous_cache = tempfile.tempdir
	try:
		with _defer_storage_signals():
			try:
				if sys.platform.startswith("linux"):
					root = _linux_test_storage(owned)
				elif sys.platform == "darwin":
					root = _mac_test_storage(owned)
				else:
					raise OSError("RAM-backed test storage is unavailable on this platform")
			except (OSError, ValueError, subprocess.SubprocessError) as ex:
				owned.close()
				print("WARNING: --tmpfs unavailable (%s), using normal temporary storage" % ex, file=sys.stderr)
			if root:
				os.environ.update({key: root for key in previous})
				tempfile.tempdir = root
				print("Using RAM-backed test storage: %s" % root, file=sys.stderr)
		yield
	finally:
		with _defer_storage_signals():
			if root:
				for key, value in previous.items():
					if value is None:
						os.environ.pop(key, None)
					else:
						os.environ[key] = value
				tempfile.tempdir = previous_cache
			owned.close()


def agent_env():
	"""The kit's rule for secrets in an environment, loaded from the checkout."""
	import importlib.util
	spec = importlib.util.spec_from_file_location("smk_test_agent_env", os.path.join(os.path.dirname(TESTS), "session-master-kit", "smk", "project", "agent_env.py"))
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def clean_env(**extra):
	"""Return os.environ without kit variables or provider project, state and index directory overrides, plus EXTRA."""
	env = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_", "SMK_AGENT_"))
	       and not k.endswith(("_MASTER_DIR", "_PROJECT_DIR", "_RAG_DIR"))}
	env.pop("AGENT_ROOT", None)
	env = agent_env().clean(env)[0]	# a failing test may print its environment
	# kept through the cleaning: without it a fixture's writes start a real server that outlives the fixture's folder
	env["SESSION_MASTER_SERVER"] = os.environ.get("SESSION_MASTER_SERVER", "off")
	env["SESSION_MASTER_WORK_ZONE"] = "off"	# fixtures write in the system temp folder; test-kit-work-folders.py tests the checks
	env.update(extra)
	return env


def fixture_env(root, **extra):
	"""Return a clean environment with a private home under the fixture's temporary root."""
	home = os.path.join(root, "home")
	os.makedirs(home, exist_ok=True)
	return clean_env(**dict({"HOME": home, "USERPROFILE": home}, **extra))


class Project:
	"""A temporary project with `proj`, `state`, `home` and a clean environment pointing the kit at them."""

	def __init__(self, prefix="kit-"):
		"""Create a temporary project and isolate its environment."""
		self.tmp = temp_dir(prefix)
		self.proj = os.path.join(self.tmp, "proj")
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(os.path.join(self.proj, ".claude"))
		self.env = fixture_env(self.tmp, CLAUDE_SESSION_PID=str(os.getpid()), CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=self.state,
		                       MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")

	def run(self, script, *args, **kw):
		"""Run the kit script SCRIPT (name or path) with ARGS in this project; see run_script for the options and the result."""
		kw.setdefault("env", self.env)
		kw.setdefault("cwd", self.proj)
		return run_script(script if os.path.isabs(script) else kit_path(script), *args, **kw)


def temp_project(prefix="kit-"):
	"""Return a new Project."""
	return Project(prefix)


def project_master(project, state, folder=None, config=None, providers=None, **attrs):
	"""Return a master stand-in for caller-owned temporary paths, with project fields derived from a real Project record."""
	folder = os.path.abspath(kit_dir(folder=folder))
	loader = kit_loader(kit_path("kit_loader", folder=folder))
	loader.install()
	from smk.project.record import Project as Record
	record = Record(os.path.abspath(project), folder, {} if config is None else config, os.path.abspath(state))
	p = loader.providers(folder) if providers is None else providers
	return SimpleNamespace(PROJECT_RECORD=record, PROJECT=record.path, REPO=record.path, STATE=record.state,
	                       CONFIG=record.config, PROJECTS=record.registry, KIT_DIR=record.kit_dir, KIT_REL=record.kit_rel, P=p, **attrs)


def run_script(script, *args, **kw):
	"""Run the Python file SCRIPT with ARGS in isolated mode; return (exit code, stdout, stderr) as text.

	Keywords: env, cwd, stdin (text), timeout (default 120 s)."""
	stdin = kw.get("stdin")
	r = subprocess.run([sys.executable, "-I", str(script)] + [str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   input=stdin.encode() if stdin is not None else None, env=kw.get("env"), cwd=kw.get("cwd"), timeout=kw.get("timeout", 600))
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def copy_kit(dest, src=None, skip=None):
	"""Copy the kit folder SRC (default: this checkout's) into DEST, merging into an existing DEST; return DEST.

	SKIP: file name patterns left out instead of the default ones (project-owned entries: plugins, briefs, configuration, caches)."""
	shutil.copytree(src or KIT, dest, ignore=shutil.ignore_patterns(*(_SKIP if skip is None else skip)), dirs_exist_ok=True)
	return dest


def copy_modules(dest, names, root=None):
	"""Copy the kit files NAMES (see kit_path) into the folder DEST, creating it; return DEST."""
	os.makedirs(dest, exist_ok=True)
	for name in names:
		shutil.copy2(kit_path(name, root), dest)
	return dest


def _loader_with(env, call, *args):
	"""Return CALL of the checkout's kit_loader with ARGS, computed for the environment ENV (default: this process)."""
	loader = load("kit_loader")
	if env is None:
		return getattr(loader, call)(*args)
	saved = dict(os.environ)
	try:
		os.environ.clear()
		os.environ.update(env)
		return getattr(loader, call)(*args)
	finally:
		os.environ.clear()
		os.environ.update(saved)


def kit_state(kit, env=None):
	"""Return the folder of the running files of the kit folder KIT, as a process with the environment ENV sees it."""
	return _loader_with(env, "kit_state", str(kit))


def side(file, suffix="", env=None):
	"""Return the place of the side file SUFFIX of the project file FILE, as a process with the environment ENV sees it."""
	file = os.path.realpath(str(file))
	return os.path.join(_loader_with(env, "side_folder", os.path.dirname(file)), os.path.basename(file) + suffix)


def kept(file, kind="hand-edit", env=None):
	"""Return the backups of KIND (hand-edit, pre-ledger, old) that the kit keeps of the project file FILE, oldest first."""
	folder, name = os.path.split(side(file, "." + kind + "-", env))
	return sorted(os.path.join(folder, n) for n in (os.listdir(folder) if os.path.isdir(folder) else ()) if n.startswith(name) and n.endswith(".bak"))


def write(path, data):
	"""Write DATA (str or bytes) to PATH, creating folders; return PATH."""
	folder = os.path.dirname(path)
	if folder:
		os.makedirs(folder, exist_ok=True)
	with open(path, "wb") as f:
		f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
	return path


def read(path):
	"""Return the text of PATH."""
	with open(path, encoding="utf-8") as f:
		return f.read()


def drop_ledger_database(ledger=None, state=None):
	"""Delete the SQLite index of the project ledger, as a user does to accept a ledger file edited or emptied by hand (the next
	command rebuilds it from the file). LEDGER: the database of that path in the kit loaded in this process; STATE: every
	database below the state folder of a kit run as a command."""
	paths = []
	store = sys.modules.get("smk.ledger.store")
	if ledger is not None and store is not None:
		db = store._database_for(str(ledger))
		paths += [db] if db else []
	if state is not None:
		folder = os.path.join(str(state), "ledger-store")
		paths += [os.path.join(folder, name) for name in os.listdir(folder) if name.endswith(".sqlite")] if os.path.isdir(folder) else []
	for db in paths:
		for name in (db, db + "-journal", db + "-wal", db + "-shm"):
			if os.path.exists(name):
				os.remove(name)


def _isolate_direct_test():
	"""Give directly invoked default files the same private fallback home and temp directory as the runner."""
	if os.path.dirname(os.path.abspath(sys.argv[0])) != os.path.join(TESTS, "default") or os.environ.get("SMK_TEST_SANDBOX"):
		return
	root = temp_dir("smkt-direct-")
	tmp = os.path.join(root, "tmp")
	os.mkdir(tmp)
	env = fixture_env(root, TMPDIR=tmp, TEMP=tmp, TMP=tmp, SMK_TEST_SANDBOX=root)
	os.environ.clear()
	os.environ.update(env)
	tempfile.tempdir = tmp


_isolate_direct_test()

#!/usr/bin/env python3
"""Compiled-code cache of kit_loader.py (any OS, Python 3.8+, stdlib only), temporary projects only: cache folder with its own ignore
file and no __pycache__, second start from the cache, a changed source of the same size and time takes effect at once (module, part
of master.py, plugin), damaged cache files, a folder that cannot be written and a failing write compile silently, plugins/ untouched,
installer empties the cache, dry runs leave everything else unchanged, copies and the state folder search ignore the cache, the same
_kit_loader() in every file.
Usage: python3 -I test-kit-compiled-cache.py KIT_PROJECT_ROOT"""
import ast
import atexit
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kit266-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
PR = os.path.join(T, "proj")
KIT = os.path.join(PR, "session-master-kit")
CACHE = os.path.join(KIT, ".state", "pycache")
MASTER = os.path.join(KIT, "master.py")
SKIP = shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".state", "plugins", "session-master-config.json")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	fails += not cond


def run(script, *args, project=PR, flags=("-I",)):
	"""Run a kit script in PROJECT -> (exit code, stdout, stderr)."""
	env = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE"))}
	env.update(CLAUDE_PROJECT_DIR=project, CLAUDE_MASTER_DIR=os.path.join(T, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
	           MASTER_NO_BUILD_CHECK="1", SESSION_MASTER_NO_TASK_LOOP="1", PYTHONIOENCODING="utf-8", HOME=os.path.join(T, "home"))
	p = subprocess.run([sys.executable] + list(flags) + [script] + list(args), cwd=project, env=env, stdin=subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
	return p.returncode, p.stdout, p.stderr


def read(path):
	"""Bytes of a file."""
	with open(path, "rb") as f:
		return f.read()


def write(path, data):
	"""Write bytes to a file."""
	with open(path, "wb") as f:
		f.write(data)


def snap(root, skip_cache=True):
	"""{relative path: bytes} of all files below ROOT, without the cache folder when SKIP_CACHE."""
	return {os.path.relpath(os.path.join(r, f), root): read(os.path.join(r, f)) for r, _, fs in os.walk(root) for f in fs
	        if not (skip_cache and os.path.join(".state", "pycache") in r)}


def pycaches():
	"""All __pycache__ folders of the project."""
	return [r for r, _, _ in os.walk(PR) if os.path.basename(r) == "__pycache__"]


def swap(path, old, new):
	"""Replace OLD by NEW (same length) in PATH and restore its modification time: size and time stay the same."""
	st, text = os.stat(path), read(path)
	assert len(old) == len(new) and old in text, path
	write(path, text.replace(old, new))
	os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def loader(path=None):
	"""A fresh instance of kit_loader.py."""
	sp = importlib.util.spec_from_file_location("kl_test", path or os.path.join(KIT, "kit_loader.py"))
	mod = importlib.util.module_from_spec(sp)
	sp.loader.exec_module(mod)
	return mod


sys.dont_write_bytecode = True	# this test loads kit_loader.py with the standard loader
shutil.copytree(SRC, PR, ignore=SKIP)
os.makedirs(os.path.join(T, "home"))
PLUG = os.path.join(KIT, "plugins")
os.makedirs(PLUG)
write(os.path.join(PLUG, "demo.py"), b'def register(api):\n\tapi.command("demo-say", lambda args: print("word-one"))\n')

# cache folder and second start
before = snap(PR)
rc1, out1, err1 = run(MASTER, "demo-say")
names = sorted(os.listdir(CACHE)) if os.path.isdir(CACHE) else []
tag = sys.implementation.cache_tag
ok(rc1 == 0 and "word-one" in out1 and any(n.startswith("platform_compat.py." + tag) for n in names)
   and any(n.startswith("plugins.demo.py.") for n in names) and any(n.startswith("providers.claude.py.") for n in names),
   "first start fills .state/pycache (modules, providers, plugin): %d files" % len(names))
ok(".gitignore" in names and read(os.path.join(CACHE, ".gitignore")) == b"*\n" and not any(n.endswith((".py", ".pyc", ".tmp")) for n in names),
   "the cache folder has its own ignore file and no source-like or temporary names")
ok(snap(PR) == before and not pycaches(), "nothing else in the project changed, no __pycache__, plugins/ untouched")
ids = {n: os.stat(os.path.join(CACHE, n)).st_mtime_ns for n in names}
rc2, out2, err2 = run(MASTER, "demo-say")
ok((rc2, out2, err2) == (rc1, out1, err1) and {n: os.stat(os.path.join(CACHE, n)).st_mtime_ns for n in os.listdir(CACHE)} == ids,
   "the second start gives the same output and writes nothing")
KL = loader()
hits = []
real = KL._Loader.source_to_code
KL._Loader.source_to_code = lambda self, *a, **k: hits.append(a) or real(self, *a, **k)
KL.code(os.path.join(KIT, "platform_compat.py"))
ok(not hits, "an unchanged file is not compiled again")
for n in ("write-gate-hook.py", "reread-guard-hook.py", "agent-brief-hook.py", "main-context-hook.py", "context-cap-hook.py", "statusline.py"):
	run(os.path.join(KIT, n))
ok(not pycaches() and snap(PR) == before, "hook scripts and the status line leave no __pycache__ in the kit folder")

# changed source, same size and same time
swap(os.path.join(PLUG, "demo.py"), b"word-one", b"word-two")
ok("word-two" in run(MASTER, "demo-say")[1], "a plugin changed with the same size and time takes effect at once")
M1 = os.path.join(KIT, "mod_a.py")
write(M1, b"VALUE = 1\n")
a = KL.load("mod_a", M1).VALUE
swap(M1, b"1", b"2")
ok((a, KL.load("mod_a", M1).VALUE) == (1, 2), "a module changed with the same size and time takes effect at once")
PART = os.path.join(KIT, "master_state.py")
part = read(PART)
write(PART, part + b"\nprint('part-one')\n")
p1 = run(MASTER, "version")[1]
swap(PART, b"part-one", b"part-two")
p2 = run(MASTER, "version")[1]
ok("part-one" in p1 and "part-two" in p2 and "part-one" not in p2, "a part of master.py changed with the same size and time takes effect at once")
write(PART, part)
swap(os.path.join(PLUG, "demo.py"), b"word-two", b"word-one")

# damaged cache files
good = run(MASTER, "demo-say")
files = [os.path.join(CACHE, n) for n in os.listdir(CACHE) if n.endswith(".bin")]
for what, damage in (("empty", lambda d: b""), ("cut", lambda d: d[:len(d) // 2]), ("garbage", lambda d: b"\xff" * 50),
                     ("one changed byte", lambda d: d[:-20] + bytes([d[-20] ^ 1]) + d[-19:])):
	for f in files:
		write(f, damage(read(f)))
	res = run(MASTER, "demo-say")
	ok(res == good and all(len(read(f)) > 100 for f in files if os.path.basename(f).startswith(("platform_compat", "plugins.demo"))),
	   "damaged cache files (%s): same output, files written again" % what)
other = [f for f in files if os.path.basename(f).startswith("platform_compat")][0]
write(os.path.join(CACHE, os.path.basename(other).replace("platform_compat", "mod_a")), read(other))
ok(KL.load("mod_a", M1).VALUE == 2, "a cache file made for another source is not used")

# folder that cannot be written, failing writes
shutil.rmtree(os.path.join(KIT, ".state"))
write(os.path.join(KIT, ".state"), b"")	# a file in place of the folder: works for every user and OS
ok(run(MASTER, "demo-say") == good, "no cache folder possible: same output, no message")
os.unlink(os.path.join(KIT, ".state"))
if os.name != "nt" and os.geteuid() != 0:
	os.makedirs(CACHE)
	os.chmod(CACHE, 0o500)
	ok(run(MASTER, "demo-say") == good and os.listdir(CACHE) == [], "read-only cache folder: same output, no message")
	os.chmod(CACHE, 0o700)
	os.rmdir(CACHE)
else:
	print("SKIP read-only cache folder (administrator or Windows)")


class FullDisk:
	"""File object whose write fails like on a full disk."""

	def __init__(self, *a, **k):
		"""Create the file and keep it open."""
		self.f = open(*a, **k)

	def __enter__(self):
		"""Return the object itself."""
		return self

	def __exit__(self, *a):
		"""Close the file."""
		self.f.close()

	def read(self):
		"""Read from the real file."""
		return self.f.read()

	def write(self, data):
		"""Write a part, then fail."""
		self.f.write(data[:len(data) // 2 if len(data) > 9 else 0])
		raise OSError(28, "No space left on device")


KL.open = FullDisk
full = [KL.load("mod_a", M1).VALUE for _ in range(2)]
del KL.open
full += [KL.load("mod_a", M1).VALUE for _ in range(2)]
ok(full == [2] * 4 and read(os.path.join(CACHE, ".gitignore")) == b"*\n", "full disk: the module loads, the files written in part are not used and are completed later")
shutil.rmtree(CACHE)
os.makedirs(CACHE)
run(MASTER, "version", flags=("-I", "-B"))
ok(len(os.listdir(CACHE)) > 2 and not pycaches(), "python3 -B (always set in Apple's python3) uses the cache")
shutil.rmtree(CACHE)
os.makedirs(CACHE)

# what is cached
OUT = os.path.join(T, "outside.py")
write(OUT, b"VALUE = 3\n")
ok(KL.load("outside", OUT).VALUE == 3 and not os.listdir(CACHE), "a file outside the kit folder is not cached")
PKG = os.path.join(T, "session_master_kit")
shutil.copytree(KIT, PKG, ignore=SKIP)
res = run(os.path.join(PKG, "master.py"), "version")
ok(res[0] == 0 and not os.path.exists(os.path.join(PKG, ".state")) and snap(PKG) == snap(PKG, False), "a kit folder with another name gets no cache")

# state folder search, copies
run(MASTER, "version")
ok(os.listdir(os.path.join(KIT, ".state")) == ["pycache"], "the cache does not turn .state into a state folder")
res = run(MASTER, "copy", "job-a", "--dest", os.path.join(T, "copy-a"))
ok(res[0] == 0 and os.path.isfile(os.path.join(T, "copy-a", "session-master-kit", "kit_loader.py"))
   and not os.path.exists(os.path.join(T, "copy-a", "session-master-kit", ".state", "pycache")), "copy leaves the cache out: %s" % res[2][:200])

# installer
P2 = os.path.join(T, "target")
os.makedirs(os.path.join(P2, "docs"))
KM = os.path.join(KIT, "master.py")
h0 = snap(P2, False)
res = run(KM, "install", P2, "--dry-run")
ok(res[0] == 0 and snap(P2, False) == h0, "install --dry-run into a new project writes nothing")
res = run(KM, "install", P2)
K2 = os.path.join(P2, "session-master-kit")
C2 = os.path.join(K2, ".state", "pycache")
ok(res[0] == 0 and os.path.isfile(os.path.join(K2, "kit_loader.py")) and not os.path.exists(C2), "install copies the loader and no cache")
run(os.path.join(K2, "master.py"), "version", project=P2)
write(os.path.join(C2, "old.py.bin"), b"x")
h1 = snap(P2, False)
res = run(KM, "install", P2, "--dry-run")
ok(res[0] == 0 and snap(P2, False) == h1, "install --dry-run over an installed kit changes nothing, the cache included")
res = run(KM, "install", P2)
ok(res[0] == 0 and not os.path.exists(C2), "an update empties the cache")

# the bootstrap function
copies, missing = {}, []
for r, ds, fs in os.walk(os.path.join(SRC, "session-master-kit")):
	ds[:] = [d for d in ds if d not in ("plugins", ".state", "__pycache__")]
	for f in fs:
		if f.endswith(".py"):
			text = read(os.path.join(r, f)).decode("utf-8")
			for node in ast.parse(text).body:
				if isinstance(node, ast.FunctionDef) and node.name == "_kit_loader":
					body = ast.dump(node)
					copies.setdefault(body, []).append(os.path.relpath(os.path.join(r, f), SRC))
			if "def _load_platform_compat" in text:
				missing.append(f)
ok(not missing and sorted(len(v) for v in copies.values())[:-1] == [1] and [v for v in copies.values() if len(v) == 1][0][0].endswith("__init__.py"),
   "_kit_loader() is the same in every file (providers/ looks one folder up), no other platform_compat loader: %s" % [len(v) for v in copies.values()])
ok(not pycaches(), "no __pycache__ after all runs")

print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)

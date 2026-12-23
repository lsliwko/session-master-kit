#!/usr/bin/env python3
"""Is the compiled build older than its sources? (generic; wrap it in the demo scripts)

  python3 -I build-stale.py --src DIR [--src DIR ...] --out DIR [--ext .java,.kt] [--stamp .build-stamp] [--skip bin,backup] [--list N]

Build time = mtime of OUT/<stamp> (the build script touches it when a build finished), else the newest file under OUT.
Prints one line and exits 0 = FRESH, 1 = STALE (a source file is newer than the build, or OUT is missing/empty). Reads timestamps only.
9.6.0: when STALE, also one line per RUNNING agent of the master.py registry next to this file: "WAIT for agent X" (its status file
or brief names a newer file: it is still editing them, do not compile) or "NOTE: RUNNING code agent X". --no-agents turns it off.
"""
import os
import sys

try:
	sys.stdout.reconfigure(encoding="utf-8", errors="replace")	# cp1252 consoles
except Exception:
	pass


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_kit_loader()	# Python 3.12+ gate


def newest(root, exts, skip):
	"""Return ((newest mtime, its path), file count, [(mtime, path) of every file]) for the source files under ROOT with the given extensions."""
	best = (0.0, None)
	count = 0
	newer = []
	for d, dirs, files in os.walk(root):
		dirs[:] = [x for x in dirs if x not in skip]
		for f in files:
			if exts and not f.endswith(exts):
				continue
			p = os.path.join(d, f)
			try:
				m = os.path.getmtime(p)
			except OSError:
				continue
			count += 1
			if m > best[0]:
				best = (m, p)
			newer.append((m, p))
	return best, count, newer


def main():
	"""Parse the arguments and print OK / STALE / WAIT for the build output; exit 1 when the build is stale."""
	a = sys.argv[1:]
	srcs, out, exts, stamp, skip, lst = [], None, (".java",), ".build-stamp", {".git", ".smk", "node_modules", "bin", "build", "target", "__pycache__"}, 3
	agents = True
	while a:
		k = a.pop(0)
		if k == "--no-agents": agents = False
		elif k == "--src": srcs.append(a.pop(0))
		elif k == "--out": out = a.pop(0)
		elif k == "--ext": exts = tuple(x if x.startswith(".") else "." + x for x in a.pop(0).split(","))
		elif k == "--stamp": stamp = a.pop(0)
		elif k == "--skip": skip |= set(a.pop(0).split(","))
		elif k == "--list": lst = int(a.pop(0))
		else: sys.exit(__doc__)
	if not srcs or not out:
		sys.exit(__doc__)
	if not os.path.isdir(out):
		print(f"STALE no build ({out} missing)")
		sys.exit(1)
	sp = os.path.join(out, stamp)
	if os.path.exists(sp):
		build, how = os.path.getmtime(sp), "stamp"
	else:
		(build, _), n, _ = newest(out, (), set())
		how = "newest file"
		if not n:
			print(f"STALE no build ({out} empty)")
			sys.exit(1)
	stale = []
	nsrc = 0
	for s in srcs:
		_, n, lst_ = newest(s, exts, skip)
		nsrc += n
		stale += [(m, p) for m, p in lst_ if m > build]
	if not stale:
		print(f"FRESH {nsrc} source files, none newer than the build ({how})")
		sys.exit(0)
	stale.sort(reverse=True)
	names = ", ".join(f"{os.path.basename(p)} (+{int((m - build) / 60)} min)" for m, p in stale[:lst])
	print(f"STALE {len(stale)} source file(s) newer than the build ({how}): newest {names}")
	if agents:
		who_edits([p for m, p in stale])
	sys.exit(1)


def who_edits(paths):
	"""9.6.0: RUNNING agents (master.py registry next to this file) whose
	status file or brief names one of the newer files -> "WAIT for agent X"; other RUNNING code agents -> "NOTE". Best effort."""
	try:
		import importlib.util
		spec = _kit_loader().spec("session_master", os.path.join(os.path.dirname(os.path.abspath(__file__)), "master.py"))
		m = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(m)
		m.attach_facade(m)
		rows = m.code_agents(paths, m.PROJECTS.current() if m.PROJECTS else None)
	except Exception:
		return
	for a, kind, n in rows:
		if kind == "touch":
			print(f"WAIT for agent {a}: RUNNING and its status/brief names {', '.join(n)}; do not compile the shared build until it finishes")
		else:
			print(f"NOTE: RUNNING code agent {a} ({', '.join(n)}): a build now may compile its half-done edits")


main()

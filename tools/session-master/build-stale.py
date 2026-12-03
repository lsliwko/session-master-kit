#!/usr/bin/env python3
"""Is the compiled build older than its sources? (generic; AOF: tools/demo-build.sh wraps it for the demo scripts)

  python3 -I build-stale.py --src DIR [--src DIR ...] --out DIR [--ext .java,.kt] [--stamp .build-stamp] [--skip bin,AOF-BAK] [--list N]

Build time = mtime of OUT/<stamp> (the build script touches it when a build finished), else the newest file under OUT.
Prints one line and exits 0 = FRESH, 1 = STALE (a source file is newer than the build, or OUT is missing/empty). Reads timestamps only.
"""
import os
import sys


def newest(root, exts, skip):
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
	a = sys.argv[1:]
	srcs, out, exts, stamp, skip, lst = [], None, (".java",), ".build-stamp", {".git", "node_modules", "bin", "build", "target", "__pycache__"}, 3
	while a:
		k = a.pop(0)
		if k == "--src": srcs.append(a.pop(0))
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
	sys.exit(1)


main()

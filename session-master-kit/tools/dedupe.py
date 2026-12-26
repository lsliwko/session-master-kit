#!/usr/bin/env python3
"""Free disk space without deleting anything: identical files become copy-on-write clones of one file (macOS, APFS).

dedupe.py [--write] [--min-kb 256] [--days 1] [--keep PATH]... [FOLDER]... [--source FOLDER]...
  FOLDER   only files in here are replaced (default: the setting "dedupe": {"folders": [...]}, relative to the project)
  --source files in here may serve as the original, but are never touched
  default is a dry run; --write replaces. --keep PATH skips a folder; files changed in the last --days days are skipped.
Each clone is an independent file: editing one never changes another. Every pair is compared byte by byte right before the swap,
mode and times stay, the swap is atomic. Skipped: hard links, symlinks, other volumes, files that changed meanwhile, .git and the
folder names of the setting "dedupe": {"skip": [...]}. On another system or file system: a SKIP line."""
import argparse
import collections
import errno
import filecmp
import hashlib
import os
import shutil
import stat
import sys
import time

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.dirname(KIT)
CANNOT = {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}


def settings():
	"""The "dedupe" settings of the project."""
	sys.dont_write_bytecode = True
	if KIT not in sys.path:
		sys.path.insert(0, KIT)
	from smk.project import config
	own = config.load_config(PROJECT, KIT).get("dedupe")
	return own if isinstance(own, dict) else {}


def compat():
	"""The kit's module of the calls that differ between systems."""
	sys.dont_write_bytecode = True
	if KIT not in sys.path:
		sys.path.insert(0, KIT)
	from smk.base import platform_compat
	return platform_compat


def clone(src, dst):
	"""DST becomes a copy-on-write clone of SRC."""
	compat().clone_or_raise(src, dst)


def files(top, keep, skip):
	"""(path, stat) of the regular files below TOP with one name."""
	for d, ds, fs in os.walk(top):
		ds[:] = [x for x in ds if x not in skip and os.path.join(d, x) not in keep]
		for f in fs:
			p = os.path.join(d, f)
			try:
				st = os.lstat(p)
			except OSError:
				continue
			if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
				yield p, st


def sha(p, n=0):
	"""Digest of the file P, of its first N bytes only with N."""
	h = hashlib.sha256()
	with open(p, "rb") as f:
		if n:
			h.update(f.read(n))
		else:
			for b in iter(lambda: f.read(1 << 20), b""):
				h.update(b)
	return h.digest()


def split(paths, key):
	"""The groups of two or more PATHS with the same KEY."""
	g = collections.defaultdict(list)
	for p in paths:
		try:
			g[key(p)].append(p)
		except OSError:
			pass
	return [v for v in g.values() if len(v) > 1]


def swap(src, dst, st):
	"""Replace DST by a clone of SRC; False when DST changed or differs."""
	tmp = dst + ".clone-tmp"
	if os.path.lexists(tmp):
		raise OSError(errno.EEXIST, "a file with the temporary name is there", tmp)
	try:
		clone(src, tmp)
		if not filecmp.cmp(tmp, dst, shallow=False):
			return False
		shutil.copystat(dst, tmp)
		now = os.lstat(dst)
		if (now.st_mtime_ns, now.st_size, now.st_ino) != (st.st_mtime_ns, st.st_size, st.st_ino):
			return False
		compat().replace_atomic(tmp, dst)
		return True
	finally:
		if os.path.lexists(tmp):
			os.remove(tmp)


def main(argv=None):
	"""Report or replace the identical files."""
	a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	a.add_argument("folders", nargs="*")
	a.add_argument("--source", action="append", default=[])
	a.add_argument("--keep", action="append", default=[])
	a.add_argument("--min-kb", type=int, default=256)
	a.add_argument("--days", type=float, default=1)
	a.add_argument("--write", action="store_true")
	o = a.parse_args(argv)
	if not compat().supports_tree_clone():
		print("SKIP: dedupe needs the copy-on-write clones of macOS (APFS)")
		return 0
	conf = settings()

	def full(names, base=None):
		"""Real paths of NAMES, relative ones below BASE or the current folder."""
		return [os.path.realpath(os.path.join(base or os.getcwd(), os.path.expanduser(str(x)))) for x in names]

	own = full(o.folders) if o.folders else full(conf.get("folders") or [], PROJECT)
	if not own:
		a.error('name a folder, or set "dedupe": {"folders": [...]}')
	missing = [t for t in own if not os.path.isdir(t)]
	if missing:
		a.error("not a folder: " + ", ".join(missing))
	keep, skip = set(full(o.keep)), {".git"} | {str(x) for x in conf.get("skip") or []}
	young = time.time() - o.days * 86400
	stats, by = {}, collections.defaultdict(list)
	for top in own + full(o.source):
		for p, st in files(top, keep, skip):
			if st.st_size >= o.min_kb * 1024 and p not in stats:
				stats[p] = st
				by[st.st_size, st.st_dev].append(p)

	def mine(p):
		"""True when P lies in a folder whose files may be replaced."""
		return any(p.startswith(t.rstrip(os.sep) + os.sep) for t in own)

	free0, n, size, errors = shutil.disk_usage(own[0]).free, 0, 0, 0
	for paths in by.values():
		if len(paths) < 2 or not any(mine(p) for p in paths):
			continue
		for g1 in split(paths, lambda p: sha(p, 65536)):
			for g in split(g1, sha):
				g.sort(key=lambda p: (mine(p), stats[p].st_mtime_ns, p))	# the original: a source file, else the oldest
				for p in g[1:]:
					if not mine(p) or stats[p].st_mtime > young:
						continue
					try:
						if o.write and not swap(g[0], p, stats[p]):
							continue
					except OSError as e:
						if e.errno in CANNOT:
							print("SKIP: the file system cannot clone files (APFS can): %s" % p)
							return 0
						errors += 1
						sys.stderr.write("skipped %s: %s\n" % (p, e))
						continue
					n += 1
					size += stats[p].st_size
	print("%s: %d files, %.1f GB identical, %d errors; free space %.1f -> %.1f GB" % (
		"cloned" if o.write else "dry run", n, size / 1e9, errors, free0 / 1e9, shutil.disk_usage(own[0]).free / 1e9))
	return 1 if errors else 0


if __name__ == "__main__":
	sys.exit(main())

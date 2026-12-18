"""Read-only content audit and explicit maintenance of inactive cache trees."""
import fnmatch
import hashlib
import os
from pathlib import Path
import shutil
import stat

from smk.base import platform_compat as PC


def _raise(error):
	"""Incomplete scans cannot establish that a folder is disposable."""
	raise error


def files(root, excluded=()):
	"""Walk regular files without following links, mounts or registered subtrees."""
	root = Path(root)
	if not root.is_dir() or root.resolve() != root or os.path.ismount(root):
		raise ValueError(f"unsafe folder {root}")
	seen = 0
	for folder, dirs, names in os.walk(root, onerror=_raise):
		base = Path(folder)
		seen += len(dirs) + len(names)
		if seen > 300000:
			raise ValueError("artifact scan limit reached")
		for name in dirs[:]:
			path = base / name
			if path.is_symlink() or path in excluded:
				dirs.remove(name)
			elif os.path.ismount(path) or path.resolve() != path:
				raise ValueError(f"unsafe subtree {path}")
			elif name == ".git":
				dirs.remove(name)
		for name in names:
			path = base / name
			st = path.lstat()
			if stat.S_ISREG(st.st_mode) and path.resolve() == path:
				yield path, st


def digest(path):
	"""Hash a regular file without following a replacement link."""
	h = hashlib.sha256()
	with PC.picture_path(str(path)) as stream:
		for chunk in iter(lambda: stream.read(131072), b""):
			h.update(chunk)
	return h.digest()


class Audit:
	"""Index matching repository files once per sweep and compare artifacts by content."""

	def __init__(self, master, copies):
		"""Limit comparisons to configured project sources and small matching files."""
		self.master = master
		cfg = master.CONFIG.get("work_sweep") or {}
		self.cfg = cfg if isinstance(cfg, dict) else {}
		self.excluded = {Path(c["path"]).resolve() for c in copies.values() if c.get("path")}
		self.sources = None

	def scan(self, path):
		"""Return (relative file, matching project file or None) for every candidate."""
		patterns = self.cfg.get("artifact_patterns", ["*.py", "*.sh", "*.ps1", "*.prompt", "prompt*.md"])
		roots = self.cfg.get("source_roots", ["tools", "docs"])
		mb = self.cfg.get("artifact_max_mb", 2)
		if (not isinstance(patterns, list) or not isinstance(roots, list)
		    or not all(isinstance(p, str) and p for p in patterns + roots)
		    or type(mb) not in (int, float) or not 0 < mb < float("inf")):
			raise ValueError("invalid work_sweep artifact configuration")
		limit = mb * 1048576
		work = Path(path)
		matches = []
		for item, st in files(work, self.excluded):
			if not any(fnmatch.fnmatchcase(item.name.lower(), pat.lower()) for pat in patterns):
				continue
			if self.sources is None:
				self.sources = self._index(roots, limit)
			match = None
			if st.st_size <= limit and st.st_nlink == 1:
				candidates = self.sources.get(st.st_size, ())
				checksum = digest(item) if candidates else None
				for candidate in candidates:
					if candidate != item and digest(candidate) == checksum:
						match = candidate
						break
			matches.append((item.relative_to(work).as_posix(), match))
		return matches

	def _index(self, roots, limit):
		"""Group potential matches by size before reading file contents."""
		project = Path(self.master.PROJECT).resolve()
		index = {}
		excluded = self.excluded | {Path(self.master.STATE).resolve(), Path(self.master._work_root()).resolve()}
		for name in roots:
			root = project / name
			if project not in root.parents or root.resolve() != root or any(p == root or p in root.parents for p in excluded):
				raise ValueError(f"invalid artifact source root {name}")
			if root.exists():
				for path, st in files(root, excluded):
					if st.st_size <= limit and st.st_nlink == 1:
						index.setdefault(st.st_size, []).append(path)
		return index

	def protect(self, path):
		"""Preserve unique artifacts unless the normal results save already covers them."""
		try:
			unique = {name for name, match in self.scan(path) if not match}
			if unique:
				results = self.master._submod("job_results")
				_, limit, _, _, patterns = results.settings()
				unique.difference_update(name for name, _ in results._selected(Path(path), limit, patterns))
			if unique:
				return "unarchived artifact: " + min(unique)
		except (ValueError, OSError) as exc:
			return "artifact audit incomplete: " + str(exc)


def _identity(st):
	"""Capture both identity and change indicators for a final race check."""
	return st.st_dev, st.st_ino, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _clone(src, dst, first, second):
	"""Replace only a verified duplicate with an independent copy-on-write clone."""
	from smk.session import home
	folder = Path(home.P.temp_folder(home.PROJECT, "clone", dir=str(dst.parent)))
	try:
		stage = folder / "clone"
		if not PC.clone_file(str(src), str(stage)):
			return False
		shutil.copystat(dst, stage, follow_symlinks=False)
		if (PC.clone_metadata(stage) != PC.clone_metadata(dst) or digest(stage) != digest(dst)
		    or _identity(src.lstat()) != first or _identity(dst.lstat()) != second):
			return False
		PC.replace_atomic(stage, dst)
		return True
	finally:
		shutil.rmtree(folder, ignore_errors=True)


def dedupe(roots, dry, out):
	"""Compare inactive files and count logical duplicate bytes, never estimated physical savings."""
	seen = {}
	count = size = cloned = 0
	for root, excluded in roots:
		for path, st in files(root, excluded):
			if st.st_nlink != 1 or not st.st_size:
				continue
			key = (st.st_dev, st.st_size, PC.clone_metadata(path), digest(path))
			identity = _identity(st)
			if key not in seen:
				seen[key] = path, identity
				continue
			src, first = seen[key]
			if src == path:
				continue
			count += 1
			size += st.st_size
			if not dry and _clone(src, path, first, identity):
				cloned += 1
	out(f"{count} duplicate file(s), {size} logical bytes, {cloned} cloned")

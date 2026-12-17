"""Save job artifacts before cleanup and expire old result folders."""
import difflib
import fnmatch
import hashlib
import math
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import sys
import time

M = globals().get("M")
MIB = 1024 * 1024
REQUIRED = ("report.md", "brief.md", "*.patch", "*.diff")
DEFAULT_PATTERNS = ("*.md", "*.markdown", "*.txt", "*.rst", "*.json", "*.csv", "*.tsv", "*.log")
MARKER = ".smk-results"
COPY_PATCH = "unmerged.patch"
USAGE = "usage: master.py results [JOB]"


def settings():
	"""Return the results root, byte limits, retention days and extra patterns."""
	conf = M.CONFIG.get("results")
	conf = conf if isinstance(conf, dict) else {}

	def number(key, default):
		"""Return a finite nonnegative numeric setting or its default."""
		n = conf.get(key)
		return n if isinstance(n, (int, float)) and not isinstance(n, bool) and 0 <= n < math.inf else default

	d = conf.get("dir")
	root = Path(M.PROJECT, os.path.expanduser(os.path.expandvars(d))) if isinstance(d, str) and d else Path(M.STATE, "results")
	patterns = conf.get("patterns")
	patterns = tuple(p for p in patterns if isinstance(p, str)) if isinstance(patterns, list) else DEFAULT_PATTERNS
	return root.resolve(), int(number("max_file_mb", 2) * MIB), int(number("max_job_mb", 16) * MIB), number("keep_days", 30), patterns


def _component(name):
	"""Validate a single portable, literal path component."""
	return (bool(name) and name.rstrip(". ") == name and not PureWindowsPath(name).is_reserved()
	        and not any(ord(c) < 32 or c in '/\\:<>"|?*' for c in name))


def _private(parts):
	"""Detect private names in path components and their successive stems."""
	qp = M._submod("question_paths")
	for part in parts:
		while part:
			if qp._private_part(part) or part.lower() in ("key", "keys"):
				return True
			stem = Path(part).stem
			if stem == part:
				break
			part = stem
	return False


def _regular(root, rel):
	"""Return the regular file at REL only if every component stays within ROOT."""
	p = root
	parts = rel.split("/")
	for i, part in enumerate(parts):
		p = p / part
		st = p.lstat()
		if stat.S_ISLNK(st.st_mode) or p.resolve() != p:
			return None
		if i < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
			return None
	return p if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else None


def _read(path, limit):
	"""Return file bytes if they fit within the byte limit, or None."""
	if path.stat().st_size > limit:
		return None
	with M.PC.picture_path(str(path)) as f:
		data = f.read(limit + 1)
	return data if len(data) <= limit else None


def _selected(work, limit, patterns):
	"""Yield bounded result files, with explicit paths taking precedence."""
	explicit = set()
	try:
		index = _regular(work, "RESULTS")
	except FileNotFoundError:
		index = None
	if index is not None:
		data = _read(index, limit)
		if data is None:
			raise ValueError("RESULTS exceeds results.max_file_mb")
		explicit = {line.strip().replace("\\", "/") for line in data.decode("utf-8-sig").splitlines() if line.strip()}
	auto = {p.name for p in work.iterdir() if p.name != "RESULTS" and
	        any(fnmatch.fnmatchcase(p.name.lower(), pat.lower()) for pat in REQUIRED + patterns)}
	for rel in sorted(auto | explicit):
		parts = rel.split("/")
		if not all(map(_component, parts)) or _private(parts):
			continue
		path = _regular(work, rel)
		if path is None:
			continue
		data = _read(path, limit)
		required = rel in explicit or any(fnmatch.fnmatchcase(rel.lower(), pat) for pat in REQUIRED)
		if data is None:
			if required:
				raise ValueError(f"{rel} exceeds results.max_file_mb")
			continue
		if not required:
			try:
				if M._submod("question_paths")._BINARY_CONTROLS.search(data.decode("utf-8")):
					continue
			except UnicodeError:
				continue
		yield rel, data


def _patch_path(prefix, rel):
	"""Quote Git-style patch paths containing spaces or non-printing bytes."""
	raw = (prefix + rel).encode("utf-8", "surrogateescape")
	if all(32 < c < 127 and c not in b'"\\' for c in raw):
		return raw
	return b'"' + b"".join(bytes((c,)) if 32 <= c < 127 and c not in b'"\\' else b"\\%03o" % c for c in raw) + b'"'


def _copy_patch(cm, job, info, changes, limit):
	"""Build a bounded unified patch from the recorded base and copy bytes."""
	patch = bytearray()
	files = info["manifest"]["files"]
	for ch in changes:
		rel, kind = ch["path"], ch["kind"]
		parts = rel.split("/")
		if _private(parts):
			continue
		if not all(map(_component, parts)):
			raise ValueError(f"cannot save copy path {rel!r}")
		old_sha, old_mode = (files[rel][0], files[rel][3]) if kind != "A" else (None, 0)
		mode = ch["mode"]
		a, b = _patch_path("a/", rel), _patch_path("b/", rel)
		patch.extend(b"diff --git %s %s\n" % (a, b))
		# Git patches distinguish the executable bit. Other permission changes need the original folder.
		if kind == "M" and old_mode != mode and (old_mode ^ mode) & ~0o111:
			raise ValueError(f"cannot preserve the permission change of {rel} as a patch")
		if kind == "A":
			patch.extend(b"new file mode %06o\n" % (0o100755 if mode & 0o111 else 0o100644))
		elif kind == "D":
			patch.extend(b"deleted file mode %06o\n" % (0o100755 if old_mode & 0o111 else 0o100644))
		elif bool(old_mode & 0o111) != bool(mode & 0o111):
			patch.extend(b"old mode %06o\nnew mode %06o\n" % (
				0o100755 if old_mode & 0o111 else 0o100644, 0o100755 if mode & 0o111 else 0o100644))
		if old_sha != ch["sha"]:
			before = b"" if kind == "A" else cm._base_text(job, rel)
			path = _regular(Path(info["path"]), rel) if kind != "D" else None
			after = b"" if kind == "D" else (_read(path, limit) if path else None)
			if (before is None or after is None or b"\0" in before or b"\0" in after
			    or (old_sha and hashlib.sha256(before).hexdigest() != old_sha)
			    or (ch["sha"] and hashlib.sha256(after).hexdigest() != ch["sha"])):
				raise ValueError(f"cannot preserve {rel} as a patch (base or copy text unavailable)")
			old, new = cm._lines(before), cm._lines(after)
			if cm._cost(old, new) > cm.DIFF_COST_MAX:
				raise ValueError(f"cannot preserve {rel} as a patch (diff too large)")
			for line in difflib.diff_bytes(difflib.unified_diff, old, new, b"/dev/null" if kind == "A" else a,
			                               b"/dev/null" if kind == "D" else b):
				patch.extend(line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n")
				if len(patch) > limit:
					raise ValueError("unmerged.patch exceeds the configured size limits")
		if len(patch) > limit:
			raise ValueError("unmerged.patch exceeds the configured size limits")
	return bytes(patch)


def _open_copy(job, locks):
	"""Find and lock the job's open copy without waiting under the registry lock."""
	cm = M._submod("copies")
	status, reg, why = M.PC.state_files().load_json(cm.registry_path(), dict)
	if status == "missing":
		return cm, None, None, []
	if status != "ok":
		raise ValueError(f"cannot read copies registry ({why})")
	names = [n for n, e in reg.items() if M._job_key(n) == M._job_key(job) and e.get("path") and os.path.lexists(e["path"])]
	if not names:
		return cm, None, None, []
	name = job if job in names else names[0]
	if len(names) > 1 and name != job:
		raise ValueError(f"several copies match {job}")
	if not _component(name):
		raise ValueError(f"invalid copy name {name!r}")
	locks.enter_context(cm._copy_lock(name, wait=0))
	info = cm.copy_info(name, reg)
	if Path(info["path"]).resolve() != Path(info["path"]) or os.path.exists(cm._next_base_path(name)):
		raise ValueError(f"copy of {name} has a linked path or an interrupted refresh")
	changes = cm.scan_changes(info)
	merge = reg[name].get("merge") or {}
	if merge.get("state") == "applied" and merge.get("sha") == cm.changes_sha(changes):
		changes = []
	return cm, name, info, changes


def _saved(job_dir):
	"""Return the save marker for a kit-owned result folder, if present."""
	if not job_dir.is_symlink() and job_dir.resolve() == job_dir and job_dir.is_dir():
		try:
			marker = _regular(job_dir, MARKER)
			if marker and _read(marker, 1024) == os.fsencode(job_dir.name):
				return marker
		except FileNotFoundError:
			pass
	return None


def _files(job_dir):
	"""Yield saved relative paths and sizes without following links."""
	for folder, dirs, files in os.walk(job_dir):
		top = Path(folder)
		dirs[:] = sorted(d for d in dirs if not (top / d).is_symlink() and (top / d).resolve() == top / d)
		for name in sorted(files):
			if name != MARKER:
				rel = (top / name).relative_to(job_dir).as_posix()
				p = _regular(job_dir, rel)
				if p is not None:
					yield rel, p.stat().st_size


def _publish(dest, files, limit):
	"""Stage new files before committing them to the results folder."""
	saved = _saved(dest)
	if not saved and os.path.lexists(dest):
		raise ValueError(f"results folder already exists without a save marker: {dest}")
	existing = sum(n for rel, n in _files(dest) if rel not in files) if saved else 0
	if existing + sum(map(len, files.values())) > limit:
		raise ValueError("saved results exceed results.max_job_mb")
	dest.parent.mkdir(parents=True, exist_ok=True)
	write = M.PC.state_files().write_file
	stage = Path(M.P.temp_folder(M.PROJECT, "results", dir=str(dest.parent)))
	try:
		for rel, data in files.items():
			write(str(stage / rel), data)
		write(str(stage / MARKER), os.fsencode(dest.name))
		if not saved:
			M.PC.replace_atomic(stage, dest)
			return
		for rel in files:
			p = dest / rel
			if p.resolve() != p:
				raise ValueError(f"linked path in saved results: {rel}")
			p.parent.mkdir(parents=True, exist_ok=True)
			M.PC.replace_atomic(stage / rel, p)
		M.PC.replace_atomic(stage / MARKER, saved)
	finally:
		shutil.rmtree(stage, ignore_errors=True)


def save(job, path, locks, copy_only=False):
	"""Save selected files and an unmerged copy patch before deleting PATH."""
	if not _component(job):
		raise ValueError(f"invalid job name {job!r}")
	root, per_file, per_job, _, patterns = settings()
	dest, work = root / job, Path(path)
	work_key, root_key, dest_key = (M.PC.path_key(str(p)) for p in (work, root, dest))
	if (M.PC.path_under(root_key, work_key) or M.PC.path_under(dest_key, work_key)
	    or M.PC.path_under(work_key, dest_key)):
		raise ValueError("results directory overlaps the folder being removed")
	cm, name, info, changes = _open_copy(job, locks)
	files = {}
	if changes:
		if copy_only and M.PC.path_under(M.PC.path_key(info["path"]), work_key):
			raise ValueError("copy has unmerged changes during removal recheck")
		patch = _copy_patch(cm, name, info, changes, min(per_file, per_job))
		if patch:
			files[COPY_PATCH] = patch
	total = sum(map(len, files.values()))
	if not copy_only or not info or info["path"] != path:
		for rel, data in _selected(work, per_file, patterns):
			if rel in files:
				raise ValueError(f"{rel} would overwrite the generated copy patch")
			total += len(data)
			if total > per_job:
				raise ValueError("selected results exceed results.max_job_mb")
			files[rel] = data
	if files:
		_publish(dest, files, per_job)
	note = f", copy {name} had unmerged changes" if changes else ""
	return f"results: saved {len(files)} file(s) to {dest}{note}"


def _jobs(root):
	"""Yield saved job directories and their marker modification times in path order."""
	try:
		for p in sorted(root.iterdir()):
			if _component(p.name) and (marker := _saved(p)):
				yield p, marker.stat().st_mtime
	except FileNotFoundError:
		return


def prune(now, dry):
	"""Remove expired kit-owned result folders, preserving jobs on the keep-list."""
	root, _, _, days, _ = settings()
	expired = [p for p, stamp in _jobs(root) if stamp < now - days * 86400]
	if not expired:
		return 0
	keep = M.keep_jobs(known_jobs=[p.name for p in expired], strict=True)
	expired = [p for p in expired if not M.keep_match(p.name, keep)]
	if not dry:
		for p in expired:
			shutil.rmtree(p)
	return len(expired)


def cli(args):
	"""List saved jobs or the paths saved for one job."""
	if args in (["-h"], ["--help"]):
		print(USAGE)
		return 0
	if len(args) > 1 or (args and (args[0].startswith("-") or not _component(args[0]))):
		print(USAGE, file=sys.stderr)
		return 2
	try:
		root, _, _, _, _ = settings()
		found = False
		for p, stamp in _jobs(root):
			if args and p.name != args[0]:
				continue
			found = True
			files = list(_files(p))
			date = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))
			print(f"{p.name} | {date} | {sum(n for _, n in files):,} bytes | {len(files)} file(s)")
			for rel, _ in files:
				print(f"  {rel}")
		if not found:
			print(f"results: no saved files for {args[0]}" if args else "results: no saved jobs")
	except (OSError, ValueError) as ex:
		print(f"results: {ex}", file=sys.stderr)
		return 1
	return 0

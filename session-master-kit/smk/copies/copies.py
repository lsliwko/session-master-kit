"""Parallel working copies for projects without branches (session-master kit submodule, lazy-loaded by master.py).

Several agents can change the same folder tree at the same time when each one works in its own local copy. `copy JOB` copies the
source folder (git-free: any folder tree; Python standard library only) and records it in the copies registry
(<state dir>/copies.json). `merge-copies JOB...` brings the results back, one copy after the other:

  1. base: `copy` hashes every file it copies (sha256, size, mtime, mode) into the manifest <state>/copies/base/JOB.json and keeps
     the text files up to 1 MiB in <state>/copies/base/JOB.zip (deflate, about a third of their size), so the merge knows the
     common ancestor of every file.
  2. scan: the copy is compared with its manifest: new, changed and deleted files (files matching the ignore list are left out).
  3. merge, file by file against the target ("ours"; the copy is "theirs"): only the copy changed -> take it; target equal to the
     copy -> nothing; both changed -> a 3-way line merge (difflib) where non-overlapping hunks merge and overlapping hunks become
     conflict markers. A file new on both sides with different content, a file the copy changed but the target deleted (or the
     reverse) and a binary or oversized file changed on both sides stop the merge before anything is written.
     A rename counts as delete + add. Case-only changes are applied together.
  4. test: the configured test command runs after each copy.

Output is one line per copy (applied or skipped, files, test PASS/FAIL counts, keep-both hunks, conflicted files with their hunk
counts) and every conflict with its file, line and the ours / base / theirs lines; `--verbose` adds the detail lines (header, test
command and log). `--keep-both` resolves conflict hunks in which both sides only ADD lines at the same place (command lists, usage
lines, test registrations) or only insert words into lines: ours first, then theirs, each resolved hunk is reported; edit/edit
conflicts still stop the merge. Files of config copies.keep_both (default CHANGELOG*) are always merged this way, and an entry or
heading added by both sides is kept once. Insertions into a line are not merged by default: one line is mostly one statement, and
two insertions that are right alone can be wrong together. When no test command is given and the target holds tests/test-kit.sh and bash
exists, `tests/test-kit.sh --summary` runs once after the last copy.

The merge stops at the first conflict, refused copy or failed test run and prints what to do next. Running the same command
again after resolving the markers resumes: copies already applied with the same changes are skipped. Nothing is committed.

`copy-refresh JOB` brings the newer state of the target into an open copy: the same 3-way merge, written into the copy (there ours = the
copy, theirs = the target), then that target state becomes the copy's base. A later merge-copies applies only the agent's own changes
and gives the same result as a direct merge. Conflicts are listed and nothing is written; `--write-markers` writes them into the copy.

Usage:
  python3 -I session-master-kit/master.py copy JOB [--source DIR] [--dest DIR]
  python3 -I session-master-kit/master.py copies [--overlap]
  python3 -I session-master-kit/master.py copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]
  python3 -I session-master-kit/master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]

Config (session-master-config.json, all optional):
  "copies": {"source": "DIR", "dir": "DIR/{job}/repo", "test": "CMD" or ["argv", ...], "ignore": ["glob", ...],
             "keep_both": ["glob", ...]}
  ignore: names or relative paths (fnmatch) left out of copies and merges, on top of .git, .state, .DS_Store and Python bytecode caches.
  keep_both: names or relative paths merged as with --keep-both, entries added by both sides once (default ["CHANGELOG*"]; [] = none).
"""
import collections
import contextlib
import difflib
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

from smk.base import timefmt
from smk.base import platform_compat as PC
from smk.project import folders

M = globals().get("M")	# injected by master._submod()

JOB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
USAGE = {
	"copy": "usage: master.py copy JOB [--source DIR] [--dest DIR]",
	"copies": "usage: master.py copies [--overlap]",
	"copy-refresh": "usage: master.py copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]",
	"merge-copies": "usage: master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]",
}

COPY_LOCK_WAIT = 10	# seconds merge-copies and copy-refresh wait for each other on one copy
TEST_TIMEOUT_S = 3600	# a test command that runs longer is reported as FAIL
BASE_TEXT_MAX = 1 << 20	# text files up to this size keep their base content for 3-way merges
DIFF_COST_MAX = 5000000	# difflib work estimate (see _cost) above which a file is not merged line by line
DEFAULT_IGNORE = (".git", ".DS_Store", "*.pyc", "*.pyo", "*.state/pycache*")
KEEP_BOTH_DEFAULT = ("CHANGELOG*",)	# config copies.keep_both: files in which lines added by both sides are always kept
CHUNK = 1 << 20
CONFLICTS_SHOWN, CONFLICT_ROWS, CONFLICT_WIDTH = 20, 3, 160	# conflict report: hunks per file, lines per side, characters per line
MARK_OURS, MARK_SEP, MARK_THEIRS = b"<<<<<<< ours\n", b"=======\n", b">>>>>>> theirs\n"


class MergeStop(Exception):
	"""A merge step that cannot continue; the message says why and what to do next."""


# ---- registry helpers ----

def _same(a, b):
	"""Return True when paths A and B name the same folder (symlinks, case on Windows and separators ignored)."""
	if not a or not b:
		return False
	return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _cfg():
	"""Return the "copies" block of the project config (empty dict when missing or not an object)."""
	c = M.CONFIG.get("copies")
	return c if isinstance(c, dict) else {}


def _abs(path):
	"""Return PATH with ~ expanded, made absolute relative to the project folder."""
	p = os.path.expanduser(str(path))
	return os.path.normpath(p if os.path.isabs(p) else os.path.join(M.PROJECT, p))


def copies_dir():
	"""Return the folder that holds the registry's base data and test logs (<state dir>/copies)."""
	return os.path.join(M.STATE, "copies")


def registry_path():
	"""Return the path of the copies registry file."""
	return os.path.join(M.STATE, "copies.json")


def read_registry():
	"""Return the copies registry {job: entry} (empty when missing; a corrupt file is backed up first)."""
	return M._read_state_json(registry_path(), dict)


def update_registry(job, fields=None, drop=(), locked=False):
	"""Merge FIELDS into the registry entry of JOB and remove the keys in DROP, under the state lock; return the new entry."""
	os.makedirs(M.STATE, exist_ok=True)
	if not locked:
		with open(M.GUARD, "a+") as g:
			M.lock_ex(g)
			return update_registry(job, fields, drop, locked=True)
	reg = read_registry()
	entry = dict(reg.get(job) or {})
	entry.update(fields or {})
	for k in drop:
		entry.pop(k, None)
	reg[job] = entry
	M._write_state_json(registry_path(), reg)
	return entry


def _now():
	"""Return the local time as YYYY-MM-DD HH:MM:SS (registry timestamps)."""
	return timefmt.format_local()


def default_source(project=None):
	"""Return the folder copies are made from: config copies.source, else the project folder."""
	src = _cfg().get("source")
	return _abs(src) if src else project or M.PROJECT


def default_dest(job):
	"""Return where `copy JOB` puts the copy: config copies.dir ("{job}" is replaced, else JOB is appended), else <state>/copies/JOB/repo."""
	d = _cfg().get("dir")
	if d:
		d = str(d)
		return _abs(d.replace("{job}", job) if "{job}" in d else os.path.join(d, job))
	return os.path.join(copies_dir(), job, "repo")


def _short(sha):
	"""Return the 7-character form of a base id ("?" when unknown)."""
	return (sha or "?")[:7]


def _manifest_path(job):
	"""Return the path of JOB's base manifest."""
	return os.path.join(copies_dir(), "base", job + ".json")


def _base_zip_path(job):
	"""Return the path of JOB's base text archive."""
	return os.path.join(copies_dir(), "base", job + ".zip")


def _next_base_path(job):
	"""Return the path of the base data that copy-refresh prepares; the file exists only while a refresh runs or after it was killed."""
	return os.path.join(copies_dir(), "base", job + ".next.zip")


def base_files(job):
	"""Return the paths of all base data of JOB (manifest, text archive, refresh data, lock), for cleaning up."""
	return [_manifest_path(job), _base_zip_path(job), _next_base_path(job), os.path.join(copies_dir(), "base", job + ".lock")]


@contextlib.contextmanager
def _copy_lock(job, wait=COPY_LOCK_WAIT):
	"""Context manager: only one merge-copies or copy-refresh works on the copy of JOB at a time; raise MergeStop when it stays busy."""
	copy_info(job)
	lock = PC.state_files().locked(os.path.join(copies_dir(), "base", job), wait)
	try:
		lock.__enter__()
	except OSError as ex:
		raise MergeStop("%s: the copy is in use by another merge-copies or copy-refresh (%s)" % (job, ex))
	try:
		yield
	finally:
		lock.__exit__()


# ---- tree walking, hashing, copying ----

def _ignored(rel, name):
	"""Return True when the file or folder REL (relative path with "/", last part NAME) matches the ignore list or is the folder of the agent status files."""
	# Old manifests may still list files inside a directory now skipped by the walk.
	if any(part in (".state", "__pycache__") for part in rel.split("/")):
		return True
	pats = list(DEFAULT_IGNORE) + [M.TOOLING.get("status_dir") or "docs/agent-status"] + [str(x) for x in (_cfg().get("ignore") or []) if x]
	return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in pats)


def _keep_both_style(rel):
	"""Return how the file REL is treated by config copies.keep_both (default CHANGELOG*): "" (not listed), "markdown" or "text"."""
	pats = _cfg().get("keep_both")
	pats = KEEP_BOTH_DEFAULT if pats is None else [pats] if isinstance(pats, str) else pats if isinstance(pats, (list, tuple)) else ()
	name = rel.rsplit("/", 1)[-1]
	if not any(fnmatch.fnmatch(name, str(p)) or fnmatch.fnmatch(rel, str(p)) for p in pats):
		return ""
	ext = os.path.splitext(name)[1].lower()
	return "markdown" if ext in (".md", ".markdown", ".mdx") or (not ext and name.upper().startswith("CHANGELOG")) else "text"


def _walk(top, exclude=()):
	"""Yield (relative path with "/", absolute path) of every regular file under TOP, skipping ignored names, symlinks and the EXCLUDE folders."""
	excl = set(os.path.normcase(os.path.realpath(x)) for x in exclude if x)
	for dp, dn, fn in os.walk(top):
		rel_dir = os.path.relpath(dp, top).replace(os.sep, "/")
		rel_dir = "" if rel_dir == "." else rel_dir
		dn[:] = sorted(d for d in dn if not _ignored((rel_dir + "/" + d).lstrip("/"), d)
		               and os.path.normcase(os.path.realpath(os.path.join(dp, d))) not in excl and not os.path.islink(os.path.join(dp, d)))
		for n in sorted(fn):
			p = os.path.join(dp, n)
			rel = (rel_dir + "/" + n).lstrip("/")
			if not _ignored(rel, n) and not os.path.islink(p) and os.path.isfile(p):
				yield rel, p


def _copy_sizes(top, exclude, clone, limit=None, allowed=None, readonly=()):
	"""Return total file bytes and, for clones, an upper estimate for the ZIP and manifest."""
	need, base_need = 0, 256 if clone else 0
	for rel, path in _walk(top, exclude):
		st = os.stat(path)
		size = st.st_size
		if allowed is not None:
			allowed.add(rel)
		if not readonly or st.st_mode & 0o222 or not _declared(rel, readonly):
			need += size
		if limit is not None and need > limit:
			break
		if clone:
			# Allow for JSON escaping, ZIP headers, and deflate overhead for possible base text.
			base_need += 512 + 12 * len(os.fsencode(rel))
			if size <= BASE_TEXT_MAX:
				base_need += size + size // 1000 + 32
	return need, base_need


def size_above(source, dest, limit, exclude=()):
	"""Check the size of the files a copy would include, stopping at the limit."""
	return _copy_sizes(source, [M.STATE, copies_dir(), dest, *exclude], False, limit)[0] > limit


@contextlib.contextmanager
def _temporary_file(folder, prefix):
	"""Reserve a path on the required volume and remove it if it was not moved into place."""
	fd, path = tempfile.mkstemp(dir=folder, prefix=prefix)
	try:
		os.close(fd)
		yield path
	finally:
		with contextlib.suppress(FileNotFoundError):
			os.unlink(path)


def _probe_clone(src, dst):
	"""Probe cloning on the destination volume without writing in the source."""
	try:
		if os.stat(src).st_dev != os.stat(dst).st_dev:
			return False
		with _temporary_file(dst, ".smk-clone-") as path:
			with open(path, "wb") as fh:
				fh.write(b"copy-on-write\n")
			if PC.clone_file(path, path + ".clone"):
				os.unlink(path + ".clone")
				return True
			return False
	except OSError:
		return False


FAST_COPIES_TTL = 4 * 3600	# seconds a fast-copies answer is reused before it is probed again
_FAST_COPIES = {}	# (source volume, copies volume, folders) -> (time of the probe, state, reason)


def _copies_target():
	"""Return the folder `copy JOB` writes into: the config copies.dir (before any "{job}") or <state dir>/copies."""
	d = _cfg().get("dir")
	if not d:
		return copies_dir()
	d = str(d)
	return _abs(d.split("{job}")[0] if "{job}" in d else d)


def _existing_dev(path):
	"""Return (folder, device id) of PATH or its nearest existing parent; (None, None) when nothing is readable."""
	path = os.path.abspath(path)
	while True:
		try:
			return path, os.stat(path).st_dev
		except OSError:
			parent = os.path.dirname(path)
			if parent == path:
				return None, None
			path = parent


def fast_copies(clone=None, now=None):
	"""Tell whether agent copies of the project can be copy-on-write clones: {"state": "on" | "off" | "unknown", "reason": text}.

	The answer comes from a real probe with platform_compat.clone_file: a tiny file made in the state folder is cloned into the
	copies folder and both are removed again. Nothing is written in the project sources. The answer is cached per pair of
	volumes (source folder, copies folder) for FAST_COPIES_TTL seconds, so a dashboard refresh never probes again.
	CLONE replaces clone_file (tests); NOW replaces the clock.
	"""
	clone = clone or PC.clone_file
	now = time.time() if now is None else now
	src_dir, src_dev = _existing_dev(default_source())
	dst_dir, dst_dev = _existing_dev(_copies_target())
	if src_dev is None or dst_dev is None:
		return {"state": "unknown", "reason": "the project or the copies folder cannot be read."}
	key = (src_dev, dst_dev, src_dir, dst_dir)
	hit = _FAST_COPIES.get(key)
	if hit and now - hit[0] < FAST_COPIES_TTL:
		return {"state": hit[1], "reason": hit[2]}
	if src_dev != dst_dev:
		state, reason = "off", "the copies folder is on another volume, so agents get full copies."
	elif PC.PLATFORM.startswith("win"):
		state, reason = "off", "the kit makes full copies on Windows."
	else:
		state, reason = _probe_fast(clone)
	if state != "unknown":
		_FAST_COPIES[key] = (now, state, reason)
	return {"state": state, "reason": reason}


def _probe_fast(clone):
	"""Clone one temporary file from the state folder into the copies folder (or the state folder when that does not exist yet)."""
	dst_dir = _copies_target()
	if not os.path.isdir(dst_dir):
		dst_dir = M.STATE
	try:
		with _temporary_file(M.STATE, ".smk-probe-") as path:
			with open(path, "wb") as fh:
				fh.write(b"copy-on-write\n")
			out = os.path.join(dst_dir, os.path.basename(path) + ".clone")
			try:
				ok = clone(path, out)
			finally:
				with contextlib.suppress(OSError):
					os.unlink(out)
	except OSError:
		return "unknown", "the state folder cannot be written, so the check could not run."
	if ok:
		return "on", ""
	return "off", "this file system cannot clone files, so agents get full copies."


def _copy_budget(src, dst, need, reserve=0):
	"""Return the byte budget for ordinary writes, keeping space for a base on the same volume."""
	free = shutil.disk_usage(dst).free
	if need > free // 2:
		raise MergeStop("%s holds %d MB, more than half of the %d MB free at %s; choose a smaller --source or extend "
		                "the config copies.ignore" % (src, need >> 20, free >> 20, dst))
	if need > free - reserve:
		raise MergeStop("ordinary copies and the base archive need more space at %s" % dst)
	return min(free // 2, free - reserve)


def _sha_file(path):
	"""Return the sha256 hex digest of the file PATH."""
	h = hashlib.sha256()
	with open(path, "rb") as fh:
		for chunk in iter(lambda: fh.read(CHUNK), b""):
			h.update(chunk)
	return h.hexdigest()


def _mode(st):
	"""Return the permission bits of a stat result (0 on Windows, where they carry no meaning)."""
	return PC.mode_bits(st)


def _is_text(data):
	"""Return True when the bytes DATA look like text (no NUL byte in the first 8000)."""
	return b"\0" not in data[:8000]


def _base_id(files):
	"""Return the id of a manifest: sha256 over its sorted paths and content hashes."""
	h = hashlib.sha256()
	for rel in sorted(files):
		h.update(("%s\0%s\n" % (rel, files[rel][0])).encode("utf-8", "surrogateescape"))
	return h.hexdigest()


def _readonly_paths():
	"""Accept only explicit source-relative file and directory names, never the project root."""
	paths = _cfg().get("hardlink_readonly", [])
	if not isinstance(paths, list) or any(
			not isinstance(p, str) or any(c in p for c in "\\:*?[]") or
			any(part in ("", ".", "..") for part in p.split("/")) for p in paths):
		raise MergeStop("copies.hardlink_readonly must list literal relative paths with / separators")
	return paths


def _declared(rel, paths):
	"""Match a declared file or a descendant of a declared directory."""
	return any(rel == p or rel.startswith(p + "/") for p in paths)


def _prune_clone(folder, allowed, entries, prefix=""):
	"""Keep only regular files selected by the source walk, sampling the clone for the manifest."""
	st = os.lstat(folder)
	if not stat.S_ISDIR(st.st_mode):
		raise OSError("directory clone returned a non-directory")
	PC.clear_clone_flags(folder, st)
	if st.st_mode & 0o700 != 0o700:
		os.chmod(folder, stat.S_IMODE(st.st_mode) | 0o700)
	with os.scandir(folder) as children:
		for child in list(children):
			rel = prefix + child.name
			st = child.stat(follow_symlinks=False)
			if stat.S_ISDIR(st.st_mode):
				before = len(entries)
				_prune_clone(child.path, allowed, entries, rel + "/")
				if len(entries) == before:
					os.rmdir(child.path)
			else:
				PC.clear_clone_flags(child.path, st)
				if stat.S_ISREG(st.st_mode) and rel in allowed:
					entries.append((rel, child.path, st))
				else:
					os.unlink(child.path)


def _directory_snapshot(src, dst, allowed):
	"""Stage a whole clone privately. A failed system call leaves the per-file path available."""
	if not allowed:
		return None
	stage = folders.temp_folder(getattr(M, "REPO", None) or src, "copy", dir=dst)
	try:
		tree = os.path.join(stage, "tree")
		if not PC.clone_tree(src, tree):
			return None
		entries = []
		try:
			_prune_clone(tree, allowed, entries)
		except OSError:
			return None
		if len(entries) != len(allowed):
			return None
		for name in os.listdir(tree):
			os.rename(os.path.join(tree, name), os.path.join(dst, name))
	finally:
		shutil.rmtree(stage)
	return entries


def _copy_tree(src, dst, archive, clone, need, reserve, exclude=(), allowed=None, readonly=()):
	"""Copy SRC into DST, save the base text into ARCHIVE and return the manifest and number of cloned files."""
	files = {}
	cloned = 0
	budget = None if clone else _copy_budget(src, dst, need, reserve)
	exclude = [M.STATE, copies_dir(), dst, *exclude]
	snapshot = _directory_snapshot(src, dst, allowed)
	entries = snapshot if snapshot is not None else ((rel, p, os.stat(p)) for rel, p in _walk(src, exclude))
	links = {}
	with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
		for rel, p, st in entries:
			out = os.path.join(dst, *rel.split("/"))
			if snapshot is None:
				os.makedirs(os.path.dirname(out), exist_ok=True)
			is_clone = snapshot is not None or (clone and PC.clone_file(p, out))
			linked = not is_clone and readonly and _declared(rel, readonly) and PC.link_readonly(p, out, st)
			if linked:
				links[rel] = [st.st_dev, st.st_ino]
			if is_clone:
				cloned += 1
			elif clone:
				# A successful volume probe can still be followed by an unclonable file.
				clone = False
				budget = _copy_budget(src, dst, max(need, st.st_size), reserve)
			need -= st.st_size
			h = hashlib.sha256()
			head = b""
			kept, size = [], 0	# the bytes hashed and copied are the bytes archived (one read)
			writer = contextlib.nullcontext() if is_clone or linked else open(out, "xb")
			with writer as fo, open(out if is_clone or linked else p, "rb") as fi:
				for chunk in iter(lambda: fi.read(CHUNK), b""):
					if not head:
						head = chunk
					h.update(chunk)
					if fo is not None:
						budget -= len(chunk)
						if budget < 0:
							raise MergeStop("source changed during the copy and exceeds the space reserved at %s" % dst)
						fo.write(chunk)
					size += len(chunk)
					if size <= BASE_TEXT_MAX:
						kept.append(chunk)
			if is_clone and snapshot is None:
				# Apply the sampled metadata without restoring source flags onto the clone.
				os.chmod(out, stat.S_IMODE(st.st_mode))
				os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns))
			elif not is_clone and not linked:
				shutil.copystat(p, out)
				st = os.stat(out)
			files[rel] = [h.hexdigest(), size, st.st_mtime_ns, _mode(st)]
			if size <= BASE_TEXT_MAX and _is_text(head):
				zf.writestr(rel, b"".join(kept))
	manifest = {"created_ns": time.time_ns(), "id": _base_id(files), "files": files}
	if links:
		manifest["hardlinks"] = links
	return manifest, cloned


# ---- copy ----

def source_head(source):
	"""Read the current commit from local repository metadata, including packed refs and worktrees."""
	if not source:
		return None
	try:
		git_dir = Path(source) / ".git"
		if git_dir.is_file():
			line = git_dir.read_text(encoding="utf-8").strip()
			if not line.startswith("gitdir:"):
				return None
			git_dir = git_dir.parent / line[7:].strip()
		common_dir = git_dir
		if (git_dir / "commondir").is_file():
			common_dir = git_dir / (git_dir / "commondir").read_text(encoding="utf-8").strip()
		value = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
		seen = set()
		while value.startswith("ref: "):
			ref = value[5:]
			if not ref.startswith("refs/") or ".." in Path(ref).parts or ref in seen:
				return None
			seen.add(ref)
			for folder in (git_dir, common_dir):
				if (folder / ref).is_file():
					value = (folder / ref).read_text(encoding="utf-8").strip()
					break
			else:
				value = next((line.split()[0] for line in (common_dir / "packed-refs").read_text(encoding="utf-8").splitlines()
				              if line.split()[1:] == [ref]), "")
		return value.lower() if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value) else None
	except (OSError, ValueError):
		return None


def source_advance_warning(job, entry):
	"""Warn when a registered copy's source HEAD changed since its recorded base."""
	base = entry.get("base_commit")
	current = source_head(entry.get("source")) if base else None
	if current and base != current:
		return ("WARNING: copy %s source HEAD advanced from %s to %s while the copy was open. "
		        "Review source changes before merging." % (job, base[:12], current[:12]))
	return None


def make_copy(job, source=None, dest=None, *, exclude=(), locked=False):
	"""Copy the folder SOURCE into DEST for agent JOB and register it; return the exit code.

	An existing registered copy is reported and kept (the command is idempotent). An existing folder at DEST that is not the
	registered copy of JOB is refused. The copy holds the files as they are on disk now, minus the ignore list.
	"""
	if not JOB_NAME.match(job):
		sys.stderr.write("copy: JOB must be letters, digits, '.', '_' or '-' (got %r)\n" % job)
		return 2
	src = _abs(source) if source else default_source()
	if not os.path.isdir(src):
		sys.stderr.write("copy: source %s is not a folder\n" % src)
		return 1
	dst = _abs(dest) if dest else default_dest(job)
	known = read_registry().get(job)
	if os.path.exists(dst):
		if known and _same(known.get("path"), dst) and os.path.isdir(dst):
			print("exists: %s (base %s of %s)" % (dst, _short(known.get("base")), known.get("source")))
			return 0
		sys.stderr.write("copy: %s exists and is not the registered copy of %s; choose another --dest\n" % (dst, job))
		return 1
	if known and known.get("path") and os.path.isdir(known["path"]) and not _same(known["path"], dst):
		try:
			info = copy_info(job)
		except MergeStop:
			info = None	# no usable base: nothing to protect
		try:
			ch = scan_changes(info) if info else []
			m = known.get("merge") or {}
			pending = 0 if m.get("state") == "applied" and m.get("sha") == changes_sha(ch) else len(ch)	# merged copies hold nothing new
		except MergeStop:
			pending = 1
		if pending:
			sys.stderr.write("copy: %s is already registered at %s with %d unmerged changed path(s); merge it first (merge-copies %s) "
			                 "or remove it, a second copy would replace its base\n" % (job, known["path"], pending, job))
			return 1
	if _same(src, dst) or os.path.normcase(os.path.realpath(src)).startswith(os.path.normcase(os.path.realpath(dst)) + os.sep):
		sys.stderr.write("copy: the destination %s contains the source\n" % dst)
		return 1
	os.makedirs(dst, exist_ok=False)
	try:
		base_commit = source_head(src)
		if os.path.exists(_next_base_path(job)):
			os.remove(_next_base_path(job))	# left by a killed refresh of an earlier copy
		clone = _probe_clone(src, dst)
		readonly = () if clone else _readonly_paths()
		nested = os.path.realpath(dst).startswith(os.path.realpath(src).rstrip(os.sep) + os.sep)
		allowed = set() if clone and not nested and PC.supports_tree_clone() else None
		need, base_need = _copy_sizes(src, [M.STATE, copies_dir(), dst, *exclude], clone or bool(readonly),
		                              allowed=allowed, readonly=readonly)
		base = os.path.dirname(_base_zip_path(job))
		os.makedirs(base, exist_ok=True)
		if base_need > shutil.disk_usage(base).free:
			raise MergeStop("base archive and manifest need up to %d bytes at %s" % (base_need, base))
		reserve = base_need if base_need and os.stat(base).st_dev == os.stat(dst).st_dev else 0
		with _temporary_file(base, ".smk-copy-") as archive:
			manifest, cloned = _copy_tree(src, dst, archive, clone, need, reserve, exclude, allowed, readonly)
			PC.state_files().write_file(_manifest_path(job), json.dumps(manifest))
			PC.replace_atomic(archive, _base_zip_path(job))
		n = len(manifest["files"])
		update_registry(job, {"path": dst, "source": src, "base": manifest["id"], "base_commit": base_commit, "created": _now(), "files": n},
		                drop=("merge", "branch", "refresh"), locked=locked)
	except MergeStop as ex:
		shutil.rmtree(dst, ignore_errors=True)
		sys.stderr.write("copy: %s\n" % ex)
		return 1
	except BaseException:	# disk full or interrupted: leave no partial copy behind
		shutil.rmtree(dst, ignore_errors=True)
		raise
	method = (", cloned" if cloned == n else ", %d cloned" % cloned) if cloned else ""
	if manifest.get("hardlinks"):
		method += ", %d read-only hard link(s)" % len(manifest["hardlinks"])
	print("copy: %s (base %s of %s, %d file(s)%s)" % (dst, _short(manifest["id"]), src, n, method))
	print("work only in the copy; merge with: master.py merge-copies %s" % job)
	return 0


def copy_info(job, reg=None):
	"""Return {"path", "base", "source", "manifest"} for JOB from the registry; raise MergeStop when there is no usable copy."""
	e = (reg if reg is not None else read_registry()).get(job)
	if not (e and e.get("path")):
		raise MergeStop("no copy for %s: not in the registry (%s)" % (job, registry_path()))
	if not os.path.isdir(e["path"]):
		raise MergeStop("copy of %s is registered at %s, but that folder is gone" % (job, e["path"]))
	try:
		with open(_manifest_path(job), encoding="utf-8") as fh:
			manifest = json.load(fh)
	except (OSError, ValueError):
		raise MergeStop("copy of %s has no base manifest (%s); make it again with `copy`" % (job, _manifest_path(job)))
	return {"path": e["path"], "base": e.get("base") or manifest.get("id"), "source": e.get("source"),
	        "base_commit": e.get("base_commit"), "manifest": manifest}


# ---- scan the copy against its base ----

def _link_in_path(top, rel):
	"""Return True when a symlink (also a dangling one) is the file REL under TOP or one of its folders."""
	p = top
	for part in rel.split("/"):
		p = os.path.join(p, part)
		if os.path.islink(p):
			return True
	return False


def scan_changes(info, exclude=(), where="the copy"):
	"""Return the changes of a copy against its manifest as [{"path", "kind" A/M/D, "sha", "mode"}] sorted by path.

	INFO "path" may also name another folder (copy-refresh scans the target): WHERE names it in messages, EXCLUDE lists folders to skip.
	"""
	man = info["manifest"]
	files = man["files"]
	racy_ns = int(man.get("created_ns", 0)) - 3 * 10 ** 9	# a file touched about when the copy was made is hashed even if size and time match
	out, seen = [], set()
	for rel, p in _walk(info["path"], exclude):
		seen.add(rel)
		st = os.stat(p)
		e = files.get(rel)
		if e is None:
			out.append({"path": rel, "kind": "A", "sha": _sha_file(p), "mode": _mode(st)})
			continue
		identity = man.get("hardlinks", {}).get(rel)
		if not identity and st.st_size == e[1] and st.st_mtime_ns == e[2] and e[2] < racy_ns and _mode(st) == e[3]:
			continue
		linked = identity == [st.st_dev, st.st_ino]
		sha = None if linked and _mode(st) != e[3] else _sha_file(p)
		if sha != e[0] or _mode(st) != e[3]:
			if linked:
				msg = "read-only hard link modified: %s in %s. Check the shared source before continuing" % (rel, info["path"])
				sys.stderr.write("WARNING: " + msg + "\n")
				raise MergeStop(msg)
			out.append({"path": rel, "kind": "M", "sha": sha, "mode": _mode(st)})
	for rel in files:
		if rel not in seen and not _ignored(rel, rel.rsplit("/", 1)[-1]):
			if _link_in_path(info["path"], rel):
				raise MergeStop("%s is a symlink in %s (it was a file in the base); symlinks are not transferred: "
				                "replace it with a regular file or restore the file" % (rel, where))
			out.append({"path": rel, "kind": "D", "sha": None, "mode": files[rel][3]})
	out.sort(key=lambda c: c["path"])
	return out


def changes_sha(changes):
	"""Return a sha256 over the change list (kind, path, content hash, mode): equal for equal changes whatever the target looks like."""
	h = hashlib.sha256()
	for c in changes:
		h.update(("%s %s %s %s\n" % (c["kind"], c["path"], c["sha"] or "", c["mode"])).encode("utf-8", "surrogateescape"))
	return h.hexdigest()


def _read(path):
	"""Return the bytes of the file PATH, or None when it does not exist."""
	try:
		with open(path, "rb") as fh:
			return fh.read()
	except OSError:
		return None


def _base_text(job, rel):
	"""Return the base content of REL from JOB's base archive, or None (binary, too large or not in the base)."""
	try:
		with zipfile.ZipFile(_base_zip_path(job)) as zf:
			return zf.read(rel)
	except (OSError, KeyError, zipfile.BadZipFile):
		return None


def _lines(data):
	"""Split bytes into lines that keep their ending; only LF ends a line, so a CR inside a line stays part of it."""
	parts = data.split(b"\n")
	return [p + b"\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _cost(a, b):
	"""Return an estimate of difflib's work on the line lists A and B: matching line pairs (huge for runs of identical lines)."""
	ca = collections.Counter(a)
	return sum(n * ca.get(l, 0) for l, n in collections.Counter(b).items())


def _too_costly(base, ours, theirs):
	"""Return True when a 3-way line merge of these byte contents would take too long (very repetitive text)."""
	b = _lines(base)
	return _cost(b, _lines(ours)) > DIFF_COST_MAX or _cost(b, _lines(theirs)) > DIFF_COST_MAX


def _delta(old, new):
	"""Return (lines added, lines removed) going from the bytes OLD to NEW (None = absent); (0, 0) for binary or huge files."""
	for d in (old, new):
		if d is not None and (not _is_text(d) or len(d) > BASE_TEXT_MAX):
			return 0, 0
	a, b = _lines(old or b""), _lines(new or b"")
	if _cost(a, b) > DIFF_COST_MAX:
		return max(0, len(b) - len(a)), max(0, len(a) - len(b))	# too repetitive to diff: line count difference only
	plus = minus = 0
	for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
		if tag != "equal":
			plus += j2 - j1
			minus += i2 - i1
	return plus, minus


# ---- 3-way line merge ----

def _only_added(base, side):
	"""Return {base index: lines inserted before it} when SIDE equals BASE plus pure insertions (no deletion or change), else None."""
	ins = {}
	for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, base, side, autojunk=False).get_opcodes():
		if tag == "insert":
			ins[i1] = side[j1:j2]
		elif tag != "equal":
			return None
	return ins


def keep_both_hunk(ours, base, theirs, style="", eol=b"\n"):
	"""Return (merged lines, words ours inserted into lines, words theirs inserted) of one conflict hunk in which both sides only ADD
	something, or None for a real edit/edit conflict.

	A side either adds whole lines or inserts words into lines (merge_inline; the number of lines is the same then). Every line of BASE
	stays; at each place the lines added by ours come first, then those added by theirs (so two entries added at the same place of a
	list end up in the order ours, theirs). STYLE: see _join_added. A missing final newline is no change of the last line: EOL is added
	while merging, and the result ends like the side its last line comes from.
	"""
	o, b, t = _with_eol(ours, eol), _with_eol(base, eol), _with_eol(theirs, eol)
	add_o, add_t = _only_added(b, o), _only_added(b, t)
	if (add_o is None and len(o) != len(b)) or (add_t is None and len(t) != len(b)):
		return None
	out, words = [], ([], [])
	for i in range(len(b) + 1):
		out += _join_added((add_o or {}).get(i, []), (add_t or {}).get(i, []), style)
		if i < len(b):
			line = merge_inline(b[i], o[i] if add_o is None else b[i], t[i] if add_t is None else b[i])
			if line is None:
				return None
			out.append(line[0])
			for side in (0, 1):
				words[side].extend(line[1 + side:2 + side] if line[1 + side] else [])
	if (add_t or {}).get(len(b)):
		bare = t != theirs
	elif (add_o or {}).get(len(b)):
		bare = o != ours
	else:
		bare = (o != ours) if (o != ours) != (b != base) else (t != theirs)
	return out[:-1] + [out[-1][:-len(eol)]] if bare and out and out[-1].endswith(eol) else out, b" ".join(words[0]), b" ".join(words[1])


def _with_eol(lines, eol):
	"""Return LINES with EOL added to a last line that has no line ending (so that no other line can join it)."""
	return lines if not lines or lines[-1].endswith(b"\n") else lines[:-1] + [lines[-1] + eol]


# ---- files of config copies.keep_both ----

def _fence(line):
	"""Return True when LINE opens or closes a fenced code block."""
	s = line.strip()
	return s[:3] == b"~~~" or (s[:3] == b"```" and b"```" not in s[3:])


def _entries(lines, style):
	"""Group LINES into entries that are only compared as a whole; return a list of line lists.

	An entry is a line plus what follows it and belongs to it: more indented lines, lines without a letter or digit (brackets), fenced
	code and blank lines. In a "text" file (any list or code) lines with such a structure are one single entry.
	"""
	out, fence, indent = [], False, 0
	for l in lines:
		s, pad, mark = l.strip(), len(l) - len(l.lstrip()), _fence(l)
		if out and (not s or (out[-1][0].strip() and (fence or mark or pad > indent or not re.search(rb"[\w\x80-\xff]", s)))):
			out[-1].append(l)
		else:
			out.append([l])
			indent = pad
		fence = fence != mark
	if style == "text" and any(l.strip() for e in out for l in e[1:]):
		return [list(lines)]
	return out


def _entry_key(entry):
	"""Return what two equal entries have in common: their lines without line endings and blank lines (empty for blank lines only)."""
	return tuple(l.rstrip() for l in entry if l.strip())


def _sections(lines):
	"""Split markdown LINES at their headings (not inside fenced code); return [[path, heading line list, body lines], ...].

	The path holds the heading texts from the top level down; the first section (path ()) is the text before the first heading.
	"""
	out, stack, fence = [[(), [], []]], [], False
	for l in lines:
		m = None if fence else re.match(rb"(#{1,6})[ \t]+\S", l)
		if m:
			stack = [h for h in stack if h[0] < len(m.group(1))] + [(len(m.group(1)), l.strip())]
			out.append([tuple(h[1] for h in stack), [l], []])
		else:
			out[-1][2].append(l)
			fence = fence != _fence(l)
	return out


def _core(lines):
	"""Return (LINES without the blank lines at their end, those blank lines)."""
	n = len(lines)
	while n and not lines[n - 1].strip():
		n -= 1
	return lines[:n], lines[n:]


def _join_added(ours, theirs, style):
	"""Return the lines added by both sides at one place: ours, then theirs.

	With a STYLE (file listed in copies.keep_both) an entry that both sides added word for word is kept once. In a "markdown" file the
	lines before the first added heading belong to the section at this place, so they come before the headings of both sides.
	"""
	if not style or not ours or not theirs:
		return ours + theirs
	rest = []
	if style == "markdown":
		parts = []
		for side in (ours, theirs):
			secs = _sections(side)
			body, blank = _core(secs[0][2]) if len(secs) > 1 else (secs[0][2], [])
			parts.append(body)
			rest += blank + [l for s in secs[1:] for l in s[1] + s[2]]
		ours, theirs = parts
	have = set(_entry_key(e) for e in _entries(ours, style))
	return ours + [l for e in _entries(theirs, style) if not _entry_key(e) or _entry_key(e) not in have for l in e] + rest


def _tidy_sections(merged, ours, theirs):
	"""Return the markdown lines MERGED with a heading or entry that both sides added to one section kept once.

	A heading that stands once in ours and once in theirs but twice in MERGED: the second section is joined to the first one. An entry
	that occurs in a section more often than in ours and in theirs was added by both: the surplus is dropped. Sections whose heading
	path is not unique on one side are left alone.
	"""
	sides = [_sections(x) for x in (ours, theirs)]
	paths = [collections.Counter(s[0] for s in x) for x in sides]
	res = []
	for s in _sections(merged):
		path = s[0]
		first = next((r for r in res if r[0] == path), None)
		if first is not None and all(p[path] == 1 for p in paths):
			body, blank = _core(first[2])
			lead = next((i for i, l in enumerate(s[2]) if l.strip()), len(s[2]))
			more, blank2 = _core(s[2][lead:])
			if body and more:
				gap = [] if re.match(rb"\s*([-*+]|\d+[.)])\s", more[0]) else s[2][:1]
				first[2] = body + gap + more + max(blank, blank2, key=len)
			elif more:
				first[2] = s[2]
			continue
		at = max([i + 1 for i, r in enumerate(res) if r[0][:len(path) - 1] == path[:-1]] or [len(res)]) if path else len(res)
		res.insert(at, s)	# after the last section below its parent: the end, unless the parent was joined to an earlier one
	seen_paths = collections.Counter(r[0] for r in res)
	counts = [collections.Counter((s[0], _entry_key(e)) for s in x for e in _entries(s[2], "markdown")) for x in sides]
	for r in res:
		if seen_paths[r[0]] > 1 or any(p[r[0]] > 1 for p in paths):
			continue
		seen, body = collections.Counter(), []
		for e in _entries(r[2], "markdown"):
			k = (r[0], _entry_key(e))
			seen[k] += 1
			if k[1] and all(c[k] for c in counts) and seen[k] > max(c[k] for c in counts):
				body += _core(e)[1] if body and body[-1].strip() else []
			else:
				body += e
		r[2] = body
	return [l for r in res for l in r[1] + r[2]]


def _misplaced(base, ours, theirs, merged):
	"""Return True when a line that ours or theirs added to a markdown file stands only under another heading in MERGED."""
	lines = lambda ls: collections.Counter((s[0], l.strip()) for s in _sections(ls) for l in s[2] if l.strip())
	b, m = lines(base), lines(merged)
	texts = set(k[1] for k in m)
	return any(n > b[k] and k not in m and k[1] in texts for side in (ours, theirs) for k, n in lines(side).items())


def merge_file(base, ours, theirs, keep_both=False, style="", details=None, swap=False):
	"""merge3 for one file, with the rules for files of config copies.keep_both (STYLE, see _keep_both_style); same result as merge3.

	In a "markdown" file doubled headings and entries are joined afterwards. When an added line would end up under another heading than
	on its own side, the file is merged without keeping both additions instead.
	"""
	found = []
	merged, conflicts, kept = merge3(base, ours, theirs, keep_both or bool(style), style, found, swap)
	if style == "markdown":
		eol = _eol_of(ours)
		if not conflicts:
			bare = bool(merged) and not merged[-1].endswith(b"\n")
			tidy = _tidy_sections(_with_eol(merged, eol), _with_eol(ours, eol), _with_eol(theirs, eol))
			if tidy != _with_eol(merged, eol):
				n = sum(1 for l in merged if l.strip()) - sum(1 for l in tidy if l.strip())
				kept = kept + [(None, "%d line(s) added by both sides kept once" % n)]
				merged = tidy[:-1] + [tidy[-1][:-len(eol)]] if bare and tidy[-1].endswith(eol) else tidy
		if _misplaced(base, ours, theirs, merged):
			found = []
			merged, conflicts, kept = merge3(base, ours, theirs, False, "", found, swap)
	if details is not None:
		details.extend(found)
	return merged, conflicts, kept


# ---- changes inside one line ----

_TOKEN = re.compile(rb"-*[\w\x80-\xff]+(?:[./:-]+[\w\x80-\xff]+)*|[ \t]+|.", re.S)
_WORD = re.compile(rb"[\w\x80-\xff]")


def _list_item(tokens):
	"""Return what makes the inserted TOKENS whole list items: (b"," or b";" or b"|" or b" ", "lead" or "trail"), else None.

	`, "x"` and `"x", ` are items with their separator in front or behind; with blanks as separator only options, bracket groups and
	names with an inner `-`, `.`, `/` or `_` count (`[--force]`, `test-a.py`), because plain words are text, not a list.
	"""
	text = b"".join(tokens)
	core = text.strip()
	for a, b in ((b"(", b")"), (b"[", b"]"), (b"{", b"}")):
		depth = 0
		for ch in (text[i:i + 1] for i in range(len(text))):
			depth += (ch == a) - (ch == b)
			if depth < 0:
				return None
		if depth:
			return None
	if not _WORD.search(core) or any(core.count(q) % 2 for q in (b'"', b"'", b"`")):
		return None
	head, tail = core[:1], core[-1:]
	seps = (b",", b";", b"|")
	if head in seps and tail not in seps and core[1:2] not in seps:
		return head, "lead"
	if tail in seps and head not in seps and core[-2:-1] not in seps:
		return tail, "trail"
	if head in seps or tail in seps or text[:1].isspace() == text[-1:].isspace():
		return None
	if all(re.match(rb"(-+\w|\[.*\]$|[\w\x80-\xff]+([./-]|_(?=\w)))", w) for w in re.findall(rb"\[[^\]]*\]|\S+", core)):
		return b" ", "lead" if text[:1].isspace() else "trail"
	return None


def _item_texts(tokens):
	"""Return the set of list items (else the whole text) in the inserted TOKENS, to find what both sides inserted."""
	text = b"".join(tokens)
	parts = re.split(rb"[,;|]", text) if re.search(rb"[,;|]", text) else text.split() if _list_item(tokens) else [text]
	return set(p.strip() for p in parts if p.strip())


def merge_inline(base, ours, theirs):
	"""Merge one line into which one or both sides only inserted words; return (line, text inserted by ours, by theirs) or None.

	None (a conflict) when a side deletes or replaces a word, when both insert the same item, and when both insert at one place (no word
	of BASE between the insertions) unless these are whole list items of one kind (_list_item): ours first, then theirs.
	"""
	if ours == base == theirs:
		return base, b"", b""
	if not _WORD.search(base):
		return None	# nothing to recognise the line by
	ends = [l[len(l.rstrip(b"\r\n")):] for l in (base, ours, theirs)]
	b, o, t = (_TOKEN.findall(l[:len(l) - len(e)]) for l, e in zip((base, ours, theirs), ends))
	if _cost(b, o) > DIFF_COST_MAX or _cost(b, t) > DIFF_COST_MAX:
		return None
	ins = []	# [first possible place, last possible place, place, inserted tokens, side]
	for side, toks in enumerate((o, t)):
		for r in _regions(b, toks):
			if r[0] != r[1]:
				return None
			ins.append(_span(b, r) + (r[0], r[2], side))
	added = [[x for x in ins if x[4] == side] for side in (0, 1)]
	if any(_item_texts(x[3]) & _item_texts(y[3]) for x in added[0] for y in added[1]):
		return None
	ins.sort(key=lambda x: x[:2])
	out, pos, i = [], 0, 0
	while i < len(ins):
		group, hi = [ins[i]], ins[i][1]
		i += 1
		while i < len(ins) and (ins[i][0] <= hi or not any(_WORD.search(w) for w in b[hi:ins[i][0]])):
			hi = max(hi, ins[i][1])
			group.append(ins[i])
			i += 1
		if len(set(x[4] for x in group)) == 1:	# one side only
			for _lo, _hi, at, rep, _side in sorted(group, key=lambda x: x[2]):
				out += b[pos:at] + rep
				pos = at
			continue
		if len(group) != 2:
			return None
		group.sort(key=lambda x: x[4])
		for at in range(max(x[0] for x in group), min(x[1] for x in group) + 1):
			reps = []
			for _lo, _hi, i1, rep, _side in group:	# the same insertion, moved along equal neighbour tokens to place AT
				k = (at - i1) % len(rep)
				reps.append(rep[k:] + rep[:k])
			if _list_item(reps[0]) and _list_item(reps[0]) == _list_item(reps[1]):
				out += b[pos:at] + reps[0] + reps[1]
				pos = at
				break
		else:
			return None
	end = ends[1] if ends[1] != ends[0] else ends[2]
	return b"".join(out + b[pos:]) + end, b" ".join(b"".join(x[3]).strip() for x in added[0]), b" ".join(b"".join(x[3]).strip() for x in added[1])


def _regions(base, side):
	"""Return [(base start, base end, replacement lines)] for every difference of SIDE against BASE."""
	return [(i1, i2, side[j1:j2]) for tag, i1, i2, j1, j2 in
	        difflib.SequenceMatcher(None, base, side, autojunk=False).get_opcodes() if tag != "equal"]


def _span(base, reg):
	"""Return the base range (lo, hi) a region could take when its pure insertion or deletion slides over identical neighbour lines.

	Changes inside a run of identical lines are placed ambiguously by difflib (one side may show an edit as insert plus delete at
	the other end of the run); hunks are grouped by these ranges, so such changes of both sides always meet in one hunk.
	"""
	i1, i2, rep = reg
	lo, hi = i1, i2
	if i1 == i2 and rep:
		cur = list(rep)
		while lo > 0 and base[lo - 1] == cur[-1]:
			cur = cur[-1:] + cur[:-1]
			lo -= 1
		cur = list(rep)
		while hi < len(base) and base[hi] == cur[0]:
			cur = cur[1:] + cur[:1]
			hi += 1
	elif not rep:
		k = i2 - i1
		while lo > 0 and base[lo - 1] == base[lo + k - 1]:
			lo -= 1
		while hi < len(base) and base[hi] == base[hi - k]:
			hi += 1
	return lo, hi


def _render(base, regs, lo, hi):
	"""Return BASE[lo:hi] with the regions REGS (all inside lo..hi) applied."""
	out, p = [], lo
	for i1, i2, rep in sorted(regs, key=lambda r: (r[0], r[1])):
		out += base[p:i1] + rep
		p = i2
	return out + base[p:hi]


def _eol_of(lines):
	"""Return the line ending of a file given as line list (CRLF when one of its first 50 lines has it)."""
	return b"\r\n" if any(l.endswith(b"\r\n") for l in lines[:50]) else b"\n"


def merge3(base, ours, theirs, keep_both=False, style="", details=None, swap=False):
	"""3-way line merge of the line lists BASE, OURS and THEIRS; return (merged lines, remaining conflict count, kept-both hunks).

	Each kept-both entry is (hunk number, what was kept). Differences that touch or overlap form one hunk; a hunk changed by one side
	only, or identically by both, merges; otherwise it is a conflict (marker block, or both additions kept when KEEP_BOTH and both
	sides only add lines or insert words into lines, see keep_both_hunk). DETAILS (a list) gets one dict per
	conflict for conflict_report. SWAP exchanges the two sides in markers and DETAILS, not in the merge itself.
	"""
	allr = [(r, "o") for r in _regions(base, ours)] + [(r, "t") for r in _regions(base, theirs)]
	spans = {id(r): _span(base, r) for r, _ in allr}
	allr.sort(key=lambda x: (spans[id(x[0])][0], spans[id(x[0])][1]))
	eol = _eol_of(ours)	# conflict markers follow the file's line ending
	names = ("theirs", "ours") if swap else ("ours", "theirs")
	m_ours, m_sep, m_theirs = MARK_OURS[:-1] + eol, MARK_SEP[:-1] + eol, MARK_THEIRS[:-1] + eol
	out, pos, conflicts, kept, n = [], 0, 0, [], 0
	shift = [0, 0]	# line number in ours / theirs minus line number in base
	i = 0
	while i < len(allr):
		lo, hi = spans[id(allr[i][0])]
		grp = [allr[i]]
		i += 1
		while i < len(allr) and spans[id(allr[i][0])][0] <= hi:
			hi = max(hi, spans[id(allr[i][0])][1])
			grp.append(allr[i])
			i += 1
		out += base[pos:lo]
		pos = hi
		o_regs = [r for r, s in grp if s == "o"]
		t_regs = [r for r, s in grp if s == "t"]
		ot, tt = _render(base, o_regs, lo, hi), _render(base, t_regs, lo, hi)
		if not t_regs or ot == tt:
			out += ot
		elif not o_regs:
			out += tt
		else:
			n += 1
			both = keep_both_hunk(ot, base[lo:hi], tt, style, eol) if keep_both else None
			if both is not None:
				out += both[0]
				what = []
				if len(ot) + len(tt) > 2 * (hi - lo) or not both[1] + both[2]:
					what.append("kept %s (+%d line(s)) then %s (+%d line(s))" % (names[0], len(ot) - (hi - lo), names[1], len(tt) - (hi - lo)))
				what += ["words inserted by %s: %s" % (who, _clip(_printable(x), 60)) for who, x in zip(names, both[1:]) if x]
				kept.append((n, "; ".join(what)))
			else:
				conflicts += 1
				first, second = (tt, ot) if swap else (ot, tt)
				if details is not None:
					details.append({"marker": len(out) + 1, "line": lo + shift[1 if swap else 0] + 1, "ours": first, "base": base[lo:hi], "theirs": second})
				out += [m_ours] + _with_eol(first, eol) + [m_sep] + _with_eol(second, eol) + [m_theirs]
		shift = [shift[0] + len(ot) - (hi - lo), shift[1] + len(tt) - (hi - lo)]
	out += base[pos:]
	return out, conflicts, kept


def _printable(data):
	"""Return the bytes DATA as one line of text: no line ending, other control characters as blanks."""
	return "".join(c if c.isprintable() else " " for c in data.decode("utf-8", "replace").rstrip("\r\n"))


def _clip(text, width):
	"""Return TEXT cut to WIDTH characters."""
	return text if len(text) <= width else text[:width - 3] + "..."


def conflict_report(path, details, written):
	"""Return the output lines for the conflicts DETAILS (from merge3) of the file PATH: file, line, then ours, base and theirs.

	At most CONFLICT_ROWS lines per side; a long beginning that is equal on all sides is cut, so the difference is visible. WRITTEN: the
	line number is that of the marker in the written file, else that of the hunk in ours.
	"""
	out = []
	for d in details[:CONFLICTS_SHOWN]:
		out.append("  conflict: %s line %d" % (path, d["marker" if written else "line"]))
		sides = [(name, [_printable(l) for l in d[name]]) for name in ("ours", "base", "theirs")]
		for name, rows in sides:
			shown = []
			for i, row in enumerate(rows[:CONFLICT_ROWS]):
				same = [r[i] for _n, r in sides if len(r) > i]
				equal = len(os.path.commonprefix(same)) if len(set(same)) > 1 else 0
				shown.append(_clip("..." + row[equal - 30:] if equal > 40 else row, CONFLICT_WIDTH))
			if len(rows) > CONFLICT_ROWS:
				shown.append("(+%d more line(s))" % (len(rows) - CONFLICT_ROWS))
			for i, row in enumerate(shown or ["(no line)"]):
				out.append("    %-8s%s" % (name + ":" if i == 0 else "", row))
	if len(details) > CONFLICTS_SHOWN:
		out.append("  conflict: %s: %d more hunk(s)" % (path, len(details) - CONFLICTS_SHOWN))
	return out


def _marker_count(data):
	"""Return the number of `<<<<<<< ours` lines in the bytes DATA."""
	return sum(1 for l in (data or b"").splitlines() if l.startswith(b"<<<<<<< ours"))


def conflict_hunks(target, path):
	"""Return the number of conflict markers (`<<<<<<< ours` lines) in the work-tree file PATH of TARGET."""
	data = _read(os.path.join(target, *path.split("/")))
	return _marker_count(data) if data is not None else 0


def _has_markers(target, path):
	"""Return True when the file PATH of TARGET still holds a conflict block of ours/theirs markers."""
	data = _read(os.path.join(target, *path.split("/"))) or b""
	return b"<<<<<<< ours" in data and b">>>>>>> theirs" in data and conflict_hunks(target, path) > 0


def _unresolved(job, top, paths):
	"""Return those of PATHS that hold more conflict markers in the folder TOP than in JOB's base (markers quoted there are no conflicts)."""
	return [p for p in paths if _has_markers(top, p) and conflict_hunks(top, p) > _marker_count(_base_text(job, p))]


def _described(paths, target):
	"""Return "a.py (2 hunks), b.py (1 hunk)" for the conflicted PATHS."""
	out = []
	for p in paths:
		n = conflict_hunks(target, p)
		out.append("%s (%d hunk%s)" % (p, n, "" if n == 1 else "s") if n else p)
	return ", ".join(out)


# ---- plan and apply ----

def _target_problem(target, rel):
	"""Return why the change to REL cannot be written into TARGET safely ("" when it can): unsafe path, symlink, file/folder clash."""
	parts = rel.split("/")
	if rel.startswith("/") or ".." in parts:
		return "has an unsafe path"
	if _link_in_path(target, rel):
		return "is, or lies below, a symlink in the target"
	p = target
	for part in parts[:-1]:
		p = os.path.join(p, part)
		if os.path.exists(p) and not os.path.isdir(p):
			return "needs a folder where the target has a file"
	if os.path.isdir(os.path.join(target, *parts)):
		return "is a folder in the target"
	return ""


def _case_alias(top, rel):
	"""Look up a manifest path using the spelling stored on disk."""
	name = PC.case_alias(top, os.path.join(*rel.split("/")))
	return name.replace(os.sep, "/") if name else None


def plan_merge(job, info, changes, target, keep_both=False, swap=False):
	"""Decide for every change what the target gets; return (actions, state, totals). Writes nothing.

	An action is {"path", "op" write/delete/skip, "data", "mode", "conflicts", "kept", "details"}. SWAP: see merge3. A mode (permission
	bits) that only the target changed is kept. Raise MergeStop (all problems listed) when
	a file cannot be merged: changed in the copy but deleted in the target, new on both sides with different content, deleted in the
	copy but changed in the target, or changed on both sides and binary/oversized/without base text.
	"""
	base_files = info["manifest"]["files"]
	deleted = {c["path"] for c in changes if c["kind"] == "D"}
	actions, problems, plus, minus, state = [], [], 0, 0, "applied"
	for c in changes:
		rel = c["path"]
		why = _target_problem(target, rel)
		if why:
			problems.append("%s %s; nothing was written" % (rel, why))
			continue
		tpath = os.path.join(target, *rel.split("/"))
		alias = _case_alias(target, rel)
		if alias and c["kind"] == "A" and alias not in deleted:
			problems.append("%s already exists as %s in the target" % (rel, alias))
			continue
		tdata = None if alias else _read(tpath)
		bsha = (base_files.get(rel) or [None])[0]
		mode = c["mode"]
		if c["kind"] == "M" and tdata is not None and mode == base_files[rel][3]:
			mode = _mode(os.stat(tpath))
		cdata = None if c["kind"] == "D" else _read(os.path.join(info["path"], *rel.split("/")))
		bdata = _base_text(job, rel) if c["kind"] != "A" else None
		if bdata is not None and hashlib.sha256(bdata).hexdigest() != bsha:
			bdata = None	# the archived text is not the file the manifest hashed: never merge on a wrong base
		a, d = _delta(bdata, cdata)
		plus, minus = plus + a, minus + d
		if c["kind"] == "A":
			if tdata is None:
				actions.append({"path": rel, "op": "write", "data": cdata, "mode": c["mode"]})
			elif tdata == cdata:
				actions.append({"path": rel, "op": "skip"})
			else:
				problems.append("%s is new in the copy but already exists in the target; merge it by hand or remove one" % rel)
		elif c["kind"] == "D":
			if tdata is None:
				actions.append({"path": rel, "op": "skip"})
			elif hashlib.sha256(tdata).hexdigest() == bsha:
				actions.append({"path": rel, "op": "delete"})
			else:
				problems.append("%s was deleted in the copy but changed in the target since the copy's base" % rel)
		elif tdata is None:
			problems.append("%s was changed in the copy but deleted in the target since the copy's base" % rel)
		elif tdata == cdata:
			actions.append({"path": rel, "op": "write" if mode != _mode(os.stat(tpath)) else "skip", "data": cdata, "mode": mode})
		elif hashlib.sha256(tdata).hexdigest() == bsha:
			actions.append({"path": rel, "op": "write", "data": cdata, "mode": mode})
		elif bdata is None or not _is_text(tdata) or not _is_text(cdata) or len(tdata) > BASE_TEXT_MAX or len(cdata) > BASE_TEXT_MAX or _too_costly(bdata, tdata, cdata):
			problems.append("%s changed on both sides and cannot be merged line by line (binary, oversized, too repetitive or no base text)" % rel)
		else:
			details = []
			merged, nconf, kept = merge_file(_lines(bdata), _lines(tdata), _lines(cdata), keep_both, _keep_both_style(rel), details, swap)
			if nconf:
				state = "conflict"
			actions.append({"path": rel, "op": "write", "data": b"".join(merged), "mode": mode, "conflicts": nconf, "kept": kept, "details": details})
	if problems:
		raise MergeStop("%s: %s" % (job, "; ".join(problems)))
	return actions, state, {"files": len(changes), "plus": plus, "minus": minus}


def _case_actions(target, actions):
	"""Pair a write and deletion before either runs, regardless of lexical order."""
	deletes = {a["path"].casefold(): a for a in actions if a["op"] == "delete"}
	paired = set()
	result = []
	for a in actions:
		rel = a["path"]
		old = deletes.get(rel.casefold())
		if old and a["op"] in ("write", "skip") and old["path"] != rel:
			alias = _case_alias(target, rel)
			if alias == old["path"] or (not os.path.lexists(os.path.join(target, rel))
			                            and os.path.dirname(rel) == os.path.dirname(old["path"])):
				a = dict(a, rename=old["path"])
				paired.add(old["path"])
		result.append(a)
	return [a for a in result if a["path"] not in paired]


def apply_actions(target, actions):
	"""Write the planned actions into TARGET (files written, deleted; emptied folders removed)."""
	for a in _case_actions(target, actions):
		p = os.path.join(target, *a["path"].split("/"))
		if "rename" in a:
			PC.rename_case(target, os.path.normpath(a["rename"]), os.path.normpath(a["path"]))
			if a["op"] == "write" and _read(p) == a["data"] and _mode(os.stat(p)) == a["mode"]:
				continue
		if a["op"] == "write":
			os.makedirs(os.path.dirname(p), exist_ok=True)
			tmp = p + ".smk-tmp"	# written beside the target file, then renamed over it: a crash never leaves a truncated file
			with open(tmp, "wb") as fh:
				fh.write(a["data"])
			PC.apply_mode(tmp, a["mode"])
			PC.replace_atomic(tmp, p)
		elif a["op"] == "delete" and not _case_alias(target, a["path"]):
			os.remove(p)
			d = os.path.dirname(p)
			while os.path.normcase(os.path.abspath(d)) != os.path.normcase(os.path.abspath(target)):
				try:
					os.rmdir(d)
				except OSError:
					break
				d = os.path.dirname(d)


# ---- tests ----

def test_argv(spec):
	"""Return the argv of a test command given as a list or a shell-like string (None for an empty spec)."""
	if not spec:
		return None
	if isinstance(spec, (list, tuple)):
		return [str(x) for x in spec]
	return PC.split_command(spec)


def run_tests(target, argv, job):
	"""Run the test command ARGV in TARGET, log its output to <copies dir>/logs/JOB-test.log; return (passed, log path, tail lines)."""
	log = os.path.join(copies_dir(), "logs", job + "-test.log")
	os.makedirs(os.path.dirname(log), exist_ok=True)
	if argv and argv[0].endswith(".py"):
		argv = [sys.executable] + list(argv)
	try:
		r = subprocess.run(argv, cwd=target, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TEST_TIMEOUT_S)
		rc, text = r.returncode, r.stdout.decode("utf-8", "replace")
	except subprocess.TimeoutExpired as ex:
		rc, text = 124, ((ex.stdout or b"").decode("utf-8", "replace") if isinstance(ex.stdout, bytes) else "") + "\ntest command timed out after %s\n" % PC.format_seconds(TEST_TIMEOUT_S)
	except OSError as ex:
		rc, text = 127, "cannot run %s: %s\n" % (argv[0], ex)
	with open(log, "w", encoding="utf-8") as fh:
		fh.write(text)
	return rc == 0, log, [l for l in text.splitlines() if l.strip()][-12:]


# ---- merge-copies ----

def _test_failures(output):
	"""List up to ten distinct failed files and unittest names, including failures before the log tail."""
	names = []
	for line in output.splitlines():
		line = line.strip()
		match = (re.match(r"FAIL (\S+\.py)(?:\s|$)", line)
		         or re.match(r"(?:FAIL|ERROR):\s+([\w.]+(?: \([\w.]+\))?)(?:$| [(\[])", line)
		         or re.fullmatch(r"([\w.]+(?: \([\w.]+\))?) \.\.\. (?:FAIL|ERROR)", line))
		if match:
			name = _clip(match.group(1), 200)
			if name not in names:
				if len(names) == 10:
					return ", ".join(names) + ", ..."
				names.append(name)
	return ", ".join(names)


def _test_summary(ok, log):
	"""Summarize the full log for the merge result and its check events."""
	try:
		with open(log, encoding="utf-8", errors="replace") as fh:
			output = fh.read()
	except OSError:
		output = ""
	found = re.findall(r"(\d+)\s+PASS\D{0,12}?(\d+)\s+FAIL", output)
	text = ("PASS" if ok else "FAIL") + (" (%s PASS, %s FAIL)" % found[-1] if found else "")
	if not ok:
		names = _test_failures(output)
		text += (" [%s]" % names if names else "") + " (log %s)" % log
	return text


def _record_check(attempt, ok, text):
	"""Add one "check" event per task of the batch for a test run: scope (default pack or targeted), outcome and batch id.

	The event names every job of the batch and never one culprit: a failing batch is a result of the whole batch."""
	try:
		led = M._submod("ledger")
		jobs = attempt["jobs"]
		tasks = {int(x) for e in M.read_procs() if e.get("kind") == "agent" and any(j in (e.get("agent"), e.get("agent_id")) for j in jobs)
		         for x in e.get("tasks") or [] if str(x).lstrip("Tt").isdigit()}
		if tasks and led.ledger_mode():
			led.ledger_append([{"kind": "t", "id": n, "event": "check", "batch": attempt["batch"], "scope": attempt["scope"],
			                    "outcome": "passed" if ok else "failed", "jobs": list(jobs), "tests": text} for n in sorted(tasks)])
	except Exception as ex:
		print("check event not recorded: %s" % ex, file=sys.stderr)


def _report_tests(job, target, argv, out, det=None, attempt=None):
	"""Run the tests for JOB and return (passed, summary), with an empty summary when no tests are configured.

	A failure always prints the log tail through OUT; the passing line goes through DET (verbose output only, default OUT).
	"""
	if not argv:
		return True, ""
	det = det or out
	ok, log, last = run_tests(target, argv, job)
	text = _test_summary(ok, log)
	if attempt:
		_record_check(attempt, ok, text)
	if ok:
		det("  tests: %s (%s; log %s)" % ("PASS", " ".join(argv), log))
	else:
		out("  tests: FAIL (%s; log %s)" % (" ".join(argv), log))
		for l in last:
			out("    | " + l)
	return ok, text


def _reverted(info, changes, target):
	"""Return True when every change of the copy is absent from TARGET (each file is in its pre-merge state), e.g. after a revert."""
	files = info["manifest"]["files"]
	for c in changes:
		t = None if _case_alias(target, c["path"]) else _read(os.path.join(target, *c["path"].split("/")))
		bsha = (files.get(c["path"]) or [None])[0]
		same_as_base = t is not None and hashlib.sha256(t).hexdigest() == bsha
		if c["kind"] == "A":
			ok = t is None
		elif c["kind"] == "D":
			ok = same_as_base
		else:
			ok = same_as_base and c["sha"] != bsha
		if not ok:
			return False
	return True


def _record_merge(job, rec, changes):
	"""T282: add a "merge" event (agent, counts, changed paths) to the ledger of every task the agent was registered for (t-trace)."""
	try:
		led = M._submod("ledger")
		tasks = [int(x) for e in M.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id")) for x in e.get("tasks") or []]
		if tasks and led.ledger_mode():
			led.ledger_append([{"kind": "t", "id": n, "event": "merge", "agent": job, "files": rec["files"], "plus": rec["plus"], "minus": rec["minus"],
			                    "paths": [c["path"] for c in changes][:100]} for n in sorted(set(tasks))])
	except Exception:
		pass


def _report_kept(actions, out):
	"""Print every hunk of ACTIONS in which the additions of both sides were kept; return the number of hunks."""
	hunks = 0
	for a in actions:
		for n, what in a.get("kept") or []:
			hunks += 1 if n else 0
			out("  keep-both: %s%s: %s" % (a["path"], " hunk %d" % n if n else "", what))
	return hunks


def _check_refresh_markers(job, top, reg):
	"""Raise MergeStop while files of the copy TOP still hold the conflict markers that copy-refresh --write-markers put there."""
	left = _unresolved(job, top, ((reg.get(job) or {}).get("refresh") or {}).get("conflicts") or [])
	if left:
		raise MergeStop("%s: the copy still has conflict markers of copy-refresh in %s; resolve them in %s first" % (job, _described(left, top), top))


def merge_one(job, target, argv, opts, reg, out):
	"""Merge the copy of JOB into TARGET (scan, plan, write, test); return the totals dict. Raise MergeStop to stop.

	Output is one summary line per copy (applied / skipped / dry-run result with test counts and keep-both hunks); the detail lines
	(header, test command and log) only with opts["verbose"]. Conflicts, refusals and failing tests are always printed in full
	(through MergeStop or OUT). opts["keep_both"] resolves hunks where both sides only add lines.
	"""
	def det(line):
		"""Print LINE only in verbose mode."""
		if opts.get("verbose"):
			out(line)

	def summary(text):
		"""Print the one-line summary of this copy (compact mode only)."""
		if not opts.get("verbose"):
			out("%s: %s" % (job, text))

	info = copy_info(job, reg)
	warning = source_advance_warning(job, reg[job])
	if warning:
		out(warning)
	if os.path.exists(_next_base_path(job)):
		raise MergeStop("%s: a refresh of the copy was interrupted; run copy-refresh %s to finish it" % (job, job))
	_check_refresh_markers(job, info["path"], reg)
	changes = scan_changes(info)
	sha = changes_sha(changes)
	last = (reg.get(job) or {}).get("merge") or {}
	same_target = _same(last.get("target"), target)
	if not changes:
		det("%s: no changes in %s" % (job, info["path"]))
		summary("no changes")
		return {"files": 0, "plus": 0, "minus": 0}
	if same_target and not opts["force"] and not opts["dry"]:
		if last.get("sha") == sha:
			if last.get("state") == "applied":
				if not _reverted(info, changes, target):
					det("%s: already applied (same changes), skipped" % job)
					summary("already applied, skipped")
					return {"files": 0, "plus": 0, "minus": 0}
				det("%s: recorded as applied, but the target holds none of the changes (reverted?); applying again" % job)
			if last.get("state") in ("conflict", "tests-failed") and _reverted(info, changes, target):
				det("%s: recorded as %s, but the target holds none of the changes (reverted?); applying again" % (job, last["state"]))
			elif last.get("state") in ("conflict", "tests-failed"):
				left = _unresolved(job, target, last.get("conflicts") or [])
				if left:
					raise MergeStop("%s: conflicts still unresolved in %s: %s. Fix the markers, then run the same "
					                "merge-copies command again" % (job, target, _described(left, target)))
				det("%s: %s earlier, now resolved" % (job, "had conflicts" if last["state"] == "conflict" else "tests failed"))
				tested = ""
				if not opts["test_end"]:
					ok, tested = _report_tests(job, target, argv, out, det, opts.get("attempt"))
					if not ok:
						update_registry(job, {"merge": dict(last, state="tests-failed", conflicts=[], ts=_now())})
						raise MergeStop("%s: tests failed after resolution. %s. Fix them and rerun the same command." % (job, tested))
				update_registry(job, {"merge": dict(last, state="applied", conflicts=[], ts=_now())})
				summary("%s earlier, now resolved%s" % ("had conflicts" if last["state"] == "conflict" else "tests failed",
				                                        ", tests " + tested if tested else ""))
				return {"files": 0, "plus": 0, "minus": 0}
		elif last.get("state") in ("applied", "conflict", "tests-failed"):
			raise MergeStop("%s: the copy changed since it was merged into %s (%s, %s); applying it again would repeat those changes. "
			                "Use --force to apply the current changes anyway" % (job, target, last.get("state"), last.get("ts")))
	if not opts["dry"]:
		left = _unresolved(job, target, [c["path"] for c in changes])
		if left:
			raise MergeStop("%s: the target %s has unresolved conflicts (%s); resolve them first" % (job, target, ", ".join(left)))
	actions, state, tot = plan_merge(job, info, changes, target, keep_both=opts.get("keep_both", False))
	actions = _case_actions(target, actions)
	det("%s: %d file(s) +%d -%d from %s (base %s)" % (job, tot["files"], tot["plus"], tot["minus"], info["path"], _short(info["base"])))
	for a in actions:
		if "rename" in a:
			out("  %scase-only rename: %s -> %s (record the rename in version control with git mv -f)" %
			    ("would apply " if opts["dry"] else "", a["rename"], a["path"]))
		for line in conflict_report(a["path"], a.get("details") or [], not opts["dry"]):
			out(line)
	if opts["dry"]:
		verdict = {"applied": "applies cleanly", "conflict": "applies WITH CONFLICTS"}[state]
		det("  dry run: %s" % verdict)
		summary("%d file(s) +%d -%d, dry run: %s" % (tot["files"], tot["plus"], tot["minus"], verdict))
		return dict(tot, dry_state=state)
	rec = {"target": target, "sha": sha, "files": tot["files"], "plus": tot["plus"], "minus": tot["minus"], "ts": _now()}
	apply_actions(target, actions)
	kept = _report_kept(actions, out)
	if state == "conflict":
		bad = [a["path"] for a in actions if a.get("conflicts")]
		update_registry(job, {"merge": dict(rec, state="conflict", conflicts=bad)})
		raise MergeStop("%s: applied WITH CONFLICTS in %s%s. Resolve the markers, then run the same merge-copies "
		                "command again (applied copies are skipped)" % (job, _described(bad, target),
		                                                                "; %d add/add hunk(s) kept both" % kept if kept else ""))
	det("  applied to %s" % target)
	tested = ""
	if not opts["test_end"]:
		ok, tested = _report_tests(job, target, argv, out, det, opts.get("attempt"))
		if not ok:
			update_registry(job, {"merge": dict(rec, state="tests-failed")})
			raise MergeStop("%s: tests failed after applying the copy. %s. Fix them in the target and rerun the same command." % (job, tested))
	update_registry(job, {"merge": dict(rec, state="applied")})
	_record_merge(job, rec, changes)
	summary("applied %d file(s) +%d -%d%s%s" % (tot["files"], tot["plus"], tot["minus"], ", %d hunk(s) kept both" % kept if kept else "",
	                                          ", tests " + tested if tested else ""))
	return tot


def merge_copies(jobs, target=None, test=None, no_test=False, test_end=False, dry=False, force=False, out=print, verbose=False,
                 keep_both=False):
	"""Merge the copies of JOBS into TARGET one by one, in the given order; return the exit code (0 done, 1 stopped).

	TARGET defaults to the source the first copy was made from. TEST (string or argv) overrides config copies.test; no_test
	skips tests; test_end runs them once after the last copy instead of after each. dry scans and checks every copy
	against the current target without writing anything (each check is independent of the others).

	Output is compact (one line per copy) unless VERBOSE. KEEP_BOTH resolves add/add hunks (see keep_both_hunk). Without --test,
	config copies.test or --no-test, a target that holds tests/test-kit.sh gets one `test-kit.sh --summary` run after the last copy
	(only when bash exists).
	"""
	reg = read_registry()
	try:
		if target:
			tgt = _abs(target)
			if not os.path.isdir(tgt):
				raise MergeStop("target %s is not a folder" % target)
		else:
			tgt = copy_info(jobs[0], reg).get("source") or ""
			if not os.path.isdir(tgt):
				raise MergeStop("no target: the copy of %s has no local source; pass --target DIR" % jobs[0])
		if not dry:
			owner = M.master_blocks(M.session_pid())
			if owner:
				raise MergeStop("BLOCKED (master lock): merge-copies is master-only. Master is %s." % owner)
		argv = None if no_test else test_argv(test if test is not None else _cfg().get("test"))
		scope = "targeted"
		if not argv and not no_test and not dry and os.path.isfile(os.path.join(tgt, "tests", "test-kit.sh")):
			scope = "default"
			if shutil.which("bash"):
				argv, test_end = ["bash", os.path.join("tests", "test-kit.sh"), "--summary"], True	# summary-only run once after the last copy
			elif verbose:
				out("  tests: tests/test-kit.sh skipped (bash not found)")
		attempt = {"batch": time.strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex(), "scope": scope, "jobs": list(jobs)}
		opts = {"force": force, "dry": dry, "test_end": test_end, "verbose": verbose, "keep_both": keep_both, "attempt": attempt}
		out("merge-copies into %s%s: %s" % (tgt, " (dry run)" if dry else "", ", ".join(jobs)))
		if not argv and not dry and verbose:
			out("  tests: none (pass --test CMD or set copies.test in the config)")
		tot = {"files": 0, "plus": 0, "minus": 0}
		bad = 0
		for job in jobs:
			try:
				with _copy_lock(job):
					current = read_registry()
					r = merge_one(job, tgt, argv, opts, current, out)
					status = next((e.get("status") for e in M.read_procs() if e.get("agent") == job and e.get("kind") == "agent"), None)
					status = status or os.path.join(M.TOOLING.get("status_dir", "docs/agent-status"), job + ".md")
					try:
						if M.collect_status(job, current[job]["path"], status, force=force, dry=dry):
							out("%s: %s status to project" % (job, "would copy" if dry else "copied"))
					except OSError as ex:
						raise MergeStop("%s: status left in the copy: %s" % (job, ex))
			except MergeStop as ex:
				if not dry:
					raise
				out("  dry run: would stop: %s" % ex)	# a dry run checks every copy, each against the current target
				r = {"dry_state": "failed"}
			for k in tot:
				tot[k] += r.get(k, 0)
			bad += 1 if r.get("dry_state") not in (None, "applied") else 0
		if dry:
			out("dry run: %d of %d cop%s would not apply cleanly; nothing written" % (bad, len(jobs), "y" if len(jobs) == 1 else "ies"))
			return 1 if bad else 0
		if test_end and argv:
			ok, tested = _report_tests("merge-copies", tgt, argv, out, out if verbose else (lambda line: None), attempt)
			if not ok:
				raise MergeStop("tests failed after the last copy. %s. Fix them in the target." % tested)
			if not verbose:
				out("tests after the last copy: %s" % tested)
		out("done: %d file change(s) +%d -%d in %s; nothing committed. Review the changes in the target, then commit."
		    % (tot["files"], tot["plus"], tot["minus"], tgt))
		return 0
	except MergeStop as ex:
		out("STOPPED: %s" % ex)
		return 1


# ---- copy-refresh ----

def _sha_now(top, rel):
	"""Return the sha256 of REL, or None when that exact spelling does not exist."""
	try:
		return None if _case_alias(top, rel) else _sha_file(os.path.join(top, *rel.split("/")))
	except OSError:
		return None


def _adopt_base(job, done=None):
	"""Make the base data prepared in JOB.next.zip the base of the copy; return the paths left on the old base.

	Only files that hold their refreshed content move on: those in DONE, or (DONE None: after an interrupted refresh) those whose content
	equals the planned one. The others keep their old base entry, so every file always fits its base.
	"""
	info = copy_info(job)
	files, left, new = dict(info["manifest"]["files"]), [], set()
	tmp = _base_zip_path(job) + ".smk-tmp"
	with zipfile.ZipFile(_next_base_path(job)) as nxt, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as out:
		for rel, (entry, write, sha) in json.loads(nxt.read("next.json").decode("utf-8")).items():
			if write and not (rel in done if done is not None else _sha_now(info["path"], rel) == sha):
				left.append(rel)
				continue
			new.add(rel)
			files.pop(rel, None)
			if entry:
				files[rel] = entry
		texts = set(nxt.namelist())
		for rel in sorted(new):
			if rel in files and "text/" + rel in texts:
				out.writestr(rel, nxt.read("text/" + rel))
		if zipfile.is_zipfile(_base_zip_path(job)):
			with zipfile.ZipFile(_base_zip_path(job)) as old:
				for rel in old.namelist():
					if rel in files and rel not in new:
						out.writestr(rel, old.read(rel))
	PC.replace_atomic(tmp, _base_zip_path(job))
	for rel in new:
		info["manifest"].get("hardlinks", {}).pop(rel, None)
	M._write_state_json(_manifest_path(job), dict(info["manifest"], id=_base_id(files), files=files))
	fields = {"base": _base_id(files), "files": len(files)}
	refresh = (read_registry().get(job) or {}).get("refresh") or {}
	if not left and _same(refresh.get("target"), info["source"]) and "base_commit" in refresh:
		fields["base_commit"] = refresh["base_commit"]
	update_registry(job, fields, drop=("merge",))
	os.remove(_next_base_path(job))
	return sorted(left)


def _plan_refresh(job, info, target, mine, new, keep_both):
	"""Decide what the copy gets from TARGET; return (all actions, those that change a file, prepared base {path: (entry, data)}).

	MINE / NEW: the changes of the copy / of the target against the base. The files both changed are planned by plan_merge exactly as
	merge-copies would merge them, so a later merge gives the same result. Raise MergeStop when a file cannot be merged.
	"""
	top, base = info["path"], info["manifest"]["files"]
	actions = plan_merge(job, info, mine, target, keep_both, swap=True)[0]
	mine, new = {c["path"]: c for c in mine}, {c["path"]: c for c in new}
	nxt = {}
	for rel in sorted(set(mine) | set(new)):
		p = os.path.join(target, *rel.split("/"))
		st = os.stat(p) if os.path.isfile(p) and not _case_alias(target, rel) else None
		data = _read(p) if st else None
		want = new[rel]["sha"] if rel in new else (base.get(rel) or [None])[0]
		if (hashlib.sha256(data).hexdigest() if data is not None else None) != want:
			raise MergeStop("%s: %s changed in the target during the refresh; nothing was written, run the command again" % (job, rel))
		if rel in new:
			nxt[rel] = ([want, st.st_size, st.st_mtime_ns, _mode(st)] if st else None, data)
	todo, problems = [], []
	for a in actions:	# the copy gets what merge-copies would leave in the target
		own = mine[a["path"]]
		if a["op"] == "skip" and own["kind"] != "D":
			a.update(op="write", data=nxt[a["path"]][1], mode=nxt[a["path"]][0][3])
		if a["op"] == "write" and (hashlib.sha256(a["data"]).hexdigest(), a["mode"]) != (own["sha"], own["mode"]):
			todo.append(dict(a, old=own["sha"]))
	for rel in sorted(set(new) - set(mine)):
		why = _target_problem(top, rel).replace("the target", "the copy")
		if why:
			problems.append("%s %s; nothing was written" % (rel, why))
		old = (base.get(rel) or [None])[0]
		todo.append({"path": rel, "op": "delete", "old": old} if nxt[rel][0] is None else
		            {"path": rel, "op": "write", "data": nxt[rel][1], "mode": nxt[rel][0][3], "old": old})
	if problems:
		raise MergeStop("%s: %s" % (job, "; ".join(problems)))
	return actions, todo, nxt


def refresh_copy(job, target=None, keep_both=False, write_markers=False, out=print):
	"""Bring the newer state of TARGET (default: the source of the copy) into the copy of JOB; return the exit code (0 done, 1 stopped).

	Line conflicts are printed and nothing is written, unless WRITE_MARKERS puts the markers into the copy (ours = the copy). Each file is
	replaced atomically, and only while it still has the content the plan was made for, so an agent can go on working in the copy.
	"""
	try:
		with _copy_lock(job):
			info, reg = copy_info(job), read_registry()
			tgt = _abs(target) if target else info["source"] or ""
			if not os.path.isdir(tgt) or _same(tgt, info["path"]):
				raise MergeStop("%s: the target %s is not a folder outside the copy; pass --target DIR" % (job, tgt or "(none)"))
			if os.path.exists(_next_base_path(job)):
				left = _adopt_base(job)
				out("  finished the base of an interrupted refresh%s" % (", still to refresh: " + ", ".join(left) if left else ""))
				info = copy_info(job)
			last = (reg.get(job) or {}).get("merge") or {}
			if last.get("state") in ("conflict", "tests-failed"):
				raise MergeStop("%s: its merge into %s is not finished (%s); finish it with merge-copies first" % (job, last.get("target"), last["state"]))
			_check_refresh_markers(job, info["path"], reg)
			base_commit = source_head(tgt)
			mine = scan_changes(info)
			new = scan_changes(dict(info, path=tgt), [M.STATE, copies_dir(), info["path"]], "the target")
			left = _unresolved(job, tgt, sorted(set(c["path"] for c in mine + new)))
			if left:
				raise MergeStop("%s: the target %s has unresolved conflicts (%s); resolve them first" % (job, tgt, _described(left, tgt)))
			if not new:
				if _same(tgt, info["source"]) and base_commit != info["base_commit"]:
					update_registry(job, {"base_commit": base_commit})
				out("%s: already up to date with %s" % (job, tgt))
				return 0
			actions, todo, nxt = _plan_refresh(job, info, tgt, mine, new, keep_both)
			bad = [a["path"] for a in actions if a.get("conflicts")]
			for a in actions:
				for line in conflict_report(a["path"], a.get("details") or [], write_markers):
					out(line)
			if bad and not write_markers:
				raise MergeStop("%s: the copy and the target changed the same lines in %s; nothing was written. Change the copy so that the lines "
				                "agree, or use --write-markers to get the conflict markers (ours = the copy) into the copy" % (job, ", ".join(bad)))
			_write_refresh(job, info["path"], todo, nxt, {"target": tgt, "ts": _now(), "files": len(new), "conflicts": bad,
			                                           "base_commit": base_commit})
			kept = _report_kept(actions, out)
			out("%s: refreshed from %s: %d changed file(s) there, %d written into the copy%s" % (
			    job, tgt, len(new), len(todo), ", %d hunk(s) kept both" % kept if kept else ""))
			if bad:
				raise MergeStop("%s: conflict markers written into the copy: %s. Resolve them there (ours = the copy, theirs = the target)"
				                % (job, _described(bad, info["path"])))
			return 0
	except MergeStop as ex:
		out("STOPPED: %s" % ex)
		return 1


def _write_refresh(job, top, todo, nxt, rec):
	"""Write the actions TODO into the copy TOP and make NXT ({path: (manifest entry or None, data)}) its base; REC is kept in the registry.

	Raise MergeStop when a file no longer has the content the plan was made for: before the first write nothing is changed, later the files
	written so far stay refreshed and the same command continues with the rest.
	"""
	before = {a["path"]: a["old"] for a in todo}
	after = {a["path"]: hashlib.sha256(a["data"]).hexdigest() if a["op"] == "write" else None for a in todo}
	todo = _case_actions(top, todo)

	def changed_now(a):
		"""Check both names of a rename before moving the old one."""
		rel, old = a["path"], a.get("rename")
		alias = _case_alias(top, rel)
		if old:
			# An earlier sibling may already have changed the parent folder's spelling.
			actual = _case_alias(top, old) or old
			if os.path.basename(actual) != os.path.basename(old) or _sha_now(top, actual) != before[old]:
				return True
			if alias or rel == actual:
				return (alias or rel) != actual
		return bool(alias) or _sha_now(top, rel) != before[rel]

	changed = [a["path"] for a in todo if changed_now(a)]
	if changed:
		raise MergeStop("%s: changed in the copy during the refresh: %s; nothing was written, run the command again" % (job, ", ".join(changed)))
	tmp = _next_base_path(job) + ".smk-tmp"
	with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
		zf.writestr("next.json", json.dumps({rel: [e, rel in after, after.get(rel)] for rel, (e, _data) in nxt.items()}))
		for rel, (_e, data) in nxt.items():
			if data is not None and len(data) <= BASE_TEXT_MAX and _is_text(data):
				zf.writestr("text/" + rel, data)
	PC.replace_atomic(tmp, _next_base_path(job))
	update_registry(job, {"refresh": rec})	# before the first write: a stopped refresh may already have written conflict markers
	done = set()
	try:
		for a in todo:
			if changed_now(a):
				raise MergeStop("%s: %s changed in the copy during the refresh; %d of %d file(s) were written, run the command again for the "
				                "rest" % (job, a["path"], len(done), len(after)))
			apply_actions(top, [a])
			done.add(a["path"])
			if "rename" in a:
				done.add(a["rename"])
	except OSError as ex:
		raise MergeStop("%s: cannot write %s (%s); %d of %d file(s) were written, run the command again for the rest" % (job, a["path"], ex, len(done), len(after)))
	finally:
		_adopt_base(job, done)


# ---- listing ----

def list_overlap(out=print):
	"""Print the files changed in more than one open copy of the same source, with the job names; return 0.

	Open: the folder exists and its present changes are not applied yet. A copy that cannot be checked is named.
	"""
	reg, found, count = read_registry(), {}, 0
	for job in sorted(reg):
		if not os.path.isdir(reg[job].get("path") or ""):
			continue
		try:
			changes = scan_changes(copy_info(job, reg))
		except MergeStop as ex:
			out("%s: not checked: %s" % (job, ex))
			continue
		m = reg[job].get("merge") or {}
		if m.get("state") == "applied" and m.get("sha") == changes_sha(changes):
			continue
		count += 1
		for c in changes:
			found.setdefault((os.path.normcase(os.path.realpath(reg[job].get("source") or "?")), c["path"]), []).append(job)
	both = [k for k in sorted(found) if len(found[k]) > 1]
	for k in both:
		out("%s: %s" % (k[1] if len(set(x[0] for x in both)) == 1 else os.path.join(k[0], *k[1].split("/")), ", ".join(found[k])))
	out("%d file(s) changed in more than one of %d open cop%s" % (len(both), count, "y" if count == 1 else "ies"))
	return 0


def list_copies(out=print):
	"""Print one line per registered copy: job, path, base, changed files and the last merge state; return 0."""
	reg = read_registry()
	if not reg:
		out("no copies registered (%s)" % registry_path())
		return 0
	for job in sorted(reg):
		e = reg[job]
		p = e.get("path") or "?"
		if os.path.isdir(p):
			try:
				changed = "%d changed path(s)" % len(scan_changes(copy_info(job, reg)))
			except MergeStop:
				changed = "status unknown"
		else:
			changed = "folder gone"
		m = e.get("merge") or {}
		ms = ("; merge %s into %s at %s" % (m.get("state"), m.get("target"), m.get("ts"))) if m else ""
		out("%s: %s (base %s of %s): %s%s" % (job, p, _short(e.get("base")), e.get("source") or "?", changed, ms))
	return 0


def copy_path(job):
	"""Return the registered copy folder of JOB, or None (used by `procs` to show where an agent works)."""
	try:
		return (read_registry().get(job) or {}).get("path")
	except Exception:
		return None


def cli(cmd, raw_args):
	"""Entry point of the `copy`, `copies`, `copy-refresh` and `merge-copies` commands; return the exit code."""
	args = list(raw_args)
	try:
		if cmd == "copy":
			source, dest = M._opt(args, "--source"), M._opt(args, "--dest")
			if len(args) != 1 or args[0].startswith("-"):
				sys.stderr.write(USAGE[cmd] + "\n")
				return 2
			return make_copy(args[0], source, dest)
		if cmd == "copies":
			if args not in ([], ["--overlap"]):
				sys.stderr.write(USAGE[cmd] + "\n")
				return 2
			return list_overlap() if args else list_copies()
		if cmd == "copy-refresh":
			target = M._opt(args, "--target")
			jobs = [a for a in args if a not in ("--keep-both", "--write-markers")]
			if len(jobs) != 1 or jobs[0].startswith("-"):
				sys.stderr.write(USAGE[cmd] + "\n")
				return 2
			return refresh_copy(jobs[0], target, keep_both="--keep-both" in args, write_markers="--write-markers" in args)
		flags = {f: f in args for f in ("--no-test", "--test-end", "--dry-run", "--force", "--keep-both", "--verbose")}
		args = [a for a in args if a not in flags]
		target, test = M._opt(args, "--target"), M._opt(args, "--test")
	except SystemExit:
		sys.stderr.write(USAGE[cmd] + "\n")
		return 2
	if not args or any(a.startswith("-") for a in args) or (test and flags["--no-test"]):
		sys.stderr.write(USAGE[cmd] + "\n")
		return 2
	if len(set(args)) != len(args):
		sys.stderr.write("merge-copies: a JOB is listed twice\n")
		return 2
	return merge_copies(args, target=target, test=test, no_test=flags["--no-test"], test_end=flags["--test-end"],
	                    dry=flags["--dry-run"], force=flags["--force"], verbose=flags["--verbose"],
	                    keep_both=flags["--keep-both"])

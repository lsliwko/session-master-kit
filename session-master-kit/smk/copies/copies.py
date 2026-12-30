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
  python3 -I session-master-kit/master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose] [--no-memory]

Config (session-master-config.json, all optional):
  "copies": {"source": "DIR", "dir": "DIR/{job}/repo", "test": "CMD" or ["argv", ...], "ignore": ["glob", ...],
             "keep_both": ["glob", ...]}
  ignore: names or relative paths (fnmatch) left out of copies and merges, on top of .git, .state, .DS_Store and Python bytecode caches.
  keep_both: names or relative paths merged as with --keep-both, entries added by both sides once (default ["CHANGELOG*"]; [] = none).
  An added project has test, ignore, keep_both and hardlink_readonly of its own in projects.KEY.copies, never those of the home.
"""
import contextlib
import fnmatch
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

from smk.ledger import access
from smk.base import side_files, timefmt
from smk.project import agent_env
from smk.base import platform_compat as PC
from smk.base.errors import KitError
# Keep the merge helpers available through the existing copies entry point.
from smk.copies import job_patch, joining, merge_memory
from smk.copies.merge import (
	BASE_TEXT_MAX, DIFF_COST_MAX, CONFLICTS_SHOWN, CONFLICT_ROWS, CONFLICT_WIDTH,
	MARK_OURS, MARK_SEP, MARK_THEIRS, _TOKEN, _WORD,
	_is_text, _lines, _cost, _too_costly, _delta, _only_added, keep_both_hunk, _with_eol,
	_fence, _entries, _entry_key, _sections, _core, _join_added, _tidy_sections, _misplaced,
	merge_file, _list_item, _item_texts, merge_inline, _regions, _span, _render, _eol_of,
	merge3, _printable, _clip, conflict_report, _marker_count,
)
from smk.project import folders, settings

M = globals().get("M")	# injected by master._submod()

JOB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
USAGE = {
	"copy": "usage: master.py copy JOB [--source DIR] [--dest DIR]",
	"copies": "usage: master.py copies [--overlap]",
	"copy-refresh": "usage: master.py copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]",
	"merge-copies": "usage: master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose] [--no-memory]",
}

COPY_LOCK_WAIT = 10	# seconds merge-copies and copy-refresh wait for each other on one copy
TEST_TIMEOUT_S = 3600	# a test command that runs longer is reported as FAIL
DEFAULT_IGNORE = (".git", ".DS_Store", "*.pyc", "*.pyo", "*.state/pycache*")
KEEP_BOTH_DEFAULT = ("CHANGELOG*",)	# config copies.keep_both: files in which lines added by both sides are always kept
CHUNK = 1 << 20


class MergeStop(Exception):
	"""A merge step that cannot continue; the message says why and what to do next."""


# ---- registry helpers ----

def _same(a, b):
	"""Return True when paths A and B name the same folder (symlinks, case on Windows and separators ignored)."""
	if not a or not b:
		return False
	return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _cfg(folder=None):
	"""Return the "copies" block of the home's config (empty dict when missing or not an object); for a FOLDER in an added project `test`,
	`ignore`, `keep_both` and `hardlink_readonly` of that project's own entry instead."""
	reg = getattr(M, "PROJECTS", None)
	key = reg.of(folder) if reg and folder else None
	if key not in (None, "home"):
		return {name: value for name in ("test", "ignore", "keep_both", "hardlink_readonly", "next", "merge_export")
		        if (value := settings.own("copies." + name, key, reg.rows[key])) is not None}
	c = getattr(M, "CONFIG", {}).get("copies")	# no kit is attached where only the merge functions are used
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
	"""Return the folder copies are made from: config copies.source, else the project folder. The folder of an added registered
	project always wins over copies.source, which names a source of the home project."""
	src = _cfg().get("source")
	reg = getattr(M, "PROJECTS", None)
	if project and reg and reg.of(project) not in (None, "home"):
		return project
	return _abs(src) if src else project or M.PROJECT


def project_cfg(project):
	"""The "copies" block of the project key PROJECT."""
	rows = getattr(getattr(M, "PROJECTS", None), "rows", {})
	return _cfg(rows[project]["folder"] if project != "home" and project in rows else None)


def default_dest(job):
	"""Return where `copy JOB` puts the copy: config copies.dir ("{job}" is replaced, else JOB is appended), else <state>/copies/JOB/repo."""
	d = _cfg().get("dir")
	if d:
		d = str(d)
		return _abs(d.replace("{job}", job) if "{job}" in d else os.path.join(d, job))
	old = os.path.join(copies_dir(), job, "repo")
	if os.path.isdir(old):
		return old	# a copy made before stays where it is until its task is closed
	entry = next((e for e in reversed(M.read_procs()) if e.get("kind") == "agent" and e.get("agent") == job), {})
	return os.path.join(entry.get("work_dir") or M.job_folder(job), "copy")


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
	new = os.path.join(copies_dir(), "next", job + ".zip")	# not in base/: there it can be the base of a job "JOB.next"
	old = os.path.join(copies_dir(), "base", job + ".next.zip")	# a refresh of an earlier kit that was interrupted
	return old if os.path.exists(old) and not os.path.exists(new) and not os.path.exists(_manifest_path(job + ".next")) else new


def base_files(job):
	"""Return the paths of all base data of JOB (manifest, text archive, refresh data), for cleaning up. The job's lock file is no part of
	it: whoever holds or waits for it must hold the same file, so it is never removed."""
	return [_manifest_path(job), _base_zip_path(job), _next_base_path(job)]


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


@contextlib.contextmanager
def target_lock(target):
	"""Context manager: only one merge-copies or merge-patches plans and writes the folder TARGET at a time."""
	lock = side_files.lock(os.path.join(str(target), "merge-target"), COPY_LOCK_WAIT)
	try:
		lock.__enter__()
	except OSError as ex:
		raise MergeStop("%s: the target is in use by another merge-copies or merge-patches (%s)" % (target, ex))
	try:
		yield
	finally:
		lock.__exit__()


# ---- tree walking, hashing, copying ----

def _status_folder(source):
	"""A function with the folder of the agent status files of the project that SOURCE belongs to, relative to its root; looked up once."""
	return functools.lru_cache(None)(lambda: PC.posix_path(M.status_rel((M.PROJECTS.of(source) if M.PROJECTS and source else None) or "home")))


def _reports(info):
	"""Places (relative, with "/") where the job of the copy INFO writes its report: the registered one and those of its name in the status
	folders of the project and of the home. A report is collected, never merged as a file of the project."""
	job, top, source = info.get("job"), info["path"], info.get("source")
	if not job:
		return set()
	key = (M.PROJECTS.of(source) if M.PROJECTS and source else None) or "home"
	rows = [e.get("status") or "" for e in M.read_procs() if e.get("kind") == "agent" and e.get("agent") == job]
	paths = [os.path.relpath(p, top) for p in rows if Path(p).is_relative_to(top)] + [M.default_status(job, k, copy=True) for k in (key, "home")]
	return {PC.posix_path(p) for p in paths}


def _ignored(rel, name, cfg, status):
	"""Return True when the file or folder REL (relative path with "/", last part NAME) matches the ignore list of the "copies" settings CFG or
	lies in the folder STATUS() of the agent status files."""
	# Old manifests may still list files inside a directory now skipped by the walk.
	if rel == "merge-target.lock" or any(part in (".state", "__pycache__", folders.TEMP) for part in rel.split("/")):
		return True
	if (rel + "/").startswith(status() + "/"):
		return True
	pats = list(DEFAULT_IGNORE) + [str(x) for x in (cfg.get("ignore") or []) if x]
	return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in pats)


def _keep_both_style(rel, folder=None):
	"""Return how the file REL is treated by config copies.keep_both of FOLDER's project (default CHANGELOG*): "" (not listed), "markdown" or "text"."""
	pats = _cfg(folder).get("keep_both")
	pats = KEEP_BOTH_DEFAULT if pats is None else [pats] if isinstance(pats, str) else pats if isinstance(pats, (list, tuple)) else ()
	name = rel.rsplit("/", 1)[-1]
	if not any(fnmatch.fnmatch(name, str(p)) or fnmatch.fnmatch(rel, str(p)) for p in pats):
		return ""
	ext = os.path.splitext(name)[1].lower()
	return "markdown" if ext in (".md", ".markdown", ".mdx") or (not ext and name.upper().startswith("CHANGELOG")) else "text"


def _walk(top, exclude=(), source=None, strict=False):
	"""Yield (relative path with "/", absolute path) of every regular file under TOP, skipping ignored names, symlinks and the EXCLUDE folders.
	SOURCE: the folder that TOP is a copy of. STRICT: a folder that cannot be listed raises MergeStop instead of being left out, and a listed
	file is also given when it is gone."""
	def failed(ex):
		"""Stop at a folder which is unreadable or vanished after it was listed: its files would count as deleted or not be seen."""
		if strict:
			raise MergeStop("cannot read the folder %s (%s); nothing was written" % (ex.filename, ex.strerror))
	excl = set(os.path.normcase(os.path.realpath(x)) for x in exclude if x)
	status = _status_folder(source or top)
	cfg = _cfg(source or top)
	for dp, dn, fn in os.walk(top, onerror=failed):
		rel_dir = os.path.relpath(dp, top).replace(os.sep, "/")
		rel_dir = "" if rel_dir == "." else rel_dir
		dn[:] = sorted(d for d in dn if not _ignored((rel_dir + "/" + d).lstrip("/"), d, cfg, status)
		               and not (excl and os.path.normcase(os.path.realpath(os.path.join(dp, d))) in excl) and not os.path.islink(os.path.join(dp, d)))
		for n in sorted(fn):
			p = os.path.join(dp, n)
			rel = (rel_dir + "/" + n).lstrip("/")
			if _ignored(rel, n, cfg, status):
				continue
			if strict:	# a file that cannot be looked at would count as deleted
				try:
					regular = stat.S_ISREG(os.lstat(p).st_mode)
				except FileNotFoundError:
					regular = True
				except OSError as ex:
					raise MergeStop("cannot read the file %s (%s); nothing was written" % (p, ex.strerror))
			else:
				regular = not os.path.islink(p) and os.path.isfile(p)
			if regular:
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
	"""Return the folder `copy JOB` writes into: the config copies.dir (before any "{job}"), else the root of the work folders."""
	d = _cfg().get("dir")
	if not d:
		return M._work_root()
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


def fast_copies(clone=None, now=None, target=None):
	"""Tell whether agent copies of the project can be copy-on-write clones: {"state": "on" | "off" | "unknown", "reason": text}.

	The answer comes from a real probe with platform_compat.clone_file: a tiny file is made and cloned on the volume of the copies
	folder and both are removed again. Nothing is written in the project sources. The answer is cached per pair of
	volumes (source folder, copies folder) for FAST_COPIES_TTL seconds, so a dashboard refresh never probes again.
	CLONE replaces clone_file (tests); NOW replaces the clock; TARGET: another folder than that of the agent copies.
	"""
	clone = clone or PC.clone_file
	now = time.time() if now is None else now
	src_dir, src_dev = _existing_dev(default_source())
	target = target or _copies_target()
	dst_dir, dst_dev = _existing_dev(target)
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
		state, reason = _probe_fast(clone, target, dst_dev)
	if state != "unknown":
		_FAST_COPIES[key] = (now, state, reason)
	return {"state": state, "reason": reason}


def _probe_fast(clone, dst_dir, dev):
	"""Clone one temporary file within the volume DEV of the copies folder DST_DIR: in the state folder when that lies on it, else in DST_DIR."""
	place = M.STATE if _existing_dev(M.STATE)[1] == dev else dst_dir
	if not os.path.isdir(dst_dir):
		if place == dst_dir:
			return "unknown", "the copies folder does not exist yet, so the check could not run."
		dst_dir = M.STATE
	try:
		with _temporary_file(place, ".smk-probe-") as path:
			with open(path, "wb") as fh:
				fh.write(b"copy-on-write\n")
			out = os.path.join(dst_dir, os.path.basename(path) + ".clone")
			try:
				ok = clone(path, out)
			finally:
				with contextlib.suppress(OSError):
					os.unlink(out)
	except OSError:
		return "unknown", "%s cannot be written, so the check could not run." % ("the state folder" if place == M.STATE else "the copies folder")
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


def _base_id(files):
	"""Return the id of a manifest: sha256 over its sorted paths and content hashes."""
	h = hashlib.sha256()
	for rel in sorted(files):
		h.update(("%s\0%s\n" % (rel, files[rel][0])).encode("utf-8", "surrogateescape"))
	return h.hexdigest()


def _readonly_paths(source):
	"""Accept only explicit file and directory names relative to SOURCE, never the project root."""
	paths = _cfg(source).get("hardlink_readonly", [])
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
	"""_make_copy under the job's copy lock, so that no clean-up of an earlier copy removes the base data of this one. LOCKED: the caller
	holds the state lock, which a holder of the copy lock may wait for, so a busy copy lock is not waited for."""
	def make():
		return _make_copy(job, source, dest, exclude=exclude, locked=locked)

	if not JOB_NAME.match(job):
		return make()	# refused there
	os.makedirs(os.path.join(copies_dir(), "base"), exist_ok=True)
	lock = PC.state_files().locked(os.path.join(copies_dir(), "base", job), 0 if locked else COPY_LOCK_WAIT)
	try:
		lock.__enter__()
	except OSError as ex:
		sys.stderr.write("copy: %s: the copy is in use by a merge, a refresh or a clean-up; repeat (%s)\n" % (job, ex))
		return 1
	try:
		return make()
	finally:
		lock.__exit__(None, None, None)


def _make_copy(job, source, dest, *, exclude, locked):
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
	from smk.session import work_zone
	entry = next((e for e in reversed(M.read_procs()) if e.get("kind") == "agent" and e.get("agent") == job), {})
	own = not os.path.islink(dst) and _same(os.path.dirname(dst), entry.get("work_dir") or M.job_folder(job))	# a job of before keeps its copy in its own folder
	work_zone.require(os.path.dirname(dst) if own else dst, "copy", old_jobs=own)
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
	from smk.session import work_zone
	if work_zone.in_smk(dst):
		folders.project_temp(os.path.dirname(dst.split(os.sep + folders.TEMP + os.sep)[0] + os.sep))	# hides .smk
	os.makedirs(dst, exist_ok=False)
	try:
		base_commit = source_head(src)
		if os.path.exists(_next_base_path(job)):
			os.remove(_next_base_path(job))	# left by a killed refresh of an earlier copy
		clone = _probe_clone(src, dst)
		readonly = () if clone else _readonly_paths(src)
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
	"""Return {"job", "path", "base", "source", "manifest"} for JOB from the registry; raise MergeStop when there is no usable copy."""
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
	return {"job": job, "path": e["path"], "base": e.get("base") or manifest.get("id"), "source": e.get("source"),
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


def scan_changes(info, exclude=(), where="the copy", first=False):
	"""Return the changes of a copy against its manifest as [{"path", "kind" A/M/D, "sha", "mode"}] sorted by path.
	FIRST: stop at the first added or changed file and return it alone, for a caller that only asks whether there is a change.

	INFO "path" may also name another folder (copy-refresh scans the target): WHERE names it in messages, EXCLUDE lists folders to skip.
	"""
	man = info["manifest"]
	files = man["files"]
	racy_ns = int(man.get("created_ns", 0)) - 3 * 10 ** 9	# a file touched about when the copy was made is hashed even if size and time match
	out, seen, cfg, reports = [], set(), _cfg(info.get("source")), _reports(info)
	busy = "%s changed in %s while it was read; nothing was written, try again"
	for rel, p in _walk(info["path"], exclude, info.get("source"), strict=True):
		seen.add(rel)
		if rel in reports:
			continue
		e = files.get(rel)
		try:
			st = os.stat(p)
		except (FileNotFoundError, NotADirectoryError):
			if e is None:
				continue	# a new file which is gone again
			raise MergeStop(busy % (rel, where))	# only a file missing in the listing counts as deleted
		if e is None:
			out.append({"path": rel, "kind": "A", "sha": None if first else _sha_file(p), "mode": _mode(st)})
			if first:
				return out
			continue
		identity = man.get("hardlinks", {}).get(rel)
		if not PC.is_windows() and not identity and st.st_size == e[1] and st.st_mtime_ns == e[2] and e[2] < racy_ns and _mode(st) == e[3] \
		        and st.st_ctime_ns < int(man.get("created_ns", 0)) - 10 ** 8:	# a restored mtime cannot hide a later write: the change time shows it
			continue
		linked = identity == [st.st_dev, st.st_ino]
		sha = None if linked and _mode(st) != e[3] else _sha_file(p)
		if sha != e[0] or _mode(st) != e[3]:
			if linked:
				msg = "read-only hard link modified: %s in %s. Check the shared source before continuing" % (rel, info["path"])
				sys.stderr.write("WARNING: " + msg + "\n")
				raise MergeStop(msg)
			out.append({"path": rel, "kind": "M", "sha": sha, "mode": _mode(st)})
			if first:
				return out
	status = _status_folder(info.get("source"))
	for rel in files:
		parts = rel.split("/")
		if rel not in seen and rel not in reports and not any(_ignored("/".join(parts[:i + 1]), n, cfg, status) for i, n in reversed(list(enumerate(parts)))):
			try:
				there = stat.S_ISREG(os.lstat(os.path.join(info["path"], *parts)).st_mode) and all(	# under this very name: a file system can
					n in os.listdir(os.path.join(info["path"], *parts[:i])) for i, n in enumerate(parts))	# also open it by one in other letter case
			except (FileNotFoundError, NotADirectoryError):
				there = False
			except OSError as ex:
				raise MergeStop("cannot read %s in %s (%s); nothing was written" % (rel, where, ex.strerror))
			if _link_in_path(info["path"], rel):
				raise MergeStop("%s is a symlink in %s (it was a file in the base); symlinks are not transferred: "
				                "replace it with a regular file or restore the file" % (rel, where))
			if there:
				raise MergeStop(busy % (rel, where))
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
	"""Return the bytes of the file PATH, or None when there is no file; raise MergeStop when it cannot be read."""
	try:
		with open(path, "rb") as fh:
			return fh.read()
	except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
		return None
	except OSError as ex:
		if os.path.isdir(path):	# Windows refuses to open a folder with PermissionError
			return None
		raise MergeStop("cannot read %s (%s)" % (path, ex.strerror))


def _base_text(job, rel):
	"""Return the base content of REL from JOB's base archive, or None (binary, too large or not in the base)."""
	try:
		with zipfile.ZipFile(_base_zip_path(job)) as zf:
			return zf.read(rel)
	except (OSError, KeyError, zipfile.BadZipFile):
		return None


class _BaseTexts:
	"""_base_text() of many files of JOB: the archive is opened once, at the first text asked for, and closed at the end of the block."""

	def __init__(self, job):
		"""Remember the job; nothing is opened yet."""
		self.job, self.archive = job, None

	def __enter__(self):
		return self

	def __exit__(self, *_):
		"""Close the archive: Windows cannot replace an open one."""
		if self.archive:
			self.archive.close()

	def get(self, rel):
		"""The base content of REL, or None like _base_text()."""
		try:
			if self.archive is None:
				self.archive = zipfile.ZipFile(_base_zip_path(self.job))
			return self.archive.read(rel)
		except (OSError, KeyError, zipfile.BadZipFile):
			return None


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


def plan_merge(job, info, changes, target, keep_both=False, swap=False, record=True, memory=True, count=True):
	"""Decide for every change what the target gets; return (actions, state, totals). Writes nothing. COUNT False: no line totals.

	An action is {"path", "op" write/delete/skip, "data", "mode", "conflicts", "kept", "details"}. SWAP: see merge3. A mode (permission
	bits) that only the target changed is kept. Raise MergeStop (all problems listed) when
	a file cannot be merged: changed in the copy but deleted in the target, new on both sides with different content, deleted in the
	copy but changed in the target, or changed on both sides and binary/oversized/without base text; also when a file of the copy is not
	the one that CHANGES (scan_changes) names any more.
	"""
	with _BaseTexts(job) as texts:
		return _plan_merge(job, info, changes, target, keep_both, swap, record, memory, count, texts)


def _plan_merge(job, info, changes, target, keep_both, swap, record, memory, count, texts):
	"""plan_merge() with the base texts TEXTS."""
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
		planned = len(actions)
		bsha = (base_files.get(rel) or [None])[0]
		mode = c["mode"]
		tmode = None if tdata is None else _mode(os.stat(tpath))	# one look: the plan and its check mean the same file
		if c["kind"] == "M" and tdata is not None and mode == base_files[rel][3]:
			mode = tmode
		cdata = _read(os.path.join(info["path"], *rel.split("/")))
		if c["kind"] == "D" and cdata is not None and _case_alias(info["path"], rel):
			cdata = None	# only its new spelling is there
		if (None if cdata is None else hashlib.sha256(cdata).hexdigest()) != c["sha"]:
			problems.append("%s changed in the copy while it was read; nothing was written, run the command again" % rel)
			continue
		bdata = texts.get(rel) if c["kind"] != "A" else None
		if bdata is not None and hashlib.sha256(bdata).hexdigest() != bsha:
			bdata = None	# the archived text is not the file the manifest hashed: never merge on a wrong base
		a, d = _delta(bdata, cdata) if count else (0, 0)
		plus, minus = plus + a, minus + d
		if c["kind"] == "A":
			if tdata is None:
				actions.append({"path": rel, "op": "write", "data": cdata, "mode": c["mode"]})
			elif tdata == cdata:
				actions.append({"path": rel, "op": "skip"})
			elif any(o["kind"] == "D" and o["path"] != rel and PC.spelling(o["path"]) == PC.spelling(rel)
			         and hashlib.sha256(tdata).hexdigest() == (base_files.get(o["path"]) or [None])[0] for o in changes):
				actions.append({"path": rel, "op": "write", "data": cdata, "mode": c["mode"]})	# renamed before, the content not yet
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
			actions.append({"path": rel, "op": "write" if mode != tmode else "skip", "data": cdata, "mode": mode})
		elif hashlib.sha256(tdata).hexdigest() == bsha:
			actions.append({"path": rel, "op": "write", "data": cdata, "mode": mode})
		elif bdata is None or not _is_text(tdata) or not _is_text(cdata) or len(tdata) > BASE_TEXT_MAX or len(cdata) > BASE_TEXT_MAX or _too_costly(bdata, tdata, cdata):
			problems.append("%s changed on both sides and cannot be merged line by line (binary, oversized, too repetitive or no base text)" % rel)
		else:
			details = []
			merged, nconf, kept = merge_file(_lines(bdata), _lines(tdata), _lines(cdata), keep_both, _keep_both_style(rel, target), details, swap)
			remembered = []
			if nconf and memory and not swap:	# copy-refresh swaps the sides: its conflicts are not the remembered ones
				project = (M.PROJECTS.owner(target) if getattr(M, "PROJECTS", None) else None) or "home"
				merged, details, remembered = merge_memory.solve(project, rel, merged, details, _eol_of(_lines(tdata)), record, M.STATE)
				nconf = len(details)
			if nconf:
				state = "conflict"
			actions.append({"path": rel, "op": "write", "data": b"".join(merged), "mode": mode, "conflicts": nconf, "kept": kept, "details": details,
			                "remembered": remembered, "merged": True})
		if not alias and len(actions) > planned:
			actions[-1]["orig"] = None if tdata is None else hashlib.sha256(tdata).hexdigest()
			if tdata is not None:
				actions[-1]["orig_mode"] = tmode
	if problems:
		raise MergeStop("%s: %s" % (job, "; ".join(problems)))
	return actions, state, {"files": len(changes), "plus": plus, "minus": minus}


def _case_actions(target, actions):
	"""Pair a write and deletion before either runs, regardless of lexical order."""
	deletes = {PC.spelling(a["path"]): a for a in actions if a["op"] == "delete"}
	paired = set()
	result = []
	for a in actions:
		rel = a["path"]
		old = deletes.get(PC.spelling(rel))
		if old and a["op"] in ("write", "skip") and old["path"] != rel:
			alias = _case_alias(target, rel)
			if alias == old["path"] or (not os.path.lexists(os.path.join(target, rel))
			                            and os.path.dirname(rel) == os.path.dirname(old["path"])):
				a = dict(a, rename=old["path"])
				for key in ("orig", "orig_mode"):
					if key in old:
						a["rename_" + key] = old[key]
				paired.add(old["path"])
		result.append(a)
	return [a for a in result if a["path"] not in paired]


def apply_actions(target, actions):
	"""Write the planned actions into TARGET (files written, deleted; emptied folders removed)."""
	note = side_files.note(target, {os.path.dirname(os.path.join(target, *a["path"].split("/"))) for a in actions if a["op"] == "write"}
	                       | {os.path.join(target, folders.TEMP, folders.TEMP_FILES)})
	try:
		_apply_actions(target, actions)
	finally:
		os.remove(note)


def _apply_actions(target, actions):
	"""The writes of apply_actions."""
	actions = _case_actions(target, actions)

	def check(a):
		"""Stop when the file no longer has the content the action was planned for."""
		key, rel = ("rename_orig", a.get("rename")) if "rename" in a else ("orig", a["path"])
		if key not in a or a["op"] == "skip" and "rename" not in a:
			return
		p = os.path.join(target, *rel.split("/"))
		data = _read(p)
		mkey = "rename_orig_mode" if "rename" in a else "orig_mode"
		if (None if data is None else hashlib.sha256(data).hexdigest()) != a[key] \
		        or data is not None and mkey in a and _mode(os.stat(p)) != a[mkey]:
			raise MergeStop("%s changed in %s after the plan was made; run the command again" % (rel, target))

	for a in actions:
		check(a)	# all of them before the first write
	for a in actions:
		check(a)
		p = os.path.join(target, *a["path"].split("/"))
		if "rename" in a:
			try:
				PC.rename_case(target, os.path.normpath(a["rename"]), os.path.normpath(a["path"]))
			except FileExistsError as ex:
				raise MergeStop(str(ex))
			if "rename_orig" in a:	# saved while the name changed: the file keeps that text
				data = _read(p)
				if data is None or hashlib.sha256(data).hexdigest() != a["rename_orig"]:
					raise MergeStop("%s changed in %s during the rename; run the command again" % (a["path"], target))
			if a["op"] == "write" and _read(p) == a["data"] and _mode(os.stat(p)) == a["mode"]:
				continue
		if a["op"] == "write":
			def replace(tmp, dst, mode=a["mode"], new="rename" not in a and a.get("orig", "") is None, rel=a["path"]):
				"""Give the new file its mode before it takes its place."""
				PC.apply_mode(tmp, mode)
				if not new:
					PC.replace_atomic(tmp, dst)
				elif not PC.place_new(tmp, dst):
					raise MergeStop("%s appeared in %s after the plan was made; run the command again" % (rel, target))
			PC.state_files().write_file(p, a["data"], fsync=False, replace=replace)	# a crash never leaves a truncated file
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
	projects = M.PROJECTS if M else None
	env = agent_env.clean(os.environ, agent_env.allowed(M.CONFIG if M else {}, projects, projects.of(target) if projects else None))[0]
	try:
		r = subprocess.run(argv, cwd=target, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TEST_TIMEOUT_S)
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


def _registry_task_id(value):
	"""Accept a task prefix in registry links while keeping ordinary numeric conversion."""
	if isinstance(value, str) and value.startswith(("T", "t")) and value[1:].isdecimal():
		return int(value[1:])
	return int(value)


def _record_check(attempt, ok, text):
	"""Add one "check" event per task of the batch for a test run: scope (default pack or targeted), outcome and batch id.

	The event names every job of the batch and never one culprit: a failing batch is a result of the whole batch."""
	try:
		led = access.current(M._submod)
		jobs = attempt["jobs"]
		tasks = {_registry_task_id(x) for e in M.read_procs() if e.get("kind") == "agent" and any(j in (e.get("agent"), e.get("agent_id")) for j in jobs)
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
		led = access.current(M._submod)
		tasks = [_registry_task_id(x) for e in M.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))
		         for x in e.get("tasks") or []]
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
	if not opts["force"]:
		why = job_patch.problem(job, job_patch.work_of(job))
		if why:
			raise MergeStop("%s: patch refused: %s. After your own check, --force merges the copy" % (job, why))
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
	with contextlib.nullcontext() if opts["dry"] else target_lock(target):
		if not opts["dry"]:
			left = _unresolved(job, target, [c["path"] for c in changes])
			if left:
				raise MergeStop("%s: the target %s has unresolved conflicts (%s); resolve them first" % (job, target, ", ".join(left)))
		actions, state, tot = plan_merge(job, info, changes, target, keep_both=opts.get("keep_both", False), record=not opts["dry"],
		                                   memory=opts.get("memory", True))
		actions = _case_actions(target, actions)
		det("%s: %d file(s) +%d -%d from %s (base %s)" % (job, tot["files"], tot["plus"], tot["minus"], info["path"], _short(info["base"])))
		for a in actions:
			if "rename" in a:
				out("  %scase-only rename: %s -> %s (record the rename in version control with git mv -f)" %
				    ("would apply " if opts["dry"] else "", a["rename"], a["path"]))
			for line in conflict_report(a["path"], a.get("details") or [], not opts["dry"]):
				out(line)
			for ident, line in a.get("remembered") or []:
				out("  remembered %s %s:%d" % (ident, a["path"], line))
		for line in joining.parse_problems({a["path"]: a["data"] for a in actions if a.get("merged") and not a.get("conflicts")}):
			out("  WARNING: " + line)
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
                 keep_both=False, memory=True):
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
			if not dry:
				from smk.session import work_zone
				work_zone.require(tgt, "merge-copies --target", inside_projects=True)
		else:
			tgt = copy_info(jobs[0], reg).get("source") or ""
			if not os.path.isdir(tgt):
				raise MergeStop("no target: the copy of %s has no local source; pass --target DIR" % jobs[0])
		if not dry:
			owner = M.master_blocks(M.session_pid())
			if owner:
				raise MergeStop("BLOCKED (master lock): merge-copies is master-only. Master is %s." % owner)
		argv = None if no_test else test_argv(test if test is not None else _cfg(tgt).get("test"))
		scope = "targeted"
		if not argv and not no_test and not dry and os.path.isfile(os.path.join(tgt, "tests", "test-kit.sh")):
			scope = "default"
			if shutil.which("bash"):
				argv, test_end = ["bash", os.path.join("tests", "test-kit.sh"), "--summary"], True	# summary-only run once after the last copy
			elif verbose:
				out("  tests: tests/test-kit.sh skipped (bash not found)")
		attempt = {"batch": time.strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex(), "scope": scope, "jobs": list(jobs)}
		opts = {"force": force, "dry": dry, "test_end": test_end, "verbose": verbose, "keep_both": keep_both, "memory": memory, "attempt": attempt}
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
					row = next((e for e in M.read_procs() if e.get("agent") == job and e.get("kind") == "agent"), {})
					source = current[job].get("source")
					key = M.entry_key(row) if row else (M.PROJECTS.of(source) if M.PROJECTS and source else None) or "home"
					reports = [os.path.join(current[job]["path"], M.default_status(job, k, copy=True)) for k in dict.fromkeys((key, "home"))]	# the home's folder: an earlier kit
					status = row.get("status") or next(filter(os.path.isfile, reports), reports[0])
					try:
						if M.collect_status(job, current[job]["path"], status, key=key, force=force, dry=dry):
							out("%s: %s status to project" % (job, "would copy" if dry else "copied"))
					except (OSError, KitError) as ex:
						raise MergeStop("%s: status left in the copy: %s" % (job, ex))
			except (MergeStop, KitError) as ex:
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
	except (MergeStop, KitError) as ex:
		out("STOPPED: %s" % ex)
		return 1


# ---- copy-refresh ----

def _sha_now(top, rel):
	"""Return the sha256 of REL, or None when that exact spelling does not exist."""
	try:
		return None if _case_alias(top, rel) else _sha_file(os.path.join(top, *rel.split("/")))
	except OSError:
		return None


def _state_now(top, rel):
	"""(sha256, permission bits) of REL; (None, None) when that exact spelling does not exist."""
	sha = _sha_now(top, rel)
	try:
		return sha, None if sha is None else _mode(os.stat(os.path.join(top, *rel.split("/"))))
	except OSError:
		return None, None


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
	actions = plan_merge(job, info, mine, target, keep_both, swap=True, count=False)[0]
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
			a.pop("orig_mode", None)
			a.pop("orig", None)	# the content of the target; this action writes the copy, checked against "old"
			todo.append(dict(a, old=(own["sha"], own["mode"] if own["sha"] else None)))
	for rel in sorted(set(new) - set(mine)):
		why = _target_problem(top, rel).replace("the target", "the copy")
		if why:
			problems.append("%s %s; nothing was written" % (rel, why))
		old = (base[rel][0], base[rel][3]) if base.get(rel) else (None, None)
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
			if os.path.basename(actual) != os.path.basename(old) or _state_now(top, actual) != before[old]:
				return True
			if alias or rel == actual:
				return (alias or rel) != actual
		return bool(alias) or _state_now(top, rel) != before[rel]

	changed = [a["path"] for a in todo if changed_now(a)]
	if changed:
		raise MergeStop("%s: changed in the copy during the refresh: %s; nothing was written, run the command again" % (job, ", ".join(changed)))
	os.makedirs(os.path.dirname(_next_base_path(job)), exist_ok=True)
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
		except (MergeStop, KitError) as ex:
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
			except KitError as ex:	# the project of this copy cannot be used: the others are listed
				changed = "status unknown"
				sys.stderr.write("WARNING: copy %s not checked: %s\n" % (job, ex))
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
		flags = {f: f in args for f in ("--no-test", "--test-end", "--dry-run", "--force", "--keep-both", "--verbose", "--no-memory")}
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
	                    keep_both=flags["--keep-both"], memory=not flags["--no-memory"])

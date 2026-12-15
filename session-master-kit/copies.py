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
     A rename counts as delete + add (no rename following).
  4. test: the configured test command runs after each copy.

Output is one line per copy (applied or skipped, files, test PASS/FAIL counts, keep-both hunks, conflicted files with their hunk
counts); `--verbose` adds the detail lines (header, test command and log). `--keep-both` resolves conflict hunks in which both sides
only ADD lines at the same place (command lists, usage lines, test registrations): ours first, then theirs, each resolved hunk is
reported; edit/edit conflicts still stop the merge. When no test command is given and the target holds tests/test-kit.sh and bash
exists, `tests/test-kit.sh --summary` runs once after the last copy.

The merge stops at the first conflict, refused copy or failed test run and prints what to do next. Running the same command
again after resolving the markers resumes: copies already applied with the same changes are skipped. Nothing is committed.

Usage:
  python3 -I session-master-kit/master.py copy JOB [--source DIR] [--dest DIR]
  python3 -I session-master-kit/master.py copies
  python3 -I session-master-kit/master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]

Config (session-master-config.json, all optional):
  "copies": {"source": "DIR", "dir": "DIR/{job}/repo", "test": "CMD" or ["argv", ...], "ignore": ["glob", ...]}
  ignore: names or relative paths (fnmatch) left out of copies and merges, on top of .git, __pycache__ and .DS_Store.
"""
import collections
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import zipfile


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()

M = globals().get("M")	# injected by master._submod()

JOB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
USAGE = {
	"copy": "usage: master.py copy JOB [--source DIR] [--dest DIR]",
	"copies": "usage: master.py copies",
	"merge-copies": "usage: master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]",
}

TEST_TIMEOUT_S = 3600	# a test command that runs longer is reported as FAIL
BASE_TEXT_MAX = 1 << 20	# text files up to this size keep their base content for 3-way merges
DIFF_COST_MAX = 5000000	# difflib work estimate (see _cost) above which a file is not merged line by line
DEFAULT_IGNORE = (".git", "__pycache__", ".DS_Store")
CHUNK = 1 << 20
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


def update_registry(job, fields=None, drop=()):
	"""Merge FIELDS into the registry entry of JOB and remove the keys in DROP, under the state lock; return the new entry."""
	os.makedirs(M.STATE, exist_ok=True)
	with open(M.GUARD, "a+") as g:
		M.lock_ex(g)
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
	return time.strftime("%Y-%m-%d %H:%M:%S")


def default_source():
	"""Return the folder copies are made from: config copies.source, else the project folder."""
	src = _cfg().get("source")
	return _abs(src) if src else M.PROJECT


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


# ---- tree walking, hashing, copying ----

def _ignored(rel, name):
	"""Return True when the file or folder REL (relative path with "/", last part NAME) matches the ignore list."""
	pats = list(DEFAULT_IGNORE) + [str(x) for x in (_cfg().get("ignore") or []) if x]
	return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in pats)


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


def _tree_size(top, exclude=()):
	"""Return the bytes of all files _walk yields for TOP."""
	return sum(os.path.getsize(p) for _rel, p in _walk(top, exclude))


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


def _copy_tree(src, dst, job):
	"""Copy SRC into DST (ignore list applied), write JOB's manifest and base text archive; return (manifest dict, file count)."""
	files = {}
	os.makedirs(os.path.join(copies_dir(), "base"), exist_ok=True)
	exclude = [M.STATE, copies_dir(), dst]
	with zipfile.ZipFile(_base_zip_path(job), "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
		for rel, p in _walk(src, exclude):
			st = os.stat(p)
			out = os.path.join(dst, *rel.split("/"))
			os.makedirs(os.path.dirname(out), exist_ok=True)
			h = hashlib.sha256()
			head = b""
			kept, size = [], 0	# the bytes hashed and copied are the bytes archived (one read)
			with open(p, "rb") as fi, open(out, "wb") as fo:
				for chunk in iter(lambda: fi.read(CHUNK), b""):
					if not head:
						head = chunk
					h.update(chunk)
					fo.write(chunk)
					size += len(chunk)
					if size <= BASE_TEXT_MAX:
						kept.append(chunk)
			shutil.copystat(p, out)
			files[rel] = [h.hexdigest(), st.st_size, st.st_mtime_ns, _mode(st)]
			if size <= BASE_TEXT_MAX and _is_text(head):
				zf.writestr(rel, b"".join(kept))
	manifest = {"created_ns": time.time_ns(), "id": _base_id(files), "files": files}
	with open(_manifest_path(job), "w", encoding="utf-8") as fh:
		json.dump(manifest, fh)
	return manifest, len(files)


# ---- copy ----

def make_copy(job, source=None, dest=None):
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
		if known and _same(known.get("path"), dst):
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
	os.makedirs(dst, exist_ok=True)
	try:
		need, free = _tree_size(src, [M.STATE, copies_dir(), dst]), shutil.disk_usage(dst).free
		if need > free // 2:
			shutil.rmtree(dst, ignore_errors=True)
			sys.stderr.write("copy: %s holds %d MB, more than half of the %d MB free at %s; choose a smaller --source or extend "
			                 "the config copies.ignore\n" % (src, need >> 20, free >> 20, dst))
			return 1
		manifest, n = _copy_tree(src, dst, job)
	except BaseException:	# disk full or interrupted: leave no partial copy behind
		shutil.rmtree(dst, ignore_errors=True)
		raise
	update_registry(job, {"path": dst, "source": src, "base": manifest["id"], "created": _now(), "files": n}, drop=("merge", "branch"))
	print("copy: %s (base %s of %s, %d file(s))" % (dst, _short(manifest["id"]), src, n))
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
	return {"path": e["path"], "base": e.get("base") or manifest.get("id"), "source": e.get("source"), "manifest": manifest}


# ---- scan the copy against its base ----

def _link_in_path(top, rel):
	"""Return True when a symlink (also a dangling one) is the file REL under TOP or one of its folders."""
	p = top
	for part in rel.split("/"):
		p = os.path.join(p, part)
		if os.path.islink(p):
			return True
	return False


def scan_changes(info):
	"""Return the changes of a copy against its manifest as [{"path", "kind" A/M/D, "sha", "mode"}] sorted by path."""
	man = info["manifest"]
	files = man["files"]
	racy_ns = int(man.get("created_ns", 0)) - 3 * 10 ** 9	# a file touched about when the copy was made is hashed even if size and time match
	out, seen = [], set()
	for rel, p in _walk(info["path"]):
		seen.add(rel)
		st = os.stat(p)
		e = files.get(rel)
		if e is None:
			out.append({"path": rel, "kind": "A", "sha": _sha_file(p), "mode": _mode(st)})
			continue
		if st.st_size == e[1] and st.st_mtime_ns == e[2] and e[2] < racy_ns and _mode(st) == e[3]:
			continue
		sha = _sha_file(p)
		if sha != e[0] or _mode(st) != e[3]:
			out.append({"path": rel, "kind": "M", "sha": sha, "mode": _mode(st)})
	for rel in files:
		if rel not in seen and not _ignored(rel, rel.rsplit("/", 1)[-1]):
			if _link_in_path(info["path"], rel):
				raise MergeStop("%s is a symlink in the copy (it was a file in the base); symlinks are not transferred: "
				                "replace it with a regular file or restore the file" % rel)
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


def keep_both_hunk(ours, base, theirs):
	"""Return the merged lines of one conflict hunk in which both sides only ADD lines, or None for a real edit/edit conflict.

	Every line of BASE stays; at each place the lines added by ours come first, then those added by theirs (so two entries added at
	the same place of a list end up in the order ours, theirs).
	"""
	a, b = _only_added(base, ours), _only_added(base, theirs)
	if a is None or b is None:
		return None
	out = []
	for i in range(len(base) + 1):
		out += a.get(i, []) + b.get(i, [])
		if i < len(base):
			out.append(base[i])
	return [l if l.endswith(b"\n") else l + b"\n" for l in out[:-1]] + out[-1:]	# a side without final newline must not join the next line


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


def merge3(base, ours, theirs, keep_both=False):
	"""3-way line merge of the line lists BASE, OURS and THEIRS; return (merged lines, remaining conflict count, kept-both hunks).

	Each kept-both entry is (hunk number, lines added by ours, lines added by theirs). Differences that touch or overlap form one
	hunk; a hunk changed by one side only, or identically by both, merges; otherwise it is a conflict (marker block, or both
	additions kept when KEEP_BOTH and both sides only add lines).
	"""
	allr = [(r, "o") for r in _regions(base, ours)] + [(r, "t") for r in _regions(base, theirs)]
	spans = {id(r): _span(base, r) for r, _ in allr}
	allr.sort(key=lambda x: (spans[id(x[0])][0], spans[id(x[0])][1]))
	eol = b"\r\n" if any(l.endswith(b"\r\n") for l in ours[:50]) else b"\n"	# conflict markers follow the file's line ending
	m_ours, m_sep, m_theirs = MARK_OURS[:-1] + eol, MARK_SEP[:-1] + eol, MARK_THEIRS[:-1] + eol
	out, pos, conflicts, kept, n = [], 0, 0, [], 0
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
			both = keep_both_hunk(ot, base[lo:hi], tt) if keep_both else None
			if both is not None:
				out += both
				kept.append((n, len(ot) - (hi - lo), len(tt) - (hi - lo)))
			else:
				conflicts += 1
				fix = lambda ls: ls if not ls or ls[-1].endswith(b"\n") else ls[:-1] + [ls[-1] + eol]
				out += [m_ours] + fix(ot) + [m_sep] + fix(tt) + [m_theirs]
	out += base[pos:]
	return out, conflicts, kept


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


def plan_merge(job, info, changes, target, keep_both=False):
	"""Decide for every change what the target gets; return (actions, state, totals). Writes nothing.

	An action is {"path", "op" write/delete/skip, "data", "mode", "conflicts", "kept"}. Raise MergeStop (all problems listed) when
	a file cannot be merged: changed in the copy but deleted in the target, new on both sides with different content, deleted in the
	copy but changed in the target, or changed on both sides and binary/oversized/without base text.
	"""
	base_files = info["manifest"]["files"]
	actions, problems, plus, minus, state = [], [], 0, 0, "applied"
	for c in changes:
		rel = c["path"]
		why = _target_problem(target, rel)
		if why:
			problems.append("%s %s; nothing was written" % (rel, why))
			continue
		tpath = os.path.join(target, *rel.split("/"))
		tdata = _read(tpath)
		bsha = (base_files.get(rel) or [None])[0]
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
			actions.append({"path": rel, "op": "write" if c["mode"] != _mode(os.stat(tpath)) else "skip", "data": cdata, "mode": c["mode"]})
		elif hashlib.sha256(tdata).hexdigest() == bsha:
			actions.append({"path": rel, "op": "write", "data": cdata, "mode": c["mode"]})
		elif bdata is None or not _is_text(tdata) or not _is_text(cdata) or len(tdata) > BASE_TEXT_MAX or len(cdata) > BASE_TEXT_MAX or _too_costly(bdata, tdata, cdata):
			problems.append("%s changed on both sides and cannot be merged line by line (binary, oversized, too repetitive or no base text)" % rel)
		else:
			merged, nconf, kept = merge3(_lines(bdata), _lines(tdata), _lines(cdata), keep_both)
			if nconf:
				state = "conflict"
			actions.append({"path": rel, "op": "write", "data": b"".join(merged), "mode": c["mode"], "conflicts": nconf, "kept": kept})
	if problems:
		raise MergeStop("%s: %s" % (job, "; ".join(problems)))
	return actions, state, {"files": len(changes), "plus": plus, "minus": minus}


def apply_actions(target, actions):
	"""Write the planned actions into TARGET (files written, deleted; emptied folders removed)."""
	for a in actions:
		p = os.path.join(target, *a["path"].split("/"))
		if a["op"] == "write":
			os.makedirs(os.path.dirname(p), exist_ok=True)
			tmp = p + ".smk-tmp"	# written beside the target file, then renamed over it: a crash never leaves a truncated file
			with open(tmp, "wb") as fh:
				fh.write(a["data"])
			PC.apply_mode(tmp, a["mode"])
			PC.replace_atomic(tmp, p)
		elif a["op"] == "delete":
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
		rc, text = 124, ((ex.stdout or b"").decode("utf-8", "replace") if isinstance(ex.stdout, bytes) else "") + "\ntest command timed out after %d s\n" % TEST_TIMEOUT_S
	except OSError as ex:
		rc, text = 127, "cannot run %s: %s\n" % (argv[0], ex)
	with open(log, "w", encoding="utf-8") as fh:
		fh.write(text)
	return rc == 0, log, [l for l in text.splitlines() if l.strip()][-12:]


# ---- merge-copies ----

def _test_counts(log):
	"""Return "N PASS, M FAIL" from the last line of the test log that has both counts, else ""."""
	try:
		with open(log, encoding="utf-8", errors="replace") as fh:
			found = re.findall(r"(\d+)\s+PASS\D{0,12}?(\d+)\s+FAIL", fh.read())
	except OSError:
		return ""
	return "%s PASS, %s FAIL" % found[-1] if found else ""


def _report_tests(job, target, argv, out, det=None):
	"""Run the tests for JOB; return (passed, "PASS (counts)" / "FAIL (counts)" text, or "" when no tests are configured).

	A failure always prints the log tail through OUT; the passing line goes through DET (verbose output only, default OUT).
	"""
	if not argv:
		return True, ""
	det = det or out
	ok, log, last = run_tests(target, argv, job)
	counts = _test_counts(log)
	text = ("PASS" if ok else "FAIL") + (" (%s)" % counts if counts else "")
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
		t = _read(os.path.join(target, *c["path"].split("/")))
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
			if last.get("state") in ("conflict", "tests-failed"):
				left = [p for p in last.get("conflicts") or [] if _has_markers(target, p)]
				if left:
					raise MergeStop("%s: conflicts still unresolved in %s: %s. Fix the markers, then run the same "
					                "merge-copies command again" % (job, target, _described(left, target)))
				det("%s: %s earlier, now resolved" % (job, "had conflicts" if last["state"] == "conflict" else "tests failed"))
				tested = ""
				if not opts["test_end"]:
					ok, tested = _report_tests(job, target, argv, out, det)
					if not ok:
						update_registry(job, {"merge": dict(last, state="tests-failed", conflicts=[], ts=_now())})
						raise MergeStop("%s: tests fail after the resolution; fix them, then run the same command again" % job)
				update_registry(job, {"merge": dict(last, state="applied", conflicts=[], ts=_now())})
				summary("%s earlier, now resolved%s" % ("had conflicts" if last["state"] == "conflict" else "tests failed",
				                                        ", tests " + tested if tested else ""))
				return {"files": 0, "plus": 0, "minus": 0}
		elif last.get("state") in ("applied", "conflict", "tests-failed"):
			raise MergeStop("%s: the copy changed since it was merged into %s (%s, %s); applying it again would repeat those changes. "
			                "Use --force to apply the current changes anyway" % (job, target, last.get("state"), last.get("ts")))
	if not opts["dry"]:
		left = [c["path"] for c in changes if _has_markers(target, c["path"])
		        and conflict_hunks(target, c["path"]) > _marker_count(_base_text(job, c["path"]))]	# markers quoted in the base are not conflicts
		if left:
			raise MergeStop("%s: the target %s has unresolved conflicts (%s); resolve them first" % (job, target, ", ".join(left)))
	actions, state, tot = plan_merge(job, info, changes, target, keep_both=opts.get("keep_both", False))
	det("%s: %d file(s) +%d -%d from %s (base %s)" % (job, tot["files"], tot["plus"], tot["minus"], info["path"], _short(info["base"])))
	if opts["dry"]:
		verdict = {"applied": "applies cleanly", "conflict": "applies WITH CONFLICTS"}[state]
		det("  dry run: %s" % verdict)
		summary("%d file(s) +%d -%d, dry run: %s" % (tot["files"], tot["plus"], tot["minus"], verdict))
		return dict(tot, dry_state=state)
	rec = {"target": target, "sha": sha, "files": tot["files"], "plus": tot["plus"], "minus": tot["minus"], "ts": _now()}
	apply_actions(target, actions)
	kept = 0
	for a in actions:
		for n, ao, at in a.get("kept") or []:
			kept += 1
			out("  keep-both: %s hunk %d: kept ours (+%d line(s)) then theirs (+%d line(s))" % (a["path"], n, ao, at))
	if state == "conflict":
		bad = [a["path"] for a in actions if a.get("conflicts")]
		update_registry(job, {"merge": dict(rec, state="conflict", conflicts=bad)})
		raise MergeStop("%s: applied WITH CONFLICTS in %s%s. Resolve the markers, then run the same merge-copies "
		                "command again (applied copies are skipped)" % (job, _described(bad, target),
		                                                                "; %d add/add hunk(s) kept both" % kept if kept else ""))
	det("  applied to %s" % target)
	tested = ""
	if not opts["test_end"]:
		ok, tested = _report_tests(job, target, argv, out, det)
		if not ok:
			update_registry(job, {"merge": dict(rec, state="tests-failed")})
			raise MergeStop("%s: tests fail after applying it; fix them in the target, then run the same command again" % job)
	update_registry(job, {"merge": dict(rec, state="applied")})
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
		if not argv and not no_test and not dry and os.path.isfile(os.path.join(tgt, "tests", "test-kit.sh")):
			if shutil.which("bash"):
				argv, test_end = ["bash", os.path.join("tests", "test-kit.sh"), "--summary"], True	# summary-only run once after the last copy
			elif verbose:
				out("  tests: tests/test-kit.sh skipped (bash not found)")
		opts = {"force": force, "dry": dry, "test_end": test_end, "verbose": verbose, "keep_both": keep_both}
		out("merge-copies into %s%s: %s" % (tgt, " (dry run)" if dry else "", ", ".join(jobs)))
		if not argv and not dry and verbose:
			out("  tests: none (pass --test CMD or set copies.test in the config)")
		tot = {"files": 0, "plus": 0, "minus": 0}
		bad = 0
		for job in jobs:
			try:
				r = merge_one(job, tgt, argv, opts, read_registry(), out)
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
			ok, tested = _report_tests("merge-copies", tgt, argv, out, out if verbose else (lambda line: None))
			if not ok:
				raise MergeStop("tests fail after the last copy; fix them in the target")
			if not verbose:
				out("tests after the last copy: %s" % tested)
		out("done: %d file change(s) +%d -%d in %s; nothing committed. Review the changes in the target, then commit."
		    % (tot["files"], tot["plus"], tot["minus"], tgt))
		return 0
	except MergeStop as ex:
		out("STOPPED: %s" % ex)
		return 1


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
	"""Entry point of the `copy`, `copies` and `merge-copies` commands; return the exit code."""
	args = list(raw_args)
	try:
		if cmd == "copy":
			source, dest = M._opt(args, "--source"), M._opt(args, "--dest")
			if len(args) != 1 or args[0].startswith("-"):
				sys.stderr.write(USAGE[cmd] + "\n")
				return 2
			return make_copy(args[0], source, dest)
		if cmd == "copies":
			if args:
				sys.stderr.write(USAGE[cmd] + "\n")
				return 2
			return list_copies()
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

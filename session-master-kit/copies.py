"""Parallel working copies for projects without branches (session-master kit submodule, lazy-loaded by master.py).

Several agents can change the same repository at the same time when each one works in its own local clone. `copy JOB` makes
that clone from the committed HEAD of the source repository and records it in the copies registry (<state dir>/copies.json).
`merge-copies JOB...` brings the results back, one copy after the other:

  1. export: every change of the copy (new files included, ignored files excluded) against the commit it was cloned from, as
     one binary patch. A temporary index is used, so the copy's own index and history stay untouched.
  2. follow renames: files the target renamed or moved since that commit (committed, staged or unstaged) are looked up with
     `git diff -M`, and the patch headers are rewritten to the new paths; new files go into a moved folder as well.
  3. apply: `git apply --3way` into the target's working tree and index. Nothing is committed.
  4. test: the configured test command runs after each copy.

Output is one line per copy (applied or skipped, files, test PASS/FAIL counts, keep-both hunks, conflicted files with their hunk
counts); `--verbose` adds the detail lines (header, rename notes, test command and log). `--keep-both` resolves conflict hunks in
which both sides only ADD lines at the same place (command lists, usage lines, test registrations): ours first, then theirs, the
file is staged again and each resolved hunk is reported; edit/edit conflicts still stop the merge. When no test command is given
and the target holds tests/test-kit.sh, `tests/test-kit.sh --summary` runs once after the last copy.

The merge stops at the first conflict, refused patch or failed test run and prints what to do next. Running the same command
again after resolving (and staging) the conflict resumes: copies already applied with the same changes are skipped.

Usage:
  python3 -I session-master-kit/master.py copy JOB [--source DIR] [--dest DIR]
  python3 -I session-master-kit/master.py copies
  python3 -I session-master-kit/master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]

Config (session-master-config.json, all optional):
  "copies": {"source": "DIR", "dir": "DIR/{job}/repo", "test": "CMD" or ["argv", ...]}
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

M = globals().get("M")	# injected by master._submod()

JOB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
USAGE = {
	"copy": "usage: master.py copy JOB [--source DIR] [--dest DIR]",
	"copies": "usage: master.py copies",
	"merge-copies": "usage: master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]",
}


GIT_TIMEOUT_S = 900	# a git call that runs longer is reported as failed
TEST_TIMEOUT_S = 3600	# a test command that runs longer is reported as FAIL


class MergeStop(Exception):
	"""A merge step that cannot continue; the message says why and what to do next."""


# ---- git and registry helpers ----

def _git(repo, args, env=None, binary=False, input_bytes=None):
	"""Run `git -C REPO ARGS` (paths unquoted in the output); return (exit code, stdout, stderr), stdout as bytes when `binary`."""
	full_env = dict(os.environ, **(env or {}))
	full_env.setdefault("GIT_TERMINAL_PROMPT", "0")
	try:
		r = subprocess.run(["git", "-C", repo, "-c", "core.quotepath=false"] + list(args), input=input_bytes,
		                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=full_env, timeout=GIT_TIMEOUT_S)
	except OSError as ex:
		return 127, (b"" if binary else ""), "git not available: %s" % ex
	except subprocess.TimeoutExpired:
		return 124, (b"" if binary else ""), "git timed out after %d s" % GIT_TIMEOUT_S
	out = r.stdout if binary else r.stdout.decode("utf-8", "replace")
	return r.returncode, out, r.stderr.decode("utf-8", "replace").strip()


def _git_ok(repo, args, what, env=None, binary=False):
	"""Run git like `_git` and return stdout; raise MergeStop naming WHAT when git fails."""
	rc, out, err = _git(repo, args, env=env, binary=binary)
	if rc != 0:
		raise MergeStop("%s failed in %s: %s" % (what, repo, err or "exit %d" % rc))
	return out


def _toplevel(path):
	"""Return the top folder of the git work tree containing PATH, or None when PATH is not inside one."""
	if not path or not os.path.isdir(path):
		return None
	rc, out, _ = _git(path, ["rev-parse", "--show-toplevel"])
	return os.path.normpath(out.strip()) if rc == 0 and out.strip() else None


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
	"""Return the folder that holds the registry's patches and test logs (<state dir>/copies)."""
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
	"""Return the repository copies are made from: config copies.source, else the project's git work tree."""
	src = _cfg().get("source")
	return _abs(src) if src else (_toplevel(M.PROJECT) or M.PROJECT)


def default_dest(job):
	"""Return where `copy JOB` puts the clone: config copies.dir ("{job}" is replaced, else JOB is appended), else <state>/copies/JOB/repo."""
	d = _cfg().get("dir")
	if d:
		d = str(d)
		return _abs(d.replace("{job}", job) if "{job}" in d else os.path.join(d, job))
	return os.path.join(copies_dir(), job, "repo")


def _short(sha):
	"""Return the 7-character form of a commit id ("?" when unknown)."""
	return (sha or "?")[:7]


# ---- copy ----

def make_copy(job, source=None, dest=None):
	"""Clone the committed HEAD of SOURCE into DEST for agent JOB and register it; return the exit code.

	An existing registered copy is reported and kept (the command is idempotent). An existing unregistered clone at DEST is
	registered with its HEAD as the base. Uncommitted changes of the source are not part of a copy; a note says so.
	"""
	if not JOB_NAME.match(job):
		sys.stderr.write("copy: JOB must be letters, digits, '.', '_' or '-' (got %r)\n" % job)
		return 2
	src_dir = _abs(source) if source else default_source()
	src = _toplevel(src_dir)
	if not src:
		sys.stderr.write("copy: source %s is not a git work tree\n" % src_dir)
		return 1
	dst = _abs(dest) if dest else default_dest(job)
	known = read_registry().get(job)
	if os.path.exists(dst):
		if not _same(_toplevel(dst), dst):
			sys.stderr.write("copy: %s exists and is not a git clone; choose another --dest\n" % dst)
			return 1
		if known and _same(known.get("path"), dst):
			print("exists: %s (base %s of %s)" % (dst, _short(known.get("base")), known.get("source")))
			return 0
		rc, out, _ = _git(dst, ["rev-parse", "HEAD"])
		base = out.strip() if rc == 0 else None
		update_registry(job, {"path": dst, "source": src, "base": base, "created": _now()}, drop=("merge",))
		print("registered existing clone: %s (base %s)" % (dst, _short(base)))
		return 0
	rc, out, _ = _git(src, ["rev-parse", "HEAD"])
	if rc != 0:
		sys.stderr.write("copy: %s has no commit yet; commit first\n" % src)
		return 1
	parent = os.path.dirname(dst)
	os.makedirs(parent, exist_ok=True)
	r = subprocess.run(["git", "clone", "-q", "--no-hardlinks", src, dst], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
	if r.returncode != 0:
		sys.stderr.write("copy: git clone failed: %s\n" % r.stderr.decode("utf-8", "replace").strip())
		return 1
	base = _git_ok(dst, ["rev-parse", "HEAD"], "rev-parse").strip()
	rc, branch, _ = _git(src, ["rev-parse", "--abbrev-ref", "HEAD"])
	update_registry(job, {"path": dst, "source": src, "base": base, "branch": branch.strip() if rc == 0 else None,
	                      "created": _now()}, drop=("merge",))
	print("copy: %s (base %s of %s)" % (dst, _short(base), src))
	rc, dirty, _ = _git(src, ["status", "--porcelain", "--untracked-files=no"])
	n = len([l for l in dirty.splitlines() if l.strip()]) if rc == 0 else 0
	if n:
		print("note: %d uncommitted change(s) in %s are not in the copy (a copy holds the committed HEAD only)" % (n, src))
	print("work only in the copy, no git writes there; merge with: master.py merge-copies %s" % job)
	return 0


def copy_info(job, reg=None):
	"""Return {"path", "base", "source", "registered"} for JOB: the registry entry, else a clone found at the default folder.

	For an unregistered clone the base is the source HEAD it was cloned from (refs/remotes/origin/HEAD, else HEAD) and the
	source is its origin when that is a local folder. Raise MergeStop when no copy is found.
	"""
	e = (reg if reg is not None else read_registry()).get(job)
	if e and e.get("path"):
		if not os.path.isdir(e["path"]):
			raise MergeStop("copy of %s is registered at %s, but that folder is gone" % (job, e["path"]))
		return {"path": e["path"], "base": e.get("base"), "source": e.get("source"), "registered": True}
	path = default_dest(job)
	if not _same(_toplevel(path), path):
		raise MergeStop("no copy for %s: not in the registry (%s) and no clone at %s" % (job, registry_path(), path))
	base = None
	for ref in ("refs/remotes/origin/HEAD", "HEAD"):
		rc, out, _ = _git(path, ["rev-parse", "--verify", "-q", ref + "^{commit}"])
		if rc == 0 and out.strip():
			base = out.strip()
			break
	rc, url, _ = _git(path, ["config", "--get", "remote.origin.url"])
	src = os.path.normpath(url.strip()) if rc == 0 and url.strip() and os.path.isdir(url.strip()) else None
	return {"path": path, "base": base, "source": src, "registered": False}


# ---- export ----

def _parse_name_status(raw):
	"""Parse `git diff --name-status -z -M` output into [(status letter, old path, new path)] in diff order."""
	parts = raw.split("\0")
	out = []
	i = 0
	while i < len(parts):
		st = parts[i]
		if not st:
			i += 1
			continue
		code = st[0]
		if code in "RC":
			if i + 2 >= len(parts):
				break
			out.append((code, parts[i + 1], parts[i + 2]))
			i += 3
		else:
			if i + 1 >= len(parts):
				break
			out.append((code, parts[i + 1], parts[i + 1]))
			i += 2
	return out


def export_changes(job, info):
	"""Export the changes of JOB's copy against its base as a binary patch file; return a dict describing it.

	The copy's work tree is staged into a temporary index file (GIT_INDEX_FILE), so new files are included and ignored files
	are not, while the copy's own index stays as it is. Keys: patch (path), sha (sha256 of the patch), entries (name-status
	rows), files, plus, minus, empty.
	"""
	path, base = info["path"], info.get("base")
	if not base:
		raise MergeStop("copy of %s has no recorded base commit" % job)
	os.makedirs(copies_dir(), exist_ok=True)
	fd, idx = tempfile.mkstemp(prefix="index-%s-" % job, dir=copies_dir())
	os.close(fd)
	os.unlink(idx)	# git refuses an empty index file
	env = {"GIT_INDEX_FILE": idx}
	try:
		# Start from the copy's own index when it has one (its cached file stats spare rehashing every file), else from the
		# base tree; `add -A` then makes the temporary index match the work tree exactly either way. copy2 keeps the index
		# file's mtime: git rechecks the content of entries not older than it ("racily clean"), so a same-size edit made in
		# the same second as the clone is still seen. A plain copy would get a new mtime and hide such an edit.
		rc, own, _ = _git(path, ["rev-parse", "--git-path", "index"])
		own = os.path.join(path, own.strip()) if rc == 0 and own.strip() else ""
		staged = False
		if own and os.path.isfile(own):
			shutil.copy2(own, idx)
			staged = _git(path, ["add", "-A", "."], env=env)[0] == 0
			if not staged:
				os.unlink(idx)	# e.g. a split index that only works at its own place: start from the base tree instead
		if not staged:
			_git_ok(path, ["read-tree", base], "read-tree of the base", env=env)
			_git_ok(path, ["add", "-A", "."], "staging the copy into a temporary index", env=env)
		common = ["diff", "--cached", "-M", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
		patch = _git_ok(path, common + ["--binary", "--full-index", base], "diff", env=env, binary=True)
		names = _git_ok(path, common + ["--name-status", "-z", base], "diff --name-status", env=env)
		nums = _git_ok(path, common + ["--numstat", base], "diff --numstat", env=env)
	finally:
		for p in (idx, idx + ".lock"):
			try:
				os.unlink(p)
			except OSError:
				pass
	plus = minus = 0
	for line in nums.splitlines():
		f = line.split("\t")
		if len(f) >= 3 and f[0].isdigit() and f[1].isdigit():
			plus += int(f[0])
			minus += int(f[1])
	entries = _parse_name_status(names)
	out = os.path.join(copies_dir(), "patches", job + ".patch")
	os.makedirs(os.path.dirname(out), exist_ok=True)
	with open(out, "wb") as fh:
		fh.write(patch)
	return {"patch": out, "data": patch, "sha": hashlib.sha256(patch).hexdigest(), "entries": entries, "files": len(entries),
	        "plus": plus, "minus": minus, "empty": not patch.strip()}


# ---- follow renames in the target ----

def target_moves(target, base):
	"""Return (file renames {old: new}, folder moves {old dir: new dir}, deleted paths) of TARGET since commit BASE.

	Renames come from `git diff -M` of the work tree against BASE, so committed, staged and unstaged renames of tracked files
	count. A folder counts as moved when every file renamed out of it went to the same new folder and it no longer exists.
	"""
	rc, _, err = _git(target, ["cat-file", "-e", base + "^{commit}"])
	if rc != 0:
		raise MergeStop("base commit %s is not in the target %s (was the copy made from another repository?)" % (_short(base), target))
	raw = _git_ok(target, ["diff", "-M", "--no-ext-diff", "--name-status", "-z", base], "diff against the base")
	renames, deleted, dir_votes = {}, set(), {}
	for code, old, new in _parse_name_status(raw):
		if code == "R":
			renames[old] = new
			do, dn = os.path.dirname(old), os.path.dirname(new)
			if do != dn:
				dir_votes.setdefault(do, set()).add(dn)
		elif code == "D":
			deleted.add(old)
	dirs = {}
	for do, dns in dir_votes.items():
		if len(dns) == 1 and do and not os.path.isdir(os.path.join(target, do)):
			dirs[do] = next(iter(dns))
	return renames, dirs, deleted


def _map_dir(path, dirs):
	"""Return PATH moved into its folder's new place (longest matching moved folder), or PATH unchanged."""
	best = None
	for do in dirs:
		if (path.startswith(do + "/")) and (best is None or len(do) > len(best)):
			best = do
	return dirs[best] + path[len(best):] if best else path


def _split_sections(data):
	"""Split a git patch into (preamble bytes, [section line lists]) at each `diff --git ` line."""
	parts = data.split(b"\n")	# only LF ends a patch line; a CR inside changed content must stay part of its line
	lines = [p + b"\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
	pre, sections = [], []
	for ln in lines:
		if ln.startswith(b"diff --git "):
			sections.append([ln])
		elif sections:
			sections[-1].append(ln)
		else:
			pre.append(ln)
	return b"".join(pre), sections


def _eol(line):
	"""Return the line ending of LINE (b"\\r\\n", b"\\n" or b"")."""
	return b"\r\n" if line.endswith(b"\r\n") else (b"\n" if line.endswith(b"\n") else b"")


def _rewrite_header(sec, old, new, nold, nnew, keep_rename=True):
	"""Return the section SEC with its header paths OLD/NEW replaced by NOLD/NNEW; only header lines are touched.

	With keep_rename False the rename lines are dropped, turning a rename into a change of NNEW (both sides renamed the file
	to the same name). Raise MergeStop when the header does not have the expected unquoted form.
	"""
	e = lambda s: s.encode("utf-8")
	want = b"diff --git a/" + e(old) + b" b/" + e(new)
	if sec[0].rstrip(b"\r\n") != want:
		raise MergeStop("cannot follow the rename of %s: unexpected patch header %r (quoted path?)" % (old, sec[0][:200]))
	out = [b"diff --git a/" + e(nold) + b" b/" + e(nnew) + _eol(sec[0])]
	in_header = True
	for ln in sec[1:]:
		if in_header and (ln.startswith(b"@@") or ln.startswith(b"GIT binary patch") or ln.startswith(b"Binary files")):
			in_header = False
		if not in_header:
			out.append(ln)
			continue
		body, end = ln.rstrip(b"\r\n"), _eol(ln)
		tab = b""
		if b"\t" in body and (body.startswith(b"--- ") or body.startswith(b"+++ ")):
			body, tab = body.split(b"\t", 1)
			tab = b"\t" + tab
		if body == b"--- a/" + e(old):
			out.append(b"--- a/" + e(nold) + tab + end)
		elif body == b"+++ b/" + e(new):
			out.append(b"+++ b/" + e(nnew) + tab + end)
		elif body == b"rename from " + e(old):
			if keep_rename:
				out.append(b"rename from " + e(nold) + end)
		elif body == b"rename to " + e(new):
			if keep_rename:
				out.append(b"rename to " + e(nnew) + end)
		elif body.startswith(b"similarity index ") and not keep_rename:
			continue
		else:
			out.append(ln)
	return out


def follow_moves(exp, target, base):
	"""Rewrite the exported patch EXP so it applies to TARGET's current paths; return (patch bytes, notes, touched paths).

	Changes and deletions of a file the target renamed go to its new name; a new file inside a folder the target moved goes
	to the new folder. Raise MergeStop when the copy changed a file the target deleted, when both sides renamed a file to
	different names, or when a new file already exists in the target.
	"""
	renames, dirs, deleted = target_moves(target, base)
	pre, sections = _split_sections(exp["data"])
	entries = exp["entries"]
	notes, touched = [], []
	if len(sections) != len(entries):
		if renames or dirs:
			raise MergeStop("patch has %d file sections but the copy lists %d changed files; cannot follow renames" % (len(sections), len(entries)))
		return exp["data"], notes, [n for _, _, n in entries]
	out = [pre]
	for sec, (code, old, new) in zip(sections, entries):
		if code == "A":
			nn = _map_dir(new, dirs)
			if nn != new:
				sec = _rewrite_header(sec, old, new, nn, nn)
				notes.append("%s: new file placed in moved folder -> %s" % (new, nn))
			if os.path.lexists(os.path.join(target, nn)):
				raise MergeStop("%s is new in the copy but already exists in the target; merge it by hand or remove one" % nn)
			touched.append(nn)
		elif old in renames:
			moved = renames[old]
			if code == "R":
				nn = _map_dir(new, dirs)
				if moved == nn:
					sec = _rewrite_header(sec, old, new, moved, moved, keep_rename=False)
					notes.append("%s: renamed to %s on both sides" % (old, moved))
					touched.append(moved)
				else:
					raise MergeStop("%s was renamed differently: target -> %s, copy -> %s; rename one side, then merge again" % (old, moved, new))
			else:
				sec = _rewrite_header(sec, old, new, moved, moved)
				notes.append("%s: followed the target's rename -> %s" % (old, moved))
				touched.append(moved)
		elif old in deleted:
			raise MergeStop("%s was %s in the copy but deleted in the target since the copy's base" % (old, "changed" if code != "D" else "deleted"))
		else:
			if code == "R":
				nn = _map_dir(new, dirs)
				if nn != new:
					sec = _rewrite_header(sec, old, new, old, nn)
					notes.append("%s: rename target placed in moved folder -> %s" % (new, nn))
				touched.extend([old, nn])
			else:
				touched.append(old)
		if len(sec) > 1 or code != "R":
			out.append(b"".join(sec))
	return b"".join(out), notes, touched


# ---- target checks, apply, tests ----

def unmerged_paths(target):
	"""Return the paths with unresolved merge conflicts in TARGET's index."""
	rc, out, _ = _git(target, ["diff", "--name-only", "--diff-filter=U", "-z"])
	return sorted(set(p for p in out.split("\0") if p)) if rc == 0 else []


def unstaged_paths(target):
	"""Return the tracked paths whose work-tree content differs from TARGET's index."""
	rc, out, _ = _git(target, ["diff", "--name-only", "-z"])
	return set(p for p in out.split("\0") if p) if rc == 0 else set()


def apply_patch(target, patch_file, check=False):
	"""Run `git apply --3way` (with --check: nothing written) in TARGET; return (state, git output).

	state: "applied", "conflict" (some files hold conflict markers) or "failed" (nothing applied).
	"""
	args = ["apply", "--3way", "--whitespace=nowarn"] + (["--check"] if check else []) + [patch_file]
	rc, out, err = _git(target, args)
	text = "\n".join(x for x in (out.strip(), err) if x)
	if "with conflicts" in text:
		return "conflict", text
	return ("applied" if rc == 0 else "failed"), text


def test_argv(spec):
	"""Return the argv of a test command given as a list or a shell-like string (None for an empty spec)."""
	if not spec:
		return None
	if isinstance(spec, (list, tuple)):
		return [str(x) for x in spec]
	return shlex.split(str(spec), posix=os.name != "nt")


def run_tests(target, argv, job):
	"""Run the test command ARGV in TARGET, log its output to <copies dir>/logs/JOB-test.log; return (passed, log path, tail lines)."""
	log = os.path.join(copies_dir(), "logs", job + "-test.log")
	os.makedirs(os.path.dirname(log), exist_ok=True)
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


# ---- keep-both conflict resolution ----

def _split_diff3(data):
	"""Split the output of `git merge-file --diff3` (bytes) into ("text", lines) and ("conflict", ours, base, theirs) parts."""
	parts, cur, mode, blocks = [], [], "text", None
	for line in data.splitlines(True):
		s = line.rstrip(b"\r\n")
		if mode == "text" and s.startswith(b"<<<<<<< "):
			if cur:
				parts.append(("text", cur))
			cur, mode, blocks = [], "ours", ([], [], [])
		elif mode == "ours" and s.startswith(b"||||||| "):
			mode = "base"
		elif mode in ("ours", "base") and s == b"=======":
			mode = "theirs"
		elif mode == "theirs" and s.startswith(b">>>>>>> "):
			parts.append(("conflict",) + blocks)
			cur, mode, blocks = [], "text", None
		elif mode == "text":
			cur.append(line)
		else:
			blocks[("ours", "base", "theirs").index(mode)].append(line)
	if cur:
		parts.append(("text", cur))
	return parts


def _only_added(base, side):
	"""Return {base index: lines inserted before it} when SIDE equals BASE plus pure insertions (no deletion or change), else None."""
	import difflib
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
	return out


def resolve_keep_both(target, paths, out):
	"""Resolve the add/add hunks of the conflicted PATHS in TARGET by keeping ours, then theirs; return (still conflicted, resolved count).

	The three index stages (base, ours, theirs) of each file are merged again with `git merge-file --diff3`; a hunk where both sides
	only add lines is replaced by both additions (ours first). Every resolved hunk is reported through OUT. A file with no hunk left
	is written and staged again; a file with real conflicts is rewritten with the remaining hunks as plain markers and stays unmerged.
	"""
	left, resolved = [], 0
	for path in paths:
		blobs = []
		for stage in (1, 2, 3):
			rc, data, _ = _git(target, ["show", ":%d:%s" % (stage, path)], binary=True)
			blobs.append(data if rc == 0 else None)
		if any(b is None for b in blobs) or any(b"\0" in b for b in blobs):
			left.append(path)	# new on both sides, deleted on one side or binary: nothing to merge line by line
			continue
		tmp = tempfile.mkdtemp(prefix="smk-keepboth-")
		try:
			files = []
			for name, data in zip(("base", "ours", "theirs"), (blobs[0], blobs[1], blobs[2])):
				fp = os.path.join(tmp, name)
				with open(fp, "wb") as fh:
					fh.write(data)
				files.append(fp)
			rc, merged, _ = _git(target, ["merge-file", "-p", "--diff3", files[1], files[0], files[2]], binary=True)
		finally:
			shutil.rmtree(tmp, ignore_errors=True)
		if rc < 0 or rc > 127:
			left.append(path)
			continue
		new, n, remaining = [], 0, 0
		for part in _split_diff3(merged):
			if part[0] == "text":
				new += part[1]
				continue
			n += 1
			both = keep_both_hunk(part[1], part[2], part[3])
			if both is None:
				remaining += 1
				new += [b"<<<<<<< ours\n"] + part[1] + [b"=======\n"] + part[3] + [b">>>>>>> theirs\n"]
			else:
				resolved += 1
				new += both
				out("  keep-both: %s hunk %d: kept ours (+%d line(s)) then theirs (+%d line(s))" % (
					path, n, len(part[1]) - len(part[2]), len(part[3]) - len(part[2])))
		with open(os.path.join(target, path), "wb") as fh:
			fh.write(b"".join(new))
		if remaining:
			left.append(path)
		else:
			_git_ok(target, ["add", "--", path], "git add " + path)
	return left, resolved


def conflict_hunks(target, path):
	"""Return the number of conflict markers (`<<<<<<<` lines) in the work-tree file PATH of TARGET."""
	try:
		with open(os.path.join(target, path), "rb") as fh:
			return sum(1 for l in fh.read().splitlines() if l.startswith(b"<<<<<<< "))
	except OSError:
		return 0


def _described(paths, target):
	"""Return "a.py (2 hunks), b.py (1 hunk)" for the conflicted PATHS."""
	out = []
	for p in paths:
		n = conflict_hunks(target, p)
		out.append("%s (%d hunk%s)" % (p, n, "" if n == 1 else "s") if n else p)
	return ", ".join(out)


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


def merge_one(job, target, argv, opts, reg, out):
	"""Merge the copy of JOB into TARGET (export, follow renames, apply, test); return the totals dict. Raise MergeStop to stop.

	Output is one summary line per copy (applied / skipped / dry-run result with test counts and keep-both hunks); the detail lines
	(rename notes, header, test command and log) only with opts["verbose"]. Conflicts, refusals and failing tests are always
	printed in full (through MergeStop or OUT). opts["keep_both"] resolves hunks where both sides only add lines.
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
	exp = export_changes(job, info)
	last = (reg.get(job) or {}).get("merge") or {}
	same_target = _same(last.get("target"), target)
	if exp["empty"]:
		det("%s: no changes in %s" % (job, info["path"]))
		summary("no changes")
		return {"files": 0, "plus": 0, "minus": 0}
	if same_target and not opts["force"] and not opts["dry"]:
		if last.get("sha") == exp["sha"]:
			if last.get("state") == "applied":
				det("%s: already applied (same changes), skipped" % job)
				summary("already applied, skipped")
				return {"files": 0, "plus": 0, "minus": 0}
			if last.get("state") in ("conflict", "tests-failed"):
				left = unmerged_paths(target)
				if left:
					raise MergeStop("%s: conflicts still unresolved in %s: %s. Fix the markers, `git add` the files, then run the same "
					                "merge-copies command again" % (job, target, _described(left, target)))
				det("%s: %s earlier, now resolved" % (job, "had conflicts" if last["state"] == "conflict" else "tests failed"))
				tested = ""
				if not opts["test_end"]:
					ok, tested = _report_tests(job, target, argv, out, det)
					if not ok:
						update_registry(job, {"merge": dict(last, state="tests-failed", ts=_now())})
						raise MergeStop("%s: tests fail after the resolution; fix them, then run the same command again" % job)
				update_registry(job, {"merge": dict(last, state="applied", ts=_now())})
				summary("%s earlier, now resolved%s" % ("had conflicts" if last["state"] == "conflict" else "tests failed",
				                                        ", tests " + tested if tested else ""))
				return {"files": 0, "plus": 0, "minus": 0}
		elif last.get("state") in ("applied", "conflict", "tests-failed"):
			raise MergeStop("%s: the copy changed since it was merged into %s (%s, %s); applying it again would repeat those changes. "
			                "Use --force to apply the current changes anyway" % (job, target, last.get("state"), last.get("ts")))
	data, notes, touched = follow_moves(exp, target, info["base"])
	patch_file = exp["patch"]
	if data != exp["data"]:
		patch_file = exp["patch"][:-len(".patch")] + ".target.patch"
		with open(patch_file, "wb") as fh:
			fh.write(data)
	head = "%s: %d file(s) +%d -%d from %s (base %s)" % (job, exp["files"], exp["plus"], exp["minus"], info["path"], _short(info["base"]))
	det(head)
	for n in notes:
		det("  " + n)
	if not opts["dry"]:
		left = unmerged_paths(target)
		if left:
			raise MergeStop("%s: the target %s has unresolved conflicts (%s); resolve and `git add` them first" % (job, target, ", ".join(left)))
		dirty = sorted(set(touched) & unstaged_paths(target))
		if dirty:
			raise MergeStop("%s: the target has unstaged changes in %s; git apply --3way works on the index. Stage them "
			                "(git -C %s add -- FILES) or commit, then run the same command again" % (job, ", ".join(dirty), target))
	state, text = apply_patch(target, patch_file, check=opts["dry"])
	if opts["dry"]:
		verdict = {"applied": "applies cleanly", "conflict": "applies WITH CONFLICTS", "failed": "does NOT apply"}[state]
		det("  dry run: %s" % verdict)
		summary("%d file(s) +%d -%d, dry run: %s" % (exp["files"], exp["plus"], exp["minus"], verdict))
		if state != "applied" and text:
			for l in text.splitlines()[-8:]:
				out("    | " + l)
		return {"files": exp["files"], "plus": exp["plus"], "minus": exp["minus"], "dry_state": state}
	rec = {"target": target, "sha": exp["sha"], "patch": exp["patch"], "files": exp["files"], "plus": exp["plus"],
	       "minus": exp["minus"], "ts": _now()}
	if not info["registered"]:
		update_registry(job, {"path": info["path"], "source": info["source"], "base": info["base"], "created": _now()})
	if state == "failed":
		raise MergeStop("%s: git apply refused the patch, nothing of it was applied:\n    %s\n  patch: %s" % (job, text.replace("\n", "\n    "), patch_file))
	kept = 0
	if state == "conflict":
		update_registry(job, {"merge": dict(rec, state="conflict")})
		left = unmerged_paths(target)
		if opts.get("keep_both") and left:
			left, kept = resolve_keep_both(target, left, out)
		if left:
			raise MergeStop("%s: applied WITH CONFLICTS in %s%s. Resolve the markers, `git add` the files, then run the same merge-copies "
			                "command again (applied copies are skipped)" % (job, _described(left, target) or "(see git status)",
			                                                                "; %d add/add hunk(s) kept both" % kept if kept else ""))
	det("  applied to %s" % target)
	tested = ""
	if not opts["test_end"]:
		ok, tested = _report_tests(job, target, argv, out, det)
		if not ok:
			update_registry(job, {"merge": dict(rec, state="tests-failed")})
			raise MergeStop("%s: tests fail after applying it; fix them in the target, then run the same command again" % job)
	update_registry(job, {"merge": dict(rec, state="applied")})
	summary("applied %d file(s) +%d -%d%s%s" % (exp["files"], exp["plus"], exp["minus"], ", %d hunk(s) kept both" % kept if kept else "",
	                                          ", tests " + tested if tested else ""))
	return {"files": exp["files"], "plus": exp["plus"], "minus": exp["minus"]}


def merge_copies(jobs, target=None, test=None, no_test=False, test_end=False, dry=False, force=False, out=print, verbose=False,
                 keep_both=False):
	"""Merge the copies of JOBS into TARGET one by one, in the given order; return the exit code (0 done, 1 stopped).

	TARGET defaults to the source the first copy was made from. TEST (string or argv) overrides config copies.test; no_test
	skips tests; test_end runs them once after the last copy instead of after each. dry exports and checks every copy
	against the current target without writing anything (each check is independent of the others).

	Output is compact (one line per copy) unless VERBOSE. KEEP_BOTH resolves add/add hunks (see resolve_keep_both). Without --test,
	config copies.test or --no-test, a target that holds tests/test-kit.sh gets one `test-kit.sh --summary` run after the last copy.
	"""
	reg = read_registry()
	try:
		if target:
			tgt = _toplevel(_abs(target))
			if not tgt:
				raise MergeStop("target %s is not a git work tree" % target)
		else:
			tgt = _toplevel(copy_info(jobs[0], reg).get("source") or "") or None
			if not tgt:
				raise MergeStop("no target: the copy of %s has no local source; pass --target DIR" % jobs[0])
		if not dry:
			owner = M.master_blocks(M.session_pid())
			if owner:
				raise MergeStop("BLOCKED (master lock): merge-copies is master-only. Master is %s." % owner)
		argv = None if no_test else test_argv(test if test is not None else _cfg().get("test"))
		if not argv and not no_test and not dry and os.path.isfile(os.path.join(tgt, "tests", "test-kit.sh")) and shutil.which("bash"):
			argv, test_end = ["bash", os.path.join("tests", "test-kit.sh"), "--summary"], True	# summary-only run once after the last copy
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
		out("done: %d file change(s) +%d -%d in %s; nothing committed. Review `git -C %s status` and `git -C %s diff --cached`, "
		    "then commit." % (tot["files"], tot["plus"], tot["minus"], tgt, tgt, tgt))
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
			rc, st, _ = _git(p, ["status", "--porcelain"])
			changed = "%d changed path(s)" % len([l for l in st.splitlines() if l.strip()]) if rc == 0 else "status unknown"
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

"""Joining many patches: start versions, three-way merge, checks of the joined files and the lost-line report (`merge-check`).

The start version of a patch `NAME.patch` is the folder `NAME.start` beside it: the content, before the patch, of every file the patch
changes. With it, a patch whose hunks no longer fit is merged three-way; without it the patch is refused. Nothing is guessed: a folder
counts as start only when every hunk fits it at the stated places."""
import ast
import collections
import contextlib
import json
import os
from pathlib import Path
import re
import shutil

from smk.base.binding import for_master
from smk.base.errors import KitError
from smk.copies import merge_memory
from smk.copies import patches as P
from smk.copies.merge import BASE_TEXT_MAX, _eol_of, _is_text, _lines, _too_costly, merge_file

LOST_SHOWN = 30	# lines of the lost-line report
EXPORT_AROUND = 20	# lines around a conflict in the export


def start_dir(patch):
	return Path(patch).with_suffix(".start")


def start_folder(patch):
	"""start_dir(PATCH), refused when it is a link or a junction: nothing is read or written through one."""
	top = start_dir(patch)
	if P.is_link(top):
		raise P.PatchError("the start folder is a link: %s" % top)
	return top


def fits_exactly(data, hunks):
	"""True when every hunk of HUNKS stands in the bytes DATA at its stated place."""
	lines = _lines(data)
	return all(lines[s:s + len(old)] == old for s, old, _new in hunks)


def save_starts(patch, candidates):
	"""Save the start version of every file PATCH changes beside it; return (saved paths, paths without a start).

	CANDIDATES(path) yields the possible start contents; the first one in which every hunk fits at its place is taken."""
	saved, missing = [], []
	top = start_folder(patch)
	for old, new, _mode, hunks in P._file_patches(Path(patch).read_bytes()):
		if old is None:
			continue
		path = P._target_file(top, old)	# refuses unsafe paths and links
		rel = path.relative_to(top).as_posix()
		found = next((d for d in candidates(rel) if d is not None and fits_exactly(d, hunks)), None)
		if found is None:
			missing.append(rel)
			continue
		write_new(path, found)
		saved.append(rel)
	if not saved and not missing:
		top.mkdir(exist_ok=True)	# a patch of new files only: the folder says that nothing else is needed
	return saved, missing


def write_new(path, data):
	"""Write DATA into a new file PATH: what stood there (a hard link shares its content with another file) is removed first."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.unlink(missing_ok=True)
	with path.open("xb") as fh:
		fh.write(data)


UNREAD_MOST = 64


class Join:
	"""The state of one join: what was merged three-way, which conflicts are left and which were solved from memory."""

	def __init__(self, target, into=False, memory=True, record=True):
		self.target, self.into, self.memory, self.record = Path(target), into, memory, record
		self.threeway, self.remembered, self.conflicts, self.marked = [], [], [], set()
		self._names, self._unread = [], []	# removed names; changes not yet searched for them
		self._project = None

	@property
	def project(self):
		"""The project key of the target, looked up only when a conflict needs the memory."""
		return self._project or merge_memory.project_of(self.target)

	@project.setter
	def project(self, key):
		self._project = key

	def start(self, patch, rel, old):
		"""Return the start content for the change of REL by PATCH (b"" for a new file), or None without a start version."""
		top = start_folder(patch)
		if not top.is_dir():
			return None
		if old is None:
			return b""
		path = P._target_file(top, rel)
		return path.read_bytes() if path.is_file() else None

	def _conflict(self, rel, patch, reason):
		self.conflicts.append({"path": rel, "job": Path(patch).stem, "patch": str(patch), "reason": reason})

	def three_way(self, patch, rel, old, new, start, current, hunks):
		"""Return the content of REL (None = deleted) from the START version, the CURRENT content and the patch's HUNKS.

		A conflict is recorded; the content then holds markers, or stays as it was where markers are not possible."""
		try:
			theirs = P._apply(start, hunks)
			if new is None:
				if theirs:
					raise P.PatchError("deletion leaves content")
				theirs = None
		except P.PatchError as ex:
			raise P.PatchError("the start version does not fit: %s" % ex) from ex
		if current == theirs:
			return current
		if current is None or theirs is None:
			if theirs is None and current == start:
				return None
			self._conflict(rel, patch, "deleted on one side, changed on the other")
			return current
		if current == start:
			return theirs
		if old is None:
			self._conflict(rel, patch, "new on both sides with different content")
			return current
		if not all(_is_text(d) and len(d) <= BASE_TEXT_MAX for d in (start, current, theirs)) or _too_costly(start, current, theirs):
			raise P.PatchError("cannot be merged line by line (binary, oversized or too repetitive)")
		from smk.base import flat
		from smk.copies import copies
		style = "markdown" if rel.lower().endswith(".md") else for_master(copies, flat.submod)._keep_both_style(rel, str(self.target))
		details = []
		ours = _lines(current)
		merged, nconf, _kept = merge_file(_lines(start), ours, _lines(theirs), style=style, details=details)
		eol = _eol_of(ours)
		if nconf and self.memory:
			merged, details, used = merge_memory.solve(self.project, rel, merged, details, eol, self.record)
			for ident, line in used:
				self.remembered.append((ident, rel, line))
			if used:
				self.marked.update(l.strip() for side in ("ours", "theirs") for l in _lines(theirs if side == "theirs" else current))
		for d in details:
			before, after = merge_memory.around(merged, d, eol)
			self.conflicts.append({"path": rel, "job": Path(patch).stem, "patch": str(patch), "reason": "", "line": d["marker"],
			                       "base": d["base"], "ours": d["ours"], "theirs": d["theirs"], "before": before, "after": after,
			                       "block": merge_memory.block_of(d, eol), "detail": d})
			self.marked.update(l.strip() for side in (d["ours"], d["theirs"]) for l in side)
		data = b"".join(merged)
		if not details:
			if any(not l.endswith(b"\n") for l in merged[:-1]):
				self._conflict(rel, patch, "a line without line ending would stand before others")
				return current
			if rel.endswith(".java") and not java_balanced(data) and java_balanced(current) and java_balanced(theirs):
				self._conflict(rel, patch, "the merged Java file has unbalanced brackets")
				return current
			self.threeway.append((rel, Path(patch).name))
		return data

	def note_names(self, patch, rel, before, after):
		"""Keep the change of REL by PATCH; the Python or Java file is analyzed only when `names` is asked."""
		if rel.endswith((".py", ".java")):
			self._unread.append((patch, rel, before, after))
			if len(self._unread) >= UNREAD_MOST:	# a long series does not hold every version of its files
				self._search_names()

	@property
	def names(self):
		"""The removed names [(name, path, patch)]."""
		self._search_names()
		return self._names

	def _search_names(self):
		unread, self._unread = self._unread, []
		for change in unread:
			self._removed_names(*change)

	def _removed_names(self, patch, rel, before, after):
		old, new = defined(rel, before), defined(rel, after)
		if old is None or new is None:	# a text which does not parse (conflict markers) removes no name
			return
		gone = old - new
		self._names.extend((name, rel, Path(patch).name) for name in gone)

	def report(self, written=False):
		"""Return the lines which name the conflicts. WRITTEN: the line numbers are those of the written files."""
		from smk.copies.merge import conflict_report
		out = []
		for c in self.conflicts:
			if c["reason"]:
				out.append("  conflict: %s: %s (patch %s)" % (c["path"], c["reason"], Path(c["patch"]).name))
				continue
			out.append("  patch %s:" % Path(c["patch"]).name)
			out.extend(conflict_report(c["path"], [c["detail"]], written))
		return out


# ---- checks of the joined files ----

_JAVA_SKIP = re.compile(rb'"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/', re.S)
_JAVA_DEF = re.compile(r"\b(?:class|interface|enum|record)\s+(\w+)|^[ \t]*(?:(?:public|protected|private|static|final|abstract|synchronized)\s+)+"
                       r"(?:<[^>\n]*>\s*)?[\w<>\[\],.? ]*?\b(\w+)\s*[(=;]", re.M)


def java_balanced(data):
	"""True when brackets outside strings and comments of the Java source DATA pair up."""
	stack, pairs = [], {b")": b"(", b"]": b"[", b"}": b"{"}
	for mark in re.findall(rb"[()\[\]{}]", _JAVA_SKIP.sub(b" ", data)):
		if mark not in pairs:
			stack.append(mark)
		elif not stack or stack.pop() != pairs[mark]:
			return False
	return not stack


def defined(rel, data):
	"""Return the names a Python file (module and class level) or a Java file (types and members) defines.

	None: the Python file does not parse."""
	if not data:
		return set()
	if rel.endswith(".py"):
		try:
			tree = ast.parse(data)
		except (SyntaxError, ValueError):
			return None
		names, bodies = set(), [tree.body]
		while bodies:
			for node in bodies.pop():
				if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
					names.add(node.name)
					if isinstance(node, ast.ClassDef):
						bodies.append(node.body)
				elif isinstance(node, (ast.Assign, ast.AnnAssign)):
					for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
						if isinstance(t, ast.Name):
							names.add(t.id)
		return {n for n in names if len(n) > 2 and not n.startswith("__")}
	if rel.endswith(".java"):
		text = _JAVA_SKIP.sub(b" ", data).decode("utf-8", "replace")
		return {n for m in _JAVA_DEF.finditer(text) for n in m.groups() if n and len(n) > 2}
	return set()


def parse_problems(files):
	"""Return one line per Python or Java file of FILES {path: content} which does not parse."""
	out = []
	for rel, data in sorted(files.items()):
		if rel.endswith(".py"):
			try:
				compile(data, rel, "exec", dont_inherit=True)
			except (SyntaxError, ValueError) as ex:
				out.append("check: %s does not parse: %s" % (rel, ex))
		elif rel.endswith(".java") and not java_balanced(data):
			out.append("check: %s has unbalanced brackets" % rel)
	return out


def still_used(names, target, overlay):
	"""Report the removed NAMES [(name, path, patch)] which no file defines any more but a joined file still uses.

	The joined state is TARGET with the OVERLAY {path: content or None} of changed files."""
	if not names:
		return []
	from smk.base import flat
	exts = {os.path.splitext(rel)[1] for _n, rel, _p in names}
	from smk.copies import copies
	paths = {rel for rel, _p in for_master(copies, flat.submod)._walk(str(target)) if os.path.splitext(rel)[1] in exts} | set(overlay)
	defs, words = collections.defaultdict(set), collections.defaultdict(set)
	wanted = {n for n, _r, _p in names}
	pattern = re.compile(rb"\b(?:%s)\b" % b"|".join(re.escape(n.encode()) for n in sorted(wanted)))
	for rel in sorted(paths):
		ext = os.path.splitext(rel)[1]
		if ext not in exts:
			continue
		data = overlay[rel] if rel in overlay else (Path(target) / rel).read_bytes()
		if data is None or len(data) > BASE_TEXT_MAX:
			continue
		hits = {m.decode() for m in pattern.findall(data)}
		if hits:
			own = defined(rel, data)
			if own is None:
				continue
			for n in hits:
				(defs if n in own else words)[n, ext].add(rel)
	out = []
	for name, rel, patch in sorted(set(names)):
		key = name, os.path.splitext(rel)[1]
		if words.get(key) and not defs.get(key):
			out.append("check: %s removed from %s by %s is still used in %s" % (name, rel, patch, ", ".join(sorted(words[key])[:5])))
	return out


# ---- lost lines ----

def lost_lines(patches, read, marked=()):
	"""Return the report of lines of PATCHES which the target lost; READ(path) gives the content in the target (None = absent).

	Added lines (more than 3 characters) which are absent, and removed lines which are back. Lines of conflict solutions (MARKED,
	stripped) are labelled and listed last. A report, never a verdict."""
	added, removed, everywhere, gone = [], [], set(), collections.Counter()
	for patch in patches:
		top = start_folder(patch)
		for old, new, _mode, hunks in P._file_patches(Path(patch).read_bytes()):
			rel = old or new
			plus, minus = collections.Counter(), collections.Counter()
			for _start, before, after in hunks:
				was, now = collections.Counter(l.strip() for l in before), collections.Counter(l.strip() for l in after)
				plus += now - was
				minus += was - now
			start = P._target_file(top, rel) if old and top.is_dir() else None
			gone.update({(rel, l): n for l, n in minus.items()})
			added.extend((rel, Path(patch).name, l, n, start) for l, n in plus.items() if len(l) > 3)
			removed.extend((rel, Path(patch).name, l, n, start) for l, n in minus.items() if len(l) > 3)
			everywhere.update((rel, l) for l in plus)
	cache = {}

	def have(rel):
		if rel not in cache:
			data = read(rel)
			cache[rel] = collections.Counter(l.strip() for l in _lines(data or b""))
		return cache[rel]
	starts = {}

	def had(start):
		"""The lines of the start file START, read once; None without one."""
		if start not in starts:
			starts[start] = collections.Counter(l.strip() for l in _lines(start.read_bytes())) if start and start.is_file() else None
		return starts[start]
	lost = []
	for rel, patch, l, n, start in added:
		before = had(start)
		expected = n if before is None else max(1, before[l] + n - gone[rel, l])
		if have(rel)[l] < expected:
			lost.append((rel, patch, "+", l))
	for rel, patch, l, n, start in removed:
		if (rel, l) in everywhere or not have(rel)[l]:
			continue
		if had(start) is not None:
			if have(rel)[l] > had(start)[l] - n:
				lost.append((rel, patch, "-", l))
		elif len(l) > 20:
			lost.append((rel, patch, "-", l))
	if not lost:
		return []
	lost.sort(key=lambda x: (x[3] in marked, x[0]))
	out = ["lost lines (report only): %d added line(s) absent, %d removed line(s) back" % (
		sum(1 for x in lost if x[2] == "+"), sum(1 for x in lost if x[2] == "-"))]
	for rel, patch, sign, l in lost[:LOST_SHOWN]:
		out.append("  %s (%s): %s %s%s" % (rel, patch, sign, l.decode("utf-8", "replace")[:120],
		                                  "  [solved by hand or memory]" if l in marked else ""))
	if len(lost) > LOST_SHOWN:
		out.append("  ... %d more" % (len(lost) - LOST_SHOWN))
	return out


def check_cli(_name, args):
	"""Entry of `master.py merge-check TARGET PATCH...`; the exit code is 0 also with lost lines."""
	if len(args) < 2 or args[0].startswith("-"):
		raise KitError("usage: master.py merge-check TARGET PATCH...", code=2)
	target = Path(args[0]).resolve()

	def read(rel):
		path = P._target_file(target, rel)
		return path.read_bytes() if path.is_file() else None
	try:
		if not target.is_dir():
			raise ValueError("target is not a directory: %s" % target)
		out = lost_lines(args[1:], read, merge_memory.pending_lines(target))
	except (OSError, ValueError) as ex:
		raise KitError("merge-check: %s" % ex) from ex
	print("\n".join(out) if out else "no lost lines in %d patch(es)" % (len(args) - 1))


# ---- conflicts for a model ----

def export_enabled(target):
	"""The setting copies.merge_export of the project of the folder TARGET (off unless switched on)."""
	from smk.base import flat
	from smk.copies import copies
	return for_master(copies, flat.submod).project_cfg(merge_memory.project_of(target)).get("merge_export") is True


def export(path, join, patches):
	"""Write the conflicts of JOIN with the lines around them and the change log lines of the patches into the file PATH."""
	logs = {}
	for patch in patches:
		logs[str(patch)] = [l.decode("utf-8", "replace").rstrip() for old, new, _m, hunks in P._file_patches(Path(patch).read_bytes())
		                    if os.path.basename(old or new).upper().startswith("CHANGELOG")
		                    for _s, before, after in hunks for l in after if l not in before and l.strip()]
	rows = []
	for c in join.conflicts:
		if c["reason"]:
			rows.append({"path": c["path"], "patch": Path(c["patch"]).name, "reason": c["reason"]})
			continue
		data = _lines((join.target / c["path"]).read_bytes()) if (join.target / c["path"]).is_file() else []
		at = c["line"] - 1
		text = lambda ls: b"".join(ls).decode("utf-8", "replace")
		rows.append({"path": c["path"], "patch": Path(c["patch"]).name, "base": text(c["base"]), "ours": text(c["ours"]),
		             "theirs": text(c["theirs"]), "around": text(data[max(0, at - EXPORT_AROUND):at + EXPORT_AROUND]),
		             "changelog": {Path(p).name: v for p, v in logs.items() if p == c["patch"] or
		                           any((o or n) == c["path"] for o, n, _m, _h in P._file_patches(Path(p).read_bytes()))}})
	if P.is_link(Path(path)):
		raise P.PatchError("the export file is a link: %s" % path)
	Path(path).parent.mkdir(parents=True, exist_ok=True)
	try:
		with open(path, "xb") as fh:	# a file made since the first look stays
			fh.write(json.dumps(rows, indent=1).encode("utf-8"))
	except FileExistsError as ex:
		raise P.PatchError("%s exists already; --export makes a new file" % path) from ex


def copy_folder(source, dest, exclude=None):
	"""Make DEST a new folder with the files of SOURCE (cloned where the disk can); DEST must not exist. Without EXCLUDE (folders to
	leave out) neither folder may contain the other."""
	from smk.base import flat
	from smk.base import platform_compat as PC
	from smk.copies import copies
	C = for_master(copies, flat.submod)
	if os.path.lexists(dest):	# before realpath: a link which points nowhere would name another folder
		raise P.PatchError("%s exists already; --into makes a new folder" % dest)
	source, dest = os.path.realpath(str(source)), os.path.realpath(str(dest))
	if (source + os.sep).startswith(dest + os.sep) or (exclude is None and (dest + os.sep).startswith(source + os.sep)):
		raise P.PatchError("the new folder and the target contain each other")
	os.makedirs(dest)
	try:
		for rel, path in C._walk(source, [dest, *(exclude or ())], strict=True):	# an unreadable folder would be missing in the copy
			out = os.path.join(dest, *rel.split("/"))
			os.makedirs(os.path.dirname(out), exist_ok=True)
			if not PC.clone_file(path, out):
				with contextlib.suppress(FileNotFoundError):	# gone since it was listed
					shutil.copy2(path, out)
	except BaseException:
		shutil.rmtree(dest, ignore_errors=True)
		raise

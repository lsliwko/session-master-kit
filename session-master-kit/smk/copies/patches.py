"""Apply unified text patches in order, validating the complete result before writing it."""
import argparse
import contextlib
import difflib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

from smk.base.binding import for_master
from smk.base import flat
from smk.base import side_files
from smk.base.errors import KitError
from smk.base import platform_compat as PC
from smk.copies.merge import _lines as _merge_lines, _too_costly, merge_file
from smk.project import folders


class PatchError(ValueError):
	"""Invalid, conflicting or unsupported patch."""


def _lines(data):
	"""Split on LF only, keeping CRLF and a possible unterminated last line."""
	parts = data.split(b"\n")
	return [line + b"\n" for line in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _header(line):
	return line[4:].split(b"\t", 1)[0].rstrip(b"\r\n").decode("utf-8")


def _hunk(lines, i, ends=None):
	"""((first line, old lines, new lines), next index) of the hunk at I. ENDS (a list) receives whether its last line is context."""
	match = re.match(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[i])
	if not match:
		raise PatchError("invalid hunk header")
	start, count, _, added = (int(v) if v is not None else 1 for v in match.groups())
	old, new = [], []
	i += 1
	while len(old) < count or len(new) < added:
		if i >= len(lines) or lines[i][:1] not in (b" ", b"-", b"+"):
			raise PatchError("truncated hunk at line %d" % start)
		kind, content = lines[i][:1], lines[i][1:]
		i += 1
		if i < len(lines) and lines[i].rstrip(b"\r\n") == b"\\ No newline at end of file":
			content = content[:-1]
			i += 1
		if kind != b"+":
			old.append(content)
		if kind != b"-":
			new.append(content)
	if len(old) != count or len(new) != added or (count and start == 0):
		raise PatchError("invalid hunk lengths at line %d" % start)
	if ends is not None:
		ends.append(bool(count or added) and kind == b" ")
	return (start - bool(count), old, new), i


def _epoch(line):
	"""Whether the date of a ---/+++ line is the Unix epoch in any time zone: `diff -N` writes it for a file that does not exist."""
	return bool(re.search(rb"\t(1969-12-31|1970-01-01) ", line))


def _file_patches(data, ends=None):
	"""Yield paths, regular-file modes and hunks from plain or prefixed unified diffs. ENDS as in _hunk(), for all hunks in their order."""
	lines, i = _lines(data), 0
	while i < len(lines):
		# The command line that `diff -r` puts before each file says nothing that the two headers do not say.
		if not lines[i].strip() or (lines[i].startswith(b"diff ") and not lines[i].startswith(b"diff --git ")):
			i += 1
			continue
		old = new = None
		epochs = False, False
		modes = {}
		git_path = None
		if lines[i].startswith(b"diff --git "):
			match = re.fullmatch(rb"diff --git a/(.+) b/\1", lines[i].rstrip(b"\r\n"))
			if not match:
				raise PatchError("unsupported file header (renames and quoted paths are unsupported)")
			git_path = match[1].decode("utf-8")
			i += 1
			while i < len(lines):
				line = lines[i].rstrip(b"\r\n")
				mode = re.fullmatch(rb"(old mode|new mode|new file mode|deleted file mode) (100644|100755)", line)
				if mode:
					modes[mode[1]] = int(mode[2], 8) & 0o777
				elif not re.fullmatch(rb"index [0-9a-f]+\.\.[0-9a-f]+(?: 100(?:644|755))?", line):
					break
				i += 1
		if i < len(lines) and lines[i].startswith(b"--- "):
			if i + 1 >= len(lines) or not lines[i + 1].startswith(b"+++ "):
				raise PatchError("missing +++ file header")
			old, new = _header(lines[i]), _header(lines[i + 1])
			epochs = _epoch(lines[i]), _epoch(lines[i + 1])
			i += 2
			if (old.startswith("a/") or old == "/dev/null") and (new.startswith("b/") or new == "/dev/null"):
				old = old[2:] if old != "/dev/null" else None
				new = new[2:] if new != "/dev/null" else None
			else:
				old, new = (None if p == "/dev/null" else p for p in (old, new))
				# `diff -r base kit`: two folder names before one and the same path.
				if old and new and old != new and old.partition("/")[2] and old.partition("/")[2] == new.partition("/")[2]:
					old = new = old.partition("/")[2]
		elif git_path and modes:
			old = None if b"new file mode" in modes else git_path
			new = None if b"deleted file mode" in modes else git_path
		else:
			raise PatchError("expected unified file header, got %r" % lines[i:i + 1])
		# Only /dev/null or an epoch date (below) may denote a missing side of a patch.
		if old == "" or new == "":
			raise PatchError("empty file path")
		if (old and new and old != new) or (git_path is not None and (old or new) != git_path) or not (old or new):
			raise PatchError("unsupported or inconsistent file paths")
		hunks = []
		first = i
		while i < len(lines) and lines[i].startswith(b"@@ "):
			hunk, i = _hunk(lines, i, ends)
			hunks.append(hunk)
		if hunks and old and new:
			if epochs[0] and re.match(rb"@@ -0,0 ", lines[first]):
				old = None
			elif epochs[1] and re.match(rb"@@ -\S+ \+0,0 ", lines[first]):
				new = None
		if not hunks and not modes:
			raise PatchError("missing hunks for %s" % (old or new))
		mode = modes.get(b"new file mode", modes.get(b"new mode"))
		yield old, new, mode, hunks


def is_link(path):
	"""True for a symlink or a Windows directory junction."""
	return os.path.islink(path) or os.path.isjunction(path)


def _target_file(target, rel):
	parts = rel.split("/")
	if any(p in ("", ".", "..") or p.lower() == ".git" for p in parts) or any(c in rel for c in '\\:\x00"'):
		raise PatchError("unsafe path: %s" % rel)
	path = target
	for part in parts:
		path = path / part
		if is_link(path):
			raise PatchError("symlink in target path: %s" % rel)
	return path


def _read(path):
	try:
		mode = path.lstat().st_mode
	except FileNotFoundError:
		return None
	if not stat.S_ISREG(mode):
		raise PatchError("not a regular file: %s" % path)
	return path.read_bytes(), stat.S_IMODE(mode)


def _apply(data, hunks):
	"""Return patched bytes, allowing only the final line to lack a newline."""
	lines, offset, end = _lines(data), 0, 0
	for start, old, new in hunks:
		pos = start + offset
		if pos < end or pos > len(lines) or lines[pos:pos + len(old)] != old:
			# A preceding patch may have shifted the hunk. Require an exact, unique match.
			matches = []
			for p in range(end, len(lines) - len(old) + 1) if old else ():
				if lines[p] == old[0] and lines[p:p + len(old)] == old:	# the first line alone rules out nearly every place
					matches.append(p)
					if len(matches) > 1:
						break
			if len(matches) != 1:
				raise PatchError("conflict at line %d (context missing or ambiguous)" % (start + 1))
			pos = matches[0]
		lines[pos:pos + len(old)] = new
		end = pos + len(new)
		offset = end - start - len(old)
	if any(not line.endswith(b"\n") for line in lines[:-1]):
		raise PatchError("unterminated line before end of file")
	return b"".join(lines)


def _keep_both(base, ours, hunks, style):
	"""Three-way merge for a file of config copies.keep_both that an earlier patch already changed: BASE is the file in the target, OURS
	the result so far, theirs BASE with HUNKS. None when the patch was not made from BASE or the two sides really conflict."""
	try:
		theirs = _apply(base, hunks)
	except PatchError:
		return None
	if _too_costly(base, ours, theirs):
		return None
	merged, conflicts, _kept = merge_file(_merge_lines(base), _merge_lines(ours), _merge_lines(theirs), style=style)
	return None if conflicts else b"".join(merged)


def is_applied(target, name):
	"""True when the patch file NAME is in the folder TARGET: it can be taken back there as a whole, and not be applied again."""
	target, again = Path(target), True
	try:
		for old, new, mode, hunks in _file_patches(Path(name).read_bytes()):
			if PC.is_windows():
				mode = None	# no permission bits there
			current = _read(_target_file(target, old or new))
			data = current and current[0]
			back, shift = [], 0
			for start, before, after in hunks:
				back.append((start + shift, after, before))
				shift += len(after) - len(before)
			if (data is None) != (new is None):
				return False
			if new is not None:
				rest = _apply(data, back)
				if old is None and rest or mode is not None and (current[1] ^ mode) & 0o100:
					return False
			if (data is None) != (old is None) or mode is not None:	# with a mode: the file had the other one before
				again = False
			elif old is not None:
				try:
					_apply(data, hunks)
				except PatchError:
					again = False
	except (OSError, UnicodeError, PatchError):
		return False
	return not again


def installed(target, data):
	"""Why the patch DATA (bytes) is not in the folder TARGET exactly as written, or None when it is: every hunk at the lines its header names,
	one without context behind it at the end of the file, new files with nothing else in them, deleted files gone, and the file modes."""
	state, ends = {}, []
	try:
		changes = list(_file_patches(data, ends))
		for old, new, mode, hunks in reversed(changes):	# back from the last change of a file to its first
			rel = old or new
			context, ends = ends[len(ends) - len(hunks):], ends[:len(ends) - len(hunks)]
			current = state[rel] if rel in state else _read(_target_file(Path(target), rel))
			if (current is None) != (new is None):
				return "%s: %s" % (rel, "is missing" if current is None else "is still there")
			if mode is not None and not PC.is_windows() and (current[1] ^ mode) & 0o100:
				return "%s: has another file mode" % rel
			lines, shift = _lines(current[0]) if current else [], 0
			back = []	# (first line, lines of the patch, lines before it)
			for (start, before, after), followed in zip(hunks, context):
				at, end = start + shift, start + shift + len(after)
				if lines[at:end] != after or not followed and end != len(lines):
					return "%s: line %d is not as in the patch" % (rel, at + 1)
				back.append((at, after, before))
				shift += len(after) - len(before)
			for at, after, before in reversed(back):
				lines[at:at + len(after)] = before
			if old is None and lines:
				return "%s: holds more than the patch" % rel
			state[rel] = None if old is None else (b"".join(lines), current[1] if current else mode or 0o644)
	except (OSError, UnicodeError, PatchError) as ex:
		return str(ex)
	return None if changes else "there is no change in the patch"


def _headings(data):
	"""The `## ` headings of a change log, each with its version only."""
	return [b" ".join(line.split()[:2]) for line in _lines(data) if line.startswith(b"## ")]


def _add_under_headings(data, hunks):
	"""DATA (a change log) with the lines HUNKS only add, each under its `## ` heading: at the end of the section of that version, else
	as a new section above the first one. None when a hunk removes a line, an added line has no heading in it or only empty lines are added."""
	added = []	# [heading, lines, whether the heading is added too]
	for _start, old, new in hunks:
		heading = None
		for tag, _a, _b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
			if tag not in ("equal", "insert"):
				return None
			for line in new[c:d]:
				if line.startswith(b"## "):
					heading = line
					if tag == "insert":
						added.append((heading, [], True))
				elif tag == "insert":
					if heading is None:
						if line.strip():
							return None
						continue
					if not added or added[-1][0] != heading:
						added.append((heading, [], False))
					added[-1][1].append(line)
	if not any(new or b"".join(body).strip() for _heading, body, new in added):
		return None
	lines, last = _lines(data), None	# last: the version of the section added before
	for heading, body, new in added:
		while body and not body[0].strip():
			body = body[1:]
		while body and not body[-1].strip():
			body = body[:-1]
		if not body and not new:
			continue
		if body and any(lines[i:i + len(body)] == body for i in range(len(lines))):
			return None	# already there: the patch engine says what is wrong
		key = _headings(heading)[0]
		tops = [i for i, line in enumerate(lines) if line.startswith(b"## ")]
		at = next((i for i in tops if _headings(lines[i])[0] == key), None)
		if at is None:
			before = next((i for i in tops if _headings(lines[i])[0] == last), -1)	# several new sections keep their order
			where = next((i for i in tops if i > before), len(lines))
			last = key
			lines[where:where] = [heading, b"\n"] + body + [b"\n"] * bool(body)
		elif body:
			end = next((i for i in tops if i > at), len(lines))
			while end > at + 1 and not lines[end - 1].strip():
				end -= 1
			lines[end:end] = ([b"\n"] if end == at + 1 else []) + body
	return b"".join(lines)


def _join_changelog(data, hunks):
	"""DATA with HUNKS: as written when that keeps one section per version, else the added lines joined under their headings."""
	try:
		done = _apply(data, hunks)
	except PatchError:
		return _add_under_headings(data, hunks)
	if len(set(_headings(done))) < len(_headings(done)):
		return _add_under_headings(data, hunks) or done
	return done


def _plan(target, patches, join=None, add_lines=False, contents=None):
	"""Build the original and resulting file states without modifying the target. CONTENTS: {patch: bytes} of patches that are read already.

	With JOIN (joining.Join) a change whose hunks do not fit is merged three-way from the patch's start version; its conflicts are
	collected in JOIN instead of raised."""
	original, result, sources = {}, {}, {}
	for patch in patches:
		try:
			for old, new, mode, hunks in _file_patches(contents[patch] if contents and patch in contents else Path(patch).read_bytes()):
				rel = old or new
				path = _target_file(target, rel)
				if rel not in original:
					original[rel] = result[rel] = _read(path)
				current = result[rel]
				if current is None and new and hunks and hunks[0][0] == 0 and not hunks[0][1]:
					old = None	# `@@ -0,0` for a file that does not exist
				try:
					data = None
					if (current is None) != (old is None):
						raise PatchError("%s: expected %s file" % (rel, "a new" if old is None else "an existing"))
					if old and new and current != original[rel] and original[rel]:
						from smk.copies import copies
						style = for_master(copies, flat.submod)._keep_both_style(rel, str(target))
						if style:
							data = _keep_both(original[rel][0], current[0], hunks, style)
					if data is None and add_lines and old and new and current and rel.rsplit("/", 1)[-1] == "CHANGELOG.md":
						data = _join_changelog(current[0], hunks)
					if data is None:
						data = _apply(current[0] if current else b"", hunks)
					if new is None and data:
						raise PatchError("deletion leaves content")
					if new is None:
						data = None
				except PatchError as ex:
					start = join.start(patch, rel, old) if join else None
					text = str(ex) if str(ex).startswith(rel + ":") else "%s: %s" % (rel, ex)
					if start is None:
						raise PatchError(text) from ex
					try:
						data = join.three_way(patch, rel, old, new, start, current[0] if current else None, hunks)
					except PatchError as again:
						raise PatchError("%s: %s" % (rel, again)) from again
				if join:
					join.note_names(patch, rel, current[0] if current else b"", data)
				result[rel] = None if data is None else (data, mode if mode is not None else current[1] if current else 0o644)
				sources[rel] = patch
		except (OSError, ValueError) as ex:
			raise PatchError("%s: %s" % (patch, ex)) from ex
	return original, result, sources


def _check_terms(original, result, terms):
	if not terms:
		return
	for rel, state in result.items():
		if original[rel] == state:
			continue
		before = original[rel][0] if original[rel] else b""
		after = state[0] if state else b""
		diff = b"".join(difflib.diff_bytes(difflib.unified_diff, _lines(before), _lines(after)))
		text = (rel + "\n" + diff.decode("utf-8", "replace")).casefold()
		for term in terms:
			if term.casefold() in text:
				raise PatchError("forbidden term %r in resulting diff for %s" % (term, rel))


def _install(target, original, result, sources):
	"""Compile staged Python files, then install the validated changes one after the other."""
	changed = [rel for rel in result if original[rel] != result[rel]]
	folder = folders.temp_folder(target, "merge-patches", dir=folders.temp_place([target])(target / "new") or str(target))
	note = side_files.note(target, stage=folder)
	keep = False
	try:
		stage, backup = Path(folder) / "new", Path(folder) / "old"
		for rel, state in result.items():
			if state is None:
				continue
			path = stage / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			with path.open("xb") as f:
				f.write(state[0])
			if rel.endswith(".py") and state != original[rel]:	# as _compile_check: an unchanged file is not this merge's fault
				compiled = subprocess.run([sys.executable, "-I", "-m", "py_compile", str(path)], capture_output=True, text=True)
				if compiled.returncode:
					raise PatchError("%s: py_compile failed for %s\n%s" % (sources[rel], rel, compiled.stderr.strip()))
			path.chmod(state[1])
		for rel in changed:
			path = _target_file(target, rel)
			if _read(path) != original[rel]:
				raise PatchError("%s changed while preparing patches" % rel)
			if original[rel] is not None:
				old = backup / rel
				old.parent.mkdir(parents=True, exist_ok=True)
				shutil.copy2(path, old)
		written = []
		try:
			for rel in changed:
				path = _target_file(target, rel)
				if _read(path) != original[rel]:
					raise PatchError("%s changed while installing patches" % rel)
				if result[rel] is None:
					path.unlink()
				else:
					for parent in reversed([p for p in path.parents if not os.path.lexists(p)]):
						parent.mkdir()	# refuses a folder or link that another writer put there meanwhile
					if original[rel] is not None:
						PC.replace_atomic(stage / rel, path)
					elif not PC.place_new(stage / rel, path):
						raise PatchError("%s appeared while installing patches" % rel)
				written.append(rel)
		except (OSError, PatchError, KeyboardInterrupt) as ex:
			if not written:
				raise
			keep = any(original[rel] is not None for rel in changed)	# another writer can have changed a written file since: nothing is put back
			raise PatchError("%s; stopped after %d of %d files, already changed: %s; %s" % (ex, len(written), len(changed), ", ".join(written),
				"the originals are kept in %s" % backup if keep else "these are new, there are no originals")) from ex
	finally:
		if not keep:
			shutil.rmtree(folder, ignore_errors=True)	# exFAT on macOS: companion files vanish with their entry
		os.remove(note)
	return len(changed)


def _compile_check(result, sources, original):
	"""The compile check of _install without a file: for --dry-run, which writes nothing, and for --into."""
	for rel, state in result.items():
		if state is not None and rel.endswith(".py") and state != original[rel]:
			try:
				compile(state[0], rel, "exec", dont_inherit=True)
			except (SyntaxError, ValueError) as ex:
				raise PatchError("%s: py_compile failed for %s\n%s" % (sources[rel], rel, ex)) from ex


def _write_into(newdir, result, original):
	"""Write the changed files into the copy NEWDIR (conflicted files with their markers)."""
	changed = [rel for rel in result if original[rel] != result[rel]]
	for rel in changed:
		path = _target_file(newdir, rel)
		if result[rel] is None:
			path.unlink()
			continue
		path.parent.mkdir(parents=True, exist_ok=True)
		if path.exists():
			path.unlink()	# a clone or link of the target keeps its own content
		path.write_bytes(result[rel][0])
		path.chmod(result[rel][1])
	return len(changed)


def _into_problems(join, result, sources, original):
	"""The files of --into which do not compile and have no conflict markers: written for the joiner, never reported as passed."""
	conflicted, out = {c["path"] for c in join.conflicts}, []
	for rel in sorted(set(result) - conflicted):
		try:
			_compile_check({rel: result[rel]}, sources, original)
		except PatchError as ex:
			out.append(str(ex))
	return out


def _checks(target, join, result, original):
	"""The report lines after a three-way merge: files which do not parse and removed names which are still used."""
	from smk.copies import joining
	if not join.threeway and not join.conflicts:
		return []
	changed = {rel: state and state[0] for rel, state in result.items() if state != original[rel]}
	conflicted = {c["path"] for c in join.conflicts}
	merged = {rel: changed[rel] for rel, _p in join.threeway if changed.get(rel) is not None and rel not in conflicted}
	return joining.parse_problems(merged) + joining.still_used(join.names, target, changed)


def _record_conflicts(newdir, join, result):
	from smk.copies import merge_memory
	files = {}
	for c in join.conflicts:
		if not c["reason"] and result.get(c["path"]):
			files.setdefault(c["path"], (result[c["path"]][0], []))[1].append(c)
	merge_memory.pending_save(newdir, join.project, files)


def cli(_name, args):
	"""Entry of `master.py merge-patches`: parse the arguments and merge the patches into the target."""
	parser = argparse.ArgumentParser(prog="master.py merge-patches")
	parser.add_argument("target", type=Path)
	parser.add_argument("patches", nargs="+")
	parser.add_argument("--forbid", action="append", default=[])
	parser.add_argument("--dry-run", action="store_true")
	parser.add_argument("--no-memory", action="store_true", help="do not use remembered solutions")
	parser.add_argument("--into", type=Path, help="write everything, conflicts with markers, into this new folder")
	parser.add_argument("--export", type=Path, help="with --into: write the conflicts into this file (setting copies.merge_export)")
	options = parser.parse_args(args)
	target = options.target.resolve()
	try:
		if not target.is_dir():
			raise PatchError("target is not a directory: %s" % target)
		from smk.copies import copies, joining
		if options.into and options.dry_run:
			raise PatchError("--into writes; it cannot be combined with --dry-run")
		if options.export and not (options.into and joining.export_enabled(target)):
			raise PatchError("--export needs --into and the setting copies.merge_export (off by default)")
		from smk.session import work_zone
		if not options.dry_run:
			work_zone.require(str((options.into or target).resolve()), "merge-patches" + (" --into" if options.into else ""), inside_projects=not options.into)
		if options.export:
			work_zone.require(str(options.export.resolve()), "merge-patches --export")
			if os.path.lexists(options.export):
				raise PatchError("%s exists already; --export makes a new file" % options.export)
		join = joining.Join(target, into=bool(options.into), memory=not options.no_memory, record=not options.dry_run)
		broken = []
		try:
			with contextlib.nullcontext() if options.dry_run else copies.target_lock(target):
				original, result, sources = _plan(target, options.patches, join)
				_check_terms(original, result, options.forbid)
				notes = _checks(target, join, result, original)
				if options.into:
					broken = _into_problems(join, result, sources, original)
					joining.copy_folder(target, options.into)
					try:
						count = _write_into(options.into.resolve(), result, original)
						_record_conflicts(options.into, join, result)
						if options.export:
							joining.export(options.export, join, options.patches)
					except BaseException:
						shutil.rmtree(options.into, ignore_errors=True)	# made by this run
						raise
				elif join.conflicts:
					print("\n".join(join.report() + notes), file=sys.stderr)
					raise PatchError("%d conflict(s), nothing written; --into NEWDIR writes them with markers for one joining agent"
					                 % len(join.conflicts))
				elif options.dry_run:
					_compile_check(result, sources, original)
					count = sum(original[rel] != result[rel] for rel in result)
				else:
					count = _install(target, original, result, sources)
		except copies.MergeStop as ex:
			raise PatchError(str(ex)) from ex
	except (OSError, ValueError, KitError) as ex:
		parser.exit(1, "merge-patches: %s\n" % ex)
	for rel, patch in join.threeway:
		print("three-way: %s (patch %s)" % (rel, patch))
	for ident, rel, line in join.remembered:
		print("remembered %s %s:%d" % (ident, rel, line))
	if join.threeway or join.remembered:
		print("three-way: %d file merge(s) without conflict, %d conflict(s) solved from memory" % (len(join.threeway), len(join.remembered)))
	if notes:
		print("\n".join(notes))
	if not options.dry_run:
		final = options.into.resolve() if options.into else target

		def read(rel):
			path = _target_file(final, rel)
			return path.read_bytes() if path.is_file() else None
		lost = joining.lost_lines(options.patches, read, join.marked)
		if lost:
			print("\n".join(lost))
	if join.conflicts:
		if broken:
			print("\n".join(broken))
		print("\n".join(join.report(written=True)))
		print("merged %d patch(es) into %s, %d changed file(s), %d CONFLICT(S) left; solve them, test, then "
		      "`master.py merge-memory learn %s RESULT`" % (len(options.patches), options.into, count, len(join.conflicts), options.into))
		parser.exit(1)
	if broken:
		parser.exit(1, "%s\nmerged %d patch(es) into %s, %d changed file(s), %d file(s) do not compile\n" % (
			"\n".join(broken), len(options.patches), options.into, count, len(broken)))
	print("%s %d patch(es), %d changed file(s); Python compile and forbidden-term checks passed" % (
		"dry run, nothing written: would merge" if options.dry_run else "merged", len(options.patches), count))

"""Apply unified text patches in order, validating the complete result before writing it."""
import argparse
import difflib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

from smk.base import side_files
from smk.base import platform_compat as PC
from smk.project import folders


class PatchError(ValueError):
	"""Invalid, conflicting or unsupported patch."""


def _lines(data):
	"""Split on LF only, keeping CRLF and a possible unterminated last line."""
	parts = data.split(b"\n")
	return [line + b"\n" for line in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _header(line):
	return line[4:].split(b"\t", 1)[0].rstrip(b"\r\n").decode("utf-8")


def _hunk(lines, i):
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
	return (start - bool(count), old, new), i


def _file_patches(data):
	"""Yield paths, regular-file modes and hunks from plain or prefixed unified diffs."""
	lines, i = _lines(data), 0
	while i < len(lines):
		if not lines[i].strip():
			i += 1
			continue
		old = new = None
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
			i += 2
			if (old.startswith("a/") or old == "/dev/null") and (new.startswith("b/") or new == "/dev/null"):
				old = old[2:] if old != "/dev/null" else None
				new = new[2:] if new != "/dev/null" else None
			else:
				old, new = (None if p == "/dev/null" else p for p in (old, new))
		elif git_path and modes:
			old = None if b"new file mode" in modes else git_path
			new = None if b"deleted file mode" in modes else git_path
		else:
			raise PatchError("expected unified file header, got %r" % lines[i:i + 1])
		# Only /dev/null may denote a missing side of a patch.
		if old == "" or new == "":
			raise PatchError("empty file path")
		if (old and new and old != new) or (git_path is not None and (old or new) != git_path) or not (old or new):
			raise PatchError("unsupported or inconsistent file paths")
		hunks = []
		while i < len(lines) and lines[i].startswith(b"@@ "):
			hunk, i = _hunk(lines, i)
			hunks.append(hunk)
		if not hunks and not modes:
			raise PatchError("missing hunks for %s" % (old or new))
		mode = modes.get(b"new file mode", modes.get(b"new mode"))
		yield old, new, mode, hunks


def _target_file(target, rel):
	parts = rel.split("/")
	if any(p in ("", ".", "..") or p.lower() == ".git" for p in parts) or any(c in rel for c in '\\:\x00"'):
		raise PatchError("unsafe path: %s" % rel)
	path = target
	for part in parts:
		path = path / part
		if path.is_symlink():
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
			matches = [p for p in range(end, len(lines) - len(old) + 1) if old and lines[p:p + len(old)] == old]
			if len(matches) != 1:
				raise PatchError("conflict at line %d (context missing or ambiguous)" % (start + 1))
			pos = matches[0]
		lines[pos:pos + len(old)] = new
		end = pos + len(new)
		offset = end - start - len(old)
	if any(not line.endswith(b"\n") for line in lines[:-1]):
		raise PatchError("unterminated line before end of file")
	return b"".join(lines)


def _plan(target, patches):
	"""Build the original and resulting file states without modifying the target."""
	original, result, sources = {}, {}, {}
	for patch in patches:
		try:
			for old, new, mode, hunks in _file_patches(Path(patch).read_bytes()):
				rel = old or new
				path = _target_file(target, rel)
				if rel not in original:
					original[rel] = result[rel] = _read(path)
				current = result[rel]
				if (current is None) != (old is None):
					raise PatchError("%s: expected %s file" % (rel, "a new" if old is None else "an existing"))
				try:
					data = _apply(current[0] if current else b"", hunks)
					if new is None and data:
						raise PatchError("deletion leaves content")
				except PatchError as ex:
					raise PatchError("%s: %s" % (rel, ex)) from ex
				result[rel] = (data, mode if mode is not None else current[1] if current else 0o644) if new else None
				sources[rel] = patch
		except (OSError, ValueError) as ex:
			raise PatchError("%s: %s" % (patch, ex)) from ex
	return original, result, sources


def _check_terms(original, result, terms):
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
	"""Compile staged Python files, then install validated changes with rollback on write errors."""
	changed = [rel for rel in result if original[rel] != result[rel]]
	folder = folders.temp_folder(target, "merge-patches", dir=folders.temp_place([target])(target / "new") or str(target))
	note = side_files.note(target, stage=folder)
	try:
		stage, backup = Path(folder) / "new", Path(folder) / "old"
		for rel, state in result.items():
			if state is None:
				continue
			path = stage / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			with path.open("xb") as f:
				f.write(state[0])
			if rel.endswith(".py"):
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
		written, created_dirs = [], []
		try:
			for rel in changed:
				path = target / rel
				if result[rel] is None:
					path.unlink()
				else:
					missing = []
					parent = path.parent
					while not parent.exists():
						missing.append(parent)
						parent = parent.parent
					for parent in reversed(missing):
						parent.mkdir()
						created_dirs.append(parent)
					PC.replace_atomic(stage / rel, path)
				written.append(rel)
		except OSError:
			for rel in reversed(written):
				if original[rel] is None:
					(target / rel).unlink()
				else:
					PC.replace_atomic(backup / rel, target / rel)
			for parent in reversed(created_dirs):
				parent.rmdir()
			raise
	finally:
		shutil.rmtree(folder)
		os.remove(note)
	return len(changed)


def cli(_name, args):
	parser = argparse.ArgumentParser(prog="master.py merge-patches")
	parser.add_argument("target", type=Path)
	parser.add_argument("patches", nargs="+")
	parser.add_argument("--forbid", action="append", default=[])
	options = parser.parse_args(args)
	target = options.target.resolve()
	try:
		if not target.is_dir():
			raise PatchError("target is not a directory: %s" % target)
		original, result, sources = _plan(target, options.patches)
		_check_terms(original, result, options.forbid)
		count = _install(target, original, result, sources)
	except (OSError, ValueError) as ex:
		parser.exit(1, "merge-patches: %s\n" % ex)
	print("merged %d patch(es), %d changed file(s); Python compile and forbidden-term checks passed" % (len(options.patches), count))

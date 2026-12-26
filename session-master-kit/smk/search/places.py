"""Places in indexed sources: the method or class that encloses a line, and the uses of a field or constant."""
import bisect
import os
import re

from smk.readers.scan import braces, mask
from smk.search import data_index

HOLDERS = ("class", "method", "ctor", "function")
INDENTED = (".py", ".pyi")


def spans(path, source, rows):
	"""(first line, last line, name) of the definitions ROWS (line, owner, name) of one source file."""
	lines = source.split("\n")
	out = []
	if os.path.splitext(path)[1].lower() in INDENTED:
		for line, owner, name in rows:
			indent = len(lines[line - 1]) - len(lines[line - 1].lstrip()) if 0 < line <= len(lines) else 0
			last = line
			for number in range(line + 1, len(lines) + 1):
				text = lines[number - 1]
				if text.strip():
					if len(text) - len(text.lstrip()) <= indent and not text.lstrip().startswith((")", "]")):
						break
					last = number
			out.append((line, last, f"{owner}.{name}" if owner else name))
		return out
	syntax = getattr(data_index.registry.source(path), "SYNTAX", None)
	text = mask(source, syntax) if syntax else source
	starts = [0] + [m.end() for m in re.finditer("\n", text)]
	closing = dict(braces(text))
	opener = re.compile(r"[{;]")
	for line, owner, name in rows:
		if not 0 < line <= len(starts):
			continue
		found = opener.search(text, starts[line - 1])
		end = closing.get(found.start(), len(text)) if found and found[0] == "{" else (found.start() if found else len(text))
		out.append((line, bisect.bisect_right(starts, end), f"{owner}.{name}" if owner else name))
	return out


class Enclosing:
	"""Name of the innermost definition around a line, from the index C and the files below ROOT (each file is read once)."""

	def __init__(self, c, root, max_bytes):
		self.c, self.root, self.max_bytes, self.seen = c, root, max_bytes, {}

	def __call__(self, path, number):
		if path not in self.seen:
			marks = ",".join("?" * len(HOLDERS))
			rows = self.c.execute(f"select line,owner,name from sym where path=? and kind in ({marks}) order by line", (path, *HOLDERS)).fetchall()
			source = data_index.read_source(self.root, path, self.max_bytes) if rows else None
			self.seen[path] = spans(path, source, rows) if source is not None else []
		inside = [s for s in self.seen[path] if s[0] <= number <= s[1]]
		return max(inside, key=lambda s: (s[0], -s[1]))[2] if inside else ""


def field_uses(c, root, name, max_bytes):
	"""[(path, line)] where the field NAME or `Owner.NAME` is used in code (comments, strings and its definition left out).
	None when the index has no such field."""
	owner, _, member = name.rpartition(".")
	sql = "select path,line from sym where kind='field' and name=?" + (" and owner=?" if owner else "")
	defined = set(c.execute(sql, (member, owner) if owner else (member,)).fetchall())
	if not defined:
		return None
	return name_uses(c, root, member, owner, defined, max_bytes)


def name_uses(c, root, member, owner, defined, max_bytes):
	"""[(path, line)] of the word MEMBER in the code of the indexed files. With OWNER, a bare word counts only in the files that
	define the field; elsewhere it must be written `OWNER.MEMBER`."""
	word = re.compile(r"(?<![\w$])" + re.escape(member) + r"(?![\w$])")
	qualified = re.compile(r"(?<![\w$])" + re.escape(owner) + r"\s*\.\s*" + re.escape(member) + r"(?![\w$])") if owner else None
	homes = {path for path, _ in defined}
	out = []
	for path, in c.execute("select path from files order by path").fetchall():
		source = data_index.read_source(root, path, max_bytes)
		if source is None or member not in source:
			continue
		syntax = getattr(data_index.registry.source(path), "SYNTAX", None)
		for number, line in enumerate((mask(source, syntax) if syntax else source).split("\n"), 1):
			if (path, number) not in defined and word.search(line) and (not qualified or path in homes or qualified.search(line)):
				out.append((path, number))
	return out

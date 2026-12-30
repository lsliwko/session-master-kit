"""Writable file names in the text of an agent brief."""
import os
import re

from smk.session import home

_FILE = re.compile(r"[`\"']([^`\"'\n]+)[`\"']|(?<![\w.~:/\\$}>*-])((?:[A-Za-z]:[\\/]|/|\.[\\/])?[\w.@+-]+(?:[\\/][\w.@+-]+)+|[\w.@+-]*\.\w+)([\\/]?[*?<{\[$]?)")
_CLAUSE = re.compile(r"\n|(?<=[.;])\s+|\s+but\s+|,?\s+(?:and|then)\s+(?=read\b)|,\s+(?=(?:do not|don't|never|must not|only read)\b)", re.I)
_READ_ONLY = re.compile(r"\bread[- ]only\b|\bonly read\b|\b(?:do not|don't|never|must not) (?:change|edit|write|touch|modify)\b", re.I)
_READ = re.compile(r"\W*(?:\d+\W+)?read\b", re.I)
# a verb, not a part of a file name
_CHANGE = re.compile(r"(?:(?<![\w./\\-])|(?<=\bread/))(?:chang|fix|edit|writ|add|append|updat|extend|repair|creat|correct|complet|renam|remov|delet|replac)\w*(?![\w-]*[./\\-]\w)", re.I)


def writable_files(text, root, work, job):
	"""The files that a brief names for a change: absolute paths (also of Windows) and paths from the working folder ROOT, without folders,
	patterns, the job's own work folder and its status file. A clause that says read-only, "do not change" or only "read" gives none;
	one that reads files and then changes others gives the others."""
	found = []
	for clause in _CLAUSE.split(text):
		if _READ_ONLY.search(clause):
			continue
		if _READ.match(clause):
			change = _CHANGE.search(clause)
			if not change:
				continue
			rest = clause[change.start():]
			if _FILE.search(rest) and not re.match(r"\w+\s+(?:it|them)\b", rest):	# "read A and edit B": only B
				clause = rest
		for m in _FILE.finditer(clause):
			path = (m[1] or m[2]).rstrip(".,;:")
			if not path or re.search(r"[*?<>{}\[\]$|]", path) or m[3] and m[3].strip("/\\"):
				continue
			if not os.path.isabs(path):
				path = os.path.normpath(os.path.join(root, path))
				if not home.under(path, root) or not os.path.isfile(path) and not (re.search(r"[/\\]", m[1] or m[2]) and os.path.isdir(os.path.dirname(path))):
					continue	# a word, a command or a path of another folder
			path = os.path.normpath(path)
			if os.path.isdir(os.path.dirname(path)) and not os.path.isdir(path) and not home.under(path, work) and os.path.basename(path) != job + ".md":
				found.append(path)
	return list(dict.fromkeys(found))

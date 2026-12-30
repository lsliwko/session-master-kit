"""`master.py batch fit`: do the finished patches of one project fit together? Each one is tried on the project and, where two
touch the same file, after the other, in temporary copies; the project itself is only read.
"""
import collections
import hashlib
import os
from pathlib import Path
import re

from smk.base.errors import KitError
from smk.copies import patches
from smk.session import home
from smk.session import locking
from smk.upkeep import batch
from smk.upkeep import batch_run

# the name a line defines: Python, JavaScript, Java and its relatives, shell functions, constants
DEFINED = tuple(re.compile(p) for p in (
	r"^\s*(?:async\s+)?(?:def|class|function)\s+(\w+)",
	r"\b(?:class|interface|enum|record|trait|object)\s+([A-Z]\w*)",
	r"^\s*(?:(?:public|private|protected|static|final|abstract|synchronized|default)\s+)+(?:[\w<>\[\],.?]+\s+)+(\w+)\s*\(",
	r"^(\w+)\s*\(\)\s*\{",
	r"^\s*(?:(?:export|public|private|protected|static|final|const)\s+)*(?:[\w<>\[\]]+\s+)?([A-Z][A-Z0-9_]{2,})\s*=(?!=)",
))
COMMENT = ("#", "//", "/*", "*")


def _problems(folder, change):
	"""Apply CHANGE to FOLDER; [] when it went in, else every file that does not fit, with the line."""
	found = batch_run.apply(folder, change)
	if not found or not change["patch"]:
		return found
	each = []
	try:
		for old, new, _mode, hunks in patches._file_patches(Path(change["patch"]).read_bytes()):
			state = patches._read(patches._target_file(Path(folder), old or new))
			try:
				if (state is None) != (old is None) and not (state is None and hunks and not hunks[0][1]):
					raise patches.PatchError("expected %s file" % ("a new" if old is None else "an existing"))
				patches._apply(state[0] if state else b"", hunks)
			except patches.PatchError as ex:
				each.append("%s: %s" % (old or new, ex))
	except (OSError, ValueError):
		pass
	return each or found


def _sequence(source, rels, changes):
	"""Problems of the last of CHANGES after the ones before it went in; None when one of those does not go in."""
	with batch_run.sparse(source, rels) as tmp:
		for change in changes[:-1]:
			if batch_run.apply(tmp, change):
				return None
		return _problems(tmp, changes[-1])


def _texts(source, change):
	"""[(file, lines before, lines after)] of CHANGE: of a patch the lines of its hunks, of a copy the whole files."""
	def lines(data):
		"""The text lines of DATA."""
		return b"".join(data).decode("utf-8", "replace").splitlines()

	if change["patch"]:
		return [(old or new, [x for h in hunks for x in lines(h[1])], [x for h in hunks for x in lines(h[2])])
		        for old, new, _mode, hunks in patches._file_patches(Path(change["patch"]).read_bytes())]
	return [(rel, lines([a]), lines([b])) for rel, (a, b) in batch_run.measure(source, change)[0].items()]


def _defined(lines):
	"""The names that LINES define."""
	return {m.group(1) for line in lines for p in DEFINED for m in [p.search(line)] if m
	        and len(m.group(1)) > 2 and not m.group(1).startswith("__")}


def _symbols(source, change):
	"""({name removed or renamed: file}, {file: added lines without comments}, names defined after) of CHANGE."""
	texts = _texts(source, change)
	whole = {rel: b.decode("utf-8", "replace") for rel, (_a, b) in batch_run.measure(source, change)[0].items()}
	for rel, _old, new in texts:	# a patch that does not fit by itself: the project's file and the patch's lines
		if rel not in whole:
			data = batch_run._read(os.path.join(source, rel)) or b""
			whole[rel] = "\n".join([data.decode("utf-8", "replace")] + new)
	after = set().union(*[_defined(new) for _rel, _old, new in texts])
	removed = {name: rel for rel, old, _new in texts for name in _defined(old) - after - _defined(whole[rel].splitlines())}
	added = {rel: [x for x in (collections.Counter(new) - collections.Counter(old)) if not x.lstrip().startswith(COMMENT)]
	         for rel, old, new in texts}
	return removed, added, after, whole


def _symbol_warnings(source, names, changes):
	"""One line per name that one change removes or renames and another one adds a use of."""
	found = [_symbols(source, c) for c in changes]
	out = []
	for i, (removed, _added, _after, _whole) in enumerate(found):
		for j, (_removed, added, after, whole) in enumerate(found):
			if i == j:
				continue
			for name in sorted(set(removed) - after):
				word = re.compile(r"\b%s\b" % re.escape(name))
				# an equal word of another file is no use of the name: that file defines its own, or never names the defining one
				module = re.compile(r"(?i)\b%s\b" % re.escape(Path(removed[name]).stem))
				users = [rel for rel, lines in sorted(added.items()) if any(word.search(x) for x in lines)
				         and name not in _defined(whole[rel].splitlines()) and (rel == removed[name] or module.search(whole[rel]))]
				if users:
					out.append("warning: %s removes or renames `%s` (%s), %s adds a use of it (%s)"
					           % (names[i], name, removed[name], names[j], ", ".join(users)))
	return out


def report(source, named):
	"""(fits, lines) for NAMED = [(name, change)] against the project folder SOURCE."""
	out, names, changes, rels = [], [], [], []
	for name, change in named:
		try:
			files = set(batch_run.files_of(change, source))
		except Exception as ex:	# an unsafe or broken patch, a copy that is gone
			out.append("%s: not checked: %s" % (name, ex))
			continue
		names.append(name)
		changes.append(change)
		rels.append(files)
	fits, total = not out, len(changes)
	every = sorted(set().union(*rels))
	alone = [_sequence(source, every, [c]) for c in changes]
	before = collections.defaultdict(set)
	for i in range(total):
		for j in range(i + 1, total):
			if not rels[i] & rels[j]:
				continue
			# problems of the second one after the first one; None: the first one does not fit by itself
			ij = _sequence(source, every, [changes[i], changes[j]]) if not alone[i] else None
			ji = _sequence(source, every, [changes[j], changes[i]]) if not alone[j] else None
			for a, b, ab, ba in ((i, j, ij, ji), (j, i, ji, ij)):
				if ab != []:
					continue
				if alone[b]:
					before[b].add(a)
					out.append("%s is made on top of %s: join %s first" % (names[b], names[a], names[a]))
				elif ba:
					before[b].add(a)
					out.append("join %s before %s; the other way round: %s" % (names[a], names[b], "; ".join(ba)))
			if not alone[i] and not alone[j] and ij and ji:
				out.append("conflict between %s and %s: %s" % (names[i], names[j], "; ".join(ij)))
	order, left = [], list(range(total))
	with batch_run.sparse(source, every) as tmp:
		while left:
			# first those whose predecessors are all in
			for k in sorted(left, key=lambda k: (not before[k] <= set(order), k)):
				if not batch_run.apply(tmp, changes[k]):
					order.append(k)
					left.remove(k)
					break
			else:
				break
		for k in left:
			fits = False
			shared = [names[o] for o in order if rels[o] & rels[k]]
			where = "does not join after " + ", ".join(shared) if shared else "does not fit the project"
			out.append("%s %s: %s" % (names[k], where, "; ".join(_problems(tmp, changes[k]))))
	out += _symbol_warnings(source, names, changes)
	if order:
		out.append("join order: " + ", ".join(names[k] for k in order))
	if fits and len(out) <= 1:
		out.insert(0, "the %d patch(es) fit together" % total)
	return fits, out


def _listed(key):
	"""[(job, change)] of the changes of project KEY that are on a batch still open for installation, the oldest batch first."""
	record = batch.read()["batches"]
	found = {c["job"]: c for n in sorted(record, key=int) if record[n]["project"] == key and record[n]["state"] not in ("installed", "closed")
	         for c in record[n]["changes"]}
	return list(found.items())


def cli(key, args):
	"""`batch fit [PATCH...]`: the given patch files, else the listed changes of project KEY; an error when not all of them join."""
	if any(a.startswith("-") for a in args):
		raise KitError(batch.USAGE)
	named = _listed(key)
	if args:
		paths = [os.path.abspath(a) for a in args]
		for path in paths:
			if not os.path.isfile(path):
				raise KitError("batch fit: no such patch: " + path)
		short = [os.path.basename(p) for p in paths]
		named = [(n if short.count(n) == 1 else os.path.join(os.path.basename(os.path.dirname(p)), n), {"job": n, "patch": p})
		         for n, p in zip(short, paths)]
	if not named:
		print("batch fit: no finished change is listed")
		return
	fits, lines = report(batch_run.source_of(key), named)
	print("\n".join(lines))
	if not fits:
		raise KitError("batch fit: not all of them join")


def _digest(path):
	"""Content hash of the patch file PATH; "" for a copy change or a file that cannot be read."""
	data = batch_run._read(path) if path else None
	return "" if data is None else hashlib.sha256(data).hexdigest()


def loop_lines():
	"""Lines of the task loop: the report of each project whose listed patch files changed, when there is something to act on."""
	path = os.path.join(home.STATE, "batch-fit.json")
	keys = {b["project"] for b in batch.read()["batches"].values() if b["state"] not in ("installed", "closed")}
	out = []
	for key in sorted(keys):
		named = _listed(key)
		mark = [[job, c["patch"], _digest(c["patch"])] for job, c in named]
		seen = locking._read_state_json(path, dict)
		if not any(c["patch"] for _job, c in named) or seen.get(key) == mark:
			continue
		seen[key] = mark
		locking._write_state_json(path, seen)	# before the work: a failure is not repeated every round
		try:
			fits, lines = report(batch_run.source_of(key), named)
		except Exception as ex:
			fits, lines = False, ["not checked: %s" % ex]
		if not fits or any(not x.startswith(("join order: ", "the ")) for x in lines):
			out += ["batch fit [%s]: %s" % (key, x) for x in lines]
	return out

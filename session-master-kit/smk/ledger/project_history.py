"""The own copy of its ledger history in every project folder (setting `tooling.project_history`, default off).

The ledger of the home project stays the only truth. After a revision is saved there, its lines are appended to the copies
`<tasks folder>/history/history-0001.jsonl`, `-0002` ... (a new part after 4 MB) of the projects it belongs to. A copy can lag
behind the ledger, never lead it. All copies together are the ledger byte for byte; one copy alone holds every fact of its project.

Lines of a copy, append-only:
- whole: the revision line of the ledger, unchanged, when all its keys belong to the project;
- part: a revision of several projects with only the keys of this one and `"part":[number of all keys, [their positions]]`;
- moved: `{"moved":{"T7":"home"},"n":120,"v":3}`: the entry belongs to that project since revision 120 or earlier.
Several lines may have the same number: what a copy holds is counted by (number, key), so an entry that moves to a project
brings its whole earlier history. The former project keeps its lines.

`<database of the ledger>.copies.json` in the state folder is the mark: the last copied revision and the stat of every part. When
it fits, a write only appends. When it does not (a crash between ledger and copies, a changed file, another folder) or an entry
moved, all copies are compared with the ledger and missing lines are added again. A line cut off at the end of a part is dropped
first. A line that differs from the ledger, a revision the ledger does not know or an entry that never belonged to the project
freezes that copy: it is reported and nothing is written to it until the file changes. A missing project folder is never created.
All of this runs under the ledger lock, and a problem with a copy never fails the write that was already saved."""
from collections import defaultdict
from contextlib import closing
import json
import os
import re
import sqlite3
import stat
import sys
import time

from smk.base.errors import KitError
from smk.base import platform_compat as PC
from smk.ledger import database, host, places, revisions, store
from smk.ledger.project_lines import BY_TASKS, _alone, _cut, _facts, _filled, _next_ids, _note_moved, _root, _row, _rows, _together, owners
from smk.project import folders

FOLDER = folders.HISTORY
PART = re.compile(r"history-(\d{4,})\.jsonl", re.IGNORECASE)	# some file systems ignore letter case: a renamed part stays the same part
PART_BYTES = 4 * 1024 * 1024
ATTRIBUTES = b"*.jsonl -text merge=union\n"	# git: no line-end changes, a merge keeps the lines of both sides
RETRY_SECONDS = 60	# after a failed write, until the next write tries that copy again
START = b'{"v":2,"n":'
MOVED = b'{"moved":{'
CHANGED = "changed"	# in the place of the files of a copy in the mark: it fits nothing, so the next write compares


class Frozen(Exception):
	"""A copy holds something the ledger does not explain; the text names the place."""


class Copy:
	"""The history files of one project."""

	def __init__(self, key, root, folder, problem=""):
		"""KEY = the project, ROOT = its folder, FOLDER = that of the copy, PROBLEM = why the setting gives no usable folder."""
		self.key, self.root, self.folder, self.problem = key, root, folder, problem

	def parts(self):
		"""The paths of the parts in order."""
		try:
			found = [(int(m[1]), name) for name in os.listdir(self.folder) if (m := PART.fullmatch(name))]
		except FileNotFoundError:
			return []
		return [os.path.join(self.folder, name) for _, name in sorted(found)]

	def files(self):
		"""{part or .gitattributes: stat}, to see any change from outside; None without the project folder or a readable place in it."""
		if self.problem or not os.path.isdir(self.root):
			return None
		try:
			paths, attributes = self.parts(), os.path.join(self.folder, ".gitattributes")
			stats = [(os.path.basename(path), os.lstat(path)) for path in paths + [attributes] * os.path.lexists(attributes)]
		except OSError:
			return None
		return {name: [st.st_size, st.st_mtime_ns, st.st_ino] for name, st in stats}

	def read(self):
		"""[(path, bytes)] of the parts."""
		out = []
		for path in self.parts():
			if os.path.islink(path) or not os.path.isfile(path):
				raise Frozen("%s is no regular file" % path)
			out.append((path, PC.state_files()._read_bytes(path)))
		return out

	def unprotected(self):
		"""What the `.gitattributes` beside the parts lacks: all of it or the rest of one that is empty or cut off. b"" when it is whole;
		any other content is the user's own and stays."""
		path = os.path.join(self.folder, ".gitattributes")
		try:
			content = PC.state_files()._read_bytes(path) if stat.S_ISREG(os.lstat(path).st_mode) else ATTRIBUTES
		except FileNotFoundError:
			return ATTRIBUTES
		except OSError:
			return b""
		return ATTRIBUTES[len(content):] if ATTRIBUTES.startswith(content) else b""

	def append(self, lines):
		"""Add LINES (without line ends) to the last part, or to new ones when it is full. A copy with parts also gets its `.gitattributes`
		back, without lines too. Returns {name of a file: added bytes}."""
		parts, new = self.parts(), defaultdict(list)	# name of a file -> the pieces it gets
		if not parts:
			if not lines:
				return {}
			os.makedirs(self.folder, exist_ok=True)
		if self.unprotected():
			new[".gitattributes"].append(self.unprotected())
		name = os.path.basename(parts[-1]) if parts else "history-0001.jsonl"
		size = os.path.getsize(parts[-1]) if parts else 0
		for line in lines:
			if size >= PART_BYTES:
				name, size = "history-%04d.jsonl" % (int(PART.fullmatch(name)[1]) + 1), 0
			new[name] += line, b"\n"
			size += len(line) + 1
		for name, pieces in new.items():
			with open(os.path.join(self.folder, name), "ab") as f:
				f.write(b"".join(pieces))
		return {name: sum(map(len, pieces)) for name, pieces in new.items()}


def _copies():
	"""{project: Copy} of the home and all registered projects with a folder."""
	record = host.up("PROJECT_RECORD")
	registry = record.registry
	out = {}
	for key in registry.rows if registry else ("home",):
		root = registry.folder(key) if registry else record.path
		try:
			tasks = os.path.relpath(folders.folder(key, "tasks", record), root)
			out[key] = Copy(key, root, folders.place_below(root, os.path.join(tasks, FOLDER), "the history of " + key))
		except ValueError as ex:
			out[key] = Copy(key, root, None, str(ex))
	return out


class _Ledger:
	"""The lines of the home ledger, the keys of every revision, the present owners and the former ones."""

	def __init__(self, path, lines=None):
		"""Read the text ledger PATH; every sealed segment is verified. LINES are those of a ledger that is no file yet."""
		self.lines = lines or [raw[:-1] for _, raw in database._file_events(path)[0]]
		self.number = {line: n for n, line in enumerate(self.lines, 1)}
		self.keys, self.values = [], {}
		self.until = {}	# (entry or run, project) -> the last revision at which it belonged to that project
		now, runs = {None: {"home"}}, defaultdict(set)	# entry or run -> its projects; task -> the runs that ever named it
		for n, line in enumerate(self.lines, 1):
			put = json.loads(line)["put"]
			self.keys.append(set(put))
			changed = {root for key in put if (root := _root(key)) == key or root not in now}
			self.values.update((key, put[key]) for key in changed if key in put)
			for run in changed:
				for task in self.values.get(run, {}).get("tasks") or [] if run.startswith(BY_TASKS) else []:
					runs["T%s" % task].add(run)
			for root in changed.union(*(runs[root] for root in changed if root in runs)):
				before, now[root] = now.get(root, set()), owners(root, self.values)
				self.until.update(((root, project), n - 1) for project in before - now[root])
		self.until.update(((root, project), len(self.lines)) for root, projects in now.items() for project in projects)
		self.needs = defaultdict(dict)	# project -> {number: its keys}
		for n, keys in enumerate(self.keys, 1):
			for key in keys:
				for project in now[_root(key)]:
					self.needs[project].setdefault(n, set()).add(key)

	def foreign(self, project, n, keys):
		"""The first of the KEYS of revision N that belonged to other projects only, from that revision to now; None when there is none."""
		return min((key for key in keys if self.until.get((_root(key), project), 0) < n), default=None)

	def is_start(self, tail):
		"""True when TAIL, a last line without a line end, is the beginning of a line this module writes: nothing else gets lost with it."""
		marker = re.fullmatch(rb'\{"moved":\{[^{}]*\},"n":\d+(,.*)', tail)
		if marker and b',"v":3}'.startswith(marker[1]):
			return True
		if re.fullmatch(rb'\{"moved":\{[^{}]*(\}(,("(n("(:\d*\}?)?)?)?)?)?)?', tail) or MOVED.startswith(tail):
			return True
		prefix = START.replace(b":2,", b":3,") if tail.startswith(b'{"v":3') else START
		number = re.match(re.escape(prefix) + rb"(\d+),", tail)
		if not number:
			return prefix.startswith(tail) or bool(re.fullmatch(re.escape(prefix) + rb"\d+", tail))
		if not 1 <= int(number[1]) <= len(self.lines):
			return False
		line = self.lines[int(number[1]) - 1]
		head = line[:line.index(b'"put":{') + 7]
		return line.startswith(tail) or len(self.keys[int(number[1]) - 1]) > 1 and tail.startswith(head)


def _held(data, ledger, project):
	"""What the parts DATA of the copy of PROJECT hold: ({number: keys}, {entry: project of its last "moved" line}, [(path, size without
	a cut-off last line)]). Frozen when a line is not one of LEDGER or never belonged to PROJECT."""
	have, moved, tails, end = defaultdict(set), {}, [], len(ledger.lines)
	for path, content in data:
		whole = content.rfind(b"\n") + 1
		lines = content[:whole].split(b"\n")[:-1]
		ended = len(lines)
		if whole < len(content):
			tail = content[whole:]
			if revisions._complete(tail):	# a whole revision without its line end: checked like every line, then written again
				lines.append(tail)
			elif not ledger.is_start(tail):
				raise Frozen("the last line of %s is not from the ledger" % path)
			tails.append((path, whole))
		for i, line in enumerate(lines, 1):
			n = ledger.number.get(line)
			row = None if n else _row(line)
			if n:
				keys = ledger.keys[n - 1]
			elif row is None:
				raise Frozen("line %d of %s is not from the ledger" % (i, path))
			elif row["n"] > end:
				raise Frozen("line %d of %s has revision %d, but the ledger ends at %d" % (i, path, row["n"], end))
			elif "moved" in row:
				n, keys = 1, set(row["moved"])
			elif line == _cut(ledger.lines[row["n"] - 1], row["put"]):
				n, keys = row["n"], set(row["put"])
			else:
				raise Frozen("line %d of %s differs from revision %d of the ledger" % (i, path, row["n"]))
			strange = ledger.foreign(project, n, keys)
			if strange:
				raise Frozen("line %d of %s has %s, which never belonged to this project in the ledger" % (i, path, strange))
			if i > ended:
				continue	# the line without an end is cut off the copy, so the copy does not hold it
			if row and "moved" in row:
				_note_moved(moved, row)
			else:
				have[n] |= keys
	return have, {ref: project for ref, (_, project) in moved.items()}, tails


def _missing(copy, held, ledger):
	"""The lines COPY lacks: (number, key) pairs of its project, and a "moved" line for entries that belong elsewhere now or came back."""
	have, moved, _ = held
	out = [_cut(ledger.lines[n - 1], keys - have.get(n, set())) for n, keys in ledger.needs[copy.key].items() if keys - have.get(n, set())]
	refs = {root for keys in have.values() for key in keys if (root := _root(key)) and not root.startswith(BY_TASKS)} | set(moved)
	change = {}
	for ref in sorted(refs):
		now = next(iter(owners(ref, ledger.values)))
		if now != moved.get(ref, copy.key):
			change[ref] = now
	if change:
		out.append(revisions.encode(dict(moved=change, n=len(ledger.lines), v=3))[:-1])
	return out


def _mark_path(db):
	"""The mark belongs to one ledger database."""
	return os.path.splitext(db)[0] + ".copies.json"


def _read_mark(db):
	"""The mark {n, copies: {project: {files, problem, tried}}, unregistered}; {} when there is none."""
	mark = PC.state_files().read_json(_mark_path(db), {}, dict)
	copies = mark.get("copies")
	good = isinstance(copies, dict) and isinstance(mark.get("unregistered"), list) and all(
		isinstance(entry, dict) and {"files", "problem"} <= set(entry) for entry in copies.values())
	return mark if good else {}


def _write_mark(db, mark):
	"""Replace the mark. It is not flushed to the disk: an old one only causes a comparison."""
	PC.state_files().write_file(_mark_path(db), json.dumps(mark), fsync=False)


def _fits(mark, n, copies):
	"""True when the copies are as the mark left them after revision N, so that a line can be appended without reading them."""
	if mark.get("n") != n or set(mark["copies"]) != set(copies):
		return False
	for key, copy in copies.items():
		entry = mark["copies"][key]
		if entry["files"] != copy.files():
			return False
		if entry.get("tried") and abs(time.time() - entry["tried"]) >= RETRY_SECONDS:
			return False
	return True


def _warn(key, problem):
	"""One line on stderr when a problem is new."""
	print("Project copies: %s: %s" % (key, problem), file=sys.stderr)


def _write(copy, lines, files, tails=()):
	"""Drop the cut-off TAILS [(path, size)], append LINES and return the entry of the mark. A failed write is the problem of this copy only.
	FILES is the state in which the content of the copy was known. When another program changes a file from then until the end of the
	write (a checkout puts an older one back), the mark fits nothing: lines may be lost, and the next write compares."""
	changed = {"files": CHANGED, "problem": "was changed by another program during the write; the next write compares it with the ledger"}
	if files is None or copy.files() != files:
		return changed
	sizes = {name: st[0] for name, st in files.items()}
	try:
		for path, size in tails:
			os.truncate(path, size)
			sizes[os.path.basename(path)] = size
		for name, count in copy.append(lines).items():
			sizes[name] = sizes.get(name, 0) + count
	except OSError as ex:
		return {"problem": "could not be written (%s); it is caught up later" % ex, "tried": time.time(), "files": copy.files()}
	after = copy.files() or {}
	same = {name: st[0] for name, st in after.items()} == sizes and all(after[name][2] == st[2] for name, st in files.items())
	return {"problem": "", "files": after} if same else changed


def _compare_one(copy, ledger, apply=True):
	"""Compare COPY with LEDGER; with APPLY add what is missing. Returns (number of missing or added lines, entry of the mark)."""
	entry = {"problem": copy.problem, "files": copy.files()}
	if copy.problem:
		return 0, entry
	if not os.path.isdir(copy.root):
		return 0, dict(entry, problem="the project folder %s is missing; its copy is caught up when it is back" % copy.root)
	try:
		held = _held(copy.read(), ledger, copy.key)
	except Frozen as ex:
		return 0, dict(entry, problem="%s; nothing is written to this copy until the file is corrected" % ex)
	except OSError as ex:
		return 0, dict(entry, problem="could not be read (%s); it is caught up later" % ex, tried=time.time())
	lines = _missing(copy, held, ledger)
	if apply and (lines or held[2] or copy.unprotected()):
		entry = _write(copy, lines, entry["files"], held[2])
	return 0 if entry["problem"] else len(lines), entry


def compare(path, db, copies=None):
	"""Under the ledger lock: compare every copy with the ledger PATH, add what is missing and renew the mark. Returns {project: added lines}."""
	copies = copies or _copies()
	ledger, old = _Ledger(path), _read_mark(db).get("copies", {})
	added, entries = {}, {}
	for key, copy in copies.items():
		added[key], entries[key] = _compare_one(copy, ledger)
		if entries[key]["problem"] and entries[key]["problem"] != old.get(key, {}).get("problem"):
			_warn(key, entries[key]["problem"])
	_write_mark(db, dict(n=len(ledger.lines), copies=entries, unregistered=sorted(set(ledger.needs) - set(copies))))
	return added


def _before(db, put):
	"""The entries and runs that own the keys PUT, the runs that already name a new task of PUT, and the tasks of all these runs, as the
	database DB holds them before the write; {} for a new entry or run with facts saved before it, which were the home's. None when it
	cannot tell: it is unreadable or at another revision than the mark (a writer stopped between the text ledger and the database), so
	it may name a former owner."""
	try:
		with closing(database._connect(db, readonly=True)) as con:
			if database._top(con) != _read_mark(db).get("n"):
				return None
			def read(keys):
				"""The stored values of KEYS."""
				found = ((key, con.execute("SELECT value FROM vals WHERE key=?", (key,)).fetchone()) for key in keys)
				return {key: json.loads(hit[0]) for key, hit in found if hit}
			old = read({root for key in put if (root := _root(key))})
			new = {key for key in put if re.fullmatch(r"T\d+", key) and key not in old and owners(key, put) != {"home"}}
			for key, text in con.execute("SELECT key, value FROM vals WHERE key > 'R:' AND key < 'R;' OR key > 'V:' AND key < 'V;'") if new else ():
				if _root(key) == key and any("T%s" % n in new for n in json.loads(text).get("tasks") or []):
					old[key] = json.loads(text)
			runs = [value for rows in (old, put) for key, value in rows.items() if key.startswith(BY_TASKS) and _root(key) == key]
			old.update(read({"T%s" % n for run in runs for n in run.get("tasks") or []} - set(old)))
			early = "SELECT 1 FROM vals WHERE key > ? || '/' AND key < ? || '0' OR key = 'archive/' || ?"	# T7/..., '0' follows '/'
			old.update((key, {}) for key in put if _root(key) == key and key not in old and con.execute(early, (key,) * 3).fetchone())
			return old
	except (sqlite3.Error, ValueError):
		return None


def _add(path, db, row, before):
	"""Append the saved revision ROW to the copies of its projects, or compare all of them when the mark does not fit or an entry or run
	of BEFORE belongs elsewhere now."""
	copies, mark, put = _copies(), _read_mark(db), row["put"]
	values = dict(before or {}, **{key: value for key, value in put.items() if _root(key) == key})
	if (before is None or not _fits(mark, row["n"] - 1, copies)
	        or any(owners(key, before) != owners(key, values) for key in before)):
		compare(path, db, copies)
		return
	shares = defaultdict(set)
	for key in put:
		for project in owners(key, values):
			shares[project].add(key)
	line = revisions.encode(row)[:-1]
	for project, keys in shares.items():
		if project not in copies:
			mark["unregistered"] = sorted({project, *mark["unregistered"]})
		elif not mark["copies"][project]["problem"]:
			entry = mark["copies"][project] = _write(copies[project], [_cut(line, keys)], mark["copies"][project]["files"])
			if entry["problem"]:
				_warn(project, entry["problem"])
	mark["n"] = row["n"]
	_write_mark(db, mark)


def save(path, db, put, publish):
	"""Save a revision with the keys PUT through PUBLISH(), then add it to the copies. What goes wrong there never fails the saved write."""
	before = _before(db, put)
	row = publish()
	try:
		_add(os.path.abspath(path), db, row, before)
	except Exception as ex:
		_warn("all", "not written (%s: %s); the next write compares them with the ledger" % (type(ex).__name__, ex))
	return row


def state():
	"""The lines for `status-all`, from the mark alone: nothing when every copy is written."""
	mark = _read_mark(store._database_for(os.path.abspath(places.ledger_path())))
	if not mark:
		return ["PROJECT COPIES: not written yet -> master.py ledger-copies"]
	return ["PROJECT COPIES: %s: %s" % (key, entry["problem"]) for key, entry in mark["copies"].items() if entry.get("problem")] + [
		"PROJECT COPIES: %s: not a registered project; its history is only in the ledger" % key for key in mark.get("unregistered", ())]


def refresh():
	"""Compare all copies with the ledger now. Returns ({project: added lines}, lines of the problems)."""
	path = os.path.abspath(places.ledger_path())
	try:
		store.kit_checkout_guard(path)
		added = store._with_ledger_lock(lambda: compare(path, store._database_for(path)))
	except (KitError, OSError) as ex:
		return {}, ["PROJECT COPIES: not compared (%s)" % ex]
	return added, state()


def check(guarded=False):
	"""Read-only proof of the copies. Returns (lines, True when every copy is complete, all together are the ledger and each alone has
	the same facts)."""
	path = os.path.abspath(places.ledger_path())
	def read():
		"""The ledger and all copies at one moment."""
		ledger, found = _Ledger(path), {}
		for key, copy in _copies().items():
			missing, entry = _compare_one(copy, ledger, apply=False)
			data = [] if entry["problem"] else copy.read()
			bare = data and not missing and copy.unprotected()
			found[key] = missing, entry["problem"] or (bare and "its .gitattributes is missing or cut off"), data
		return ledger, found
	ledger, found = read() if guarded else store._with_ledger_lock(read)
	out, good, rows, home = [], True, {}, revisions.replay(ledger.lines)
	for key, (missing, problem, data) in found.items():
		rows[key] = _rows(data, out)
		numbers = len({row["n"] for _, _, row in rows[key] if "put" in row})
		out.append("%s: %d revisions, %s" % (key, numbers, problem or ("%d lines behind the ledger" % missing if missing else "complete")))
		good &= not (problem or missing)
	for key in sorted(set(ledger.needs) - set(found)):
		out.append("%s: not a registered project; %d revisions are only in the ledger" % (key, len(ledger.needs[key])))
	whole, _ = _together(row for lines in rows.values() for row in lines)
	differs = [n for n, line in enumerate(ledger.lines, 1) if whole.get(n) != line]
	out.append("all copies together: " + ("%d of %d revisions differ from the ledger, the first is %d" % (len(differs), len(ledger.lines), differs[0])
	                                      if differs else "the same as the ledger, byte for byte (%d revisions)" % len(ledger.lines)))
	for key in found:
		if found[key][1]:
			continue
		same = _facts(revisions.replay(_filled(_alone(rows[key]), len(ledger.lines))), key) == _facts(home, key)
		out.append("%s alone: %s" % (key, "the same facts as the ledger" if same else "NOT the same facts as the ledger"))
		good &= same
	return out, good and not differs


def restore(out, only=None):
	"""Write a new ledger file OUT from the copies of all projects, or with ONLY from that of one project. It needs no ledger. Returns
	the lines of the report."""
	copies, rows, report = _copies(), {}, []
	if only is not None and only not in copies:
		raise KitError("unknown project: %s; known: %s" % (only, ", ".join(copies)))
	if not out or os.path.lexists(out):
		raise KitError("%s; name a new file" % (out + " exists" if out else "The name of the restored ledger is empty"))
	def read():
		"""The parts of every copy at one moment."""
		return {key: [] if copy.problem else copy.read() for key, copy in copies.items()}
	try:
		data = store._with_ledger_lock(read) if os.path.exists(places.ledger_path()) else read()
	except (Frozen, OSError) as ex:
		raise KitError("A copy could not be read: %s" % ex) from ex
	for key, copy in copies.items():
		rows[key] = _rows(data[key], report)
		if not rows[key]:
			report.append("WARNING: no copy of %s was found (%s); what only it knows is missing" % (key, copy.problem or copy.folder))
	every = [row for lines in rows.values() for row in lines]
	selected = rows[only] if only else every
	whole, partly = _together(selected)
	if not whole:
		raise KitError("There is no copy to restore from")
	if partly:
		if not only and any(json.loads(whole[n]).get("v") == 3 for n in partly):
			raise KitError("Incomplete version 3 revisions. Restore all participating project copies together.")
		report.append("WARNING: %d revisions are only partly known, the first is %d" % (len(partly), partly[0]))
	have = _alone(rows[only]) if only else {n: json.loads(line) for n, line in whole.items()}
	# A move records a revision number even when the destination copy with its put is missing.
	end = max(row["n"] for _, _, row in selected)
	lines = _filled(have, end)
	if only or partly and len(have) == end:
		from smk.ledger.project_lines import restore_time
		put = {"next/" + kind: dict(schema=1, next=n) for kind, n in _next_ids(every).items()}
		if partly:
			put["gap"] = dict(schema=1, n=partly[0])
		lines.append(dict(v=3, n=len(lines) + 1, by="restore", project="home", ts=restore_time(lines[-1]["ts"]), op="restore", put=put))
	state = revisions.replay(lines)
	raw = [whole[row["n"]] + b"\n" if row["n"] in whole and json.loads(whole[row["n"]]) == row else revisions.encode(row) for row in lines]
	staged = "%s.new-%d" % (out, os.getpid())
	PC.state_files().write_file(staged, b"".join(raw))
	try:
		if not PC.move_exclusive(staged, out):
			raise KitError("%s exists; name a new file" % out)
	finally:
		if os.path.lexists(staged):
			os.remove(staged)
	# Compare copies with the reconstructed history, excluding the synthetic tail and watermark.
	ledger = _Ledger(out, [line[:-1] for line in raw[:max(have)]])
	for key, copy in copies.items():
		try:
			_held(data[key], ledger, key)
		except Frozen as ex:
			report.append("WARNING: the copy of %s does not fit the new ledger (%s): before you use the ledger, move %s away" % (key, ex, copy.folder))
	gaps = end - len(have)
	return report + ["%s: %d revisions%s; the next numbers are %s" % (
		out, len(lines), ", %d of them empty placeholders" % gaps if gaps else "", ", ".join(kind + str(n) for kind, n in state.next_ids.items()))]


def ledger_copies(check_only=False, out=None, only=None):
	"""The command `ledger-copies`: print the report and return the exit code. Without an option it also writes the lists of every project."""
	if out is not None:
		print("\n".join(restore(out, only)))
		return 0
	if check_only:
		lines, good = check()
		print("\n".join(lines))
		return 0 if good else 1
	path = places.ledger_path()
	if not store._copies_on(path):
		raise KitError("The project copies are off: set tooling.project_history to true%s." % (
			" (MASTER_LEDGER_FILE names another ledger)" if os.environ.get("MASTER_LEDGER_FILE") else ""))
	places.ledger_mode()
	store.master_only_write("the project copies of the ledger")
	added, problems = refresh()
	from smk.ledger import views	# it reads the ledger through this module
	if added and all(map(views._own_lists, "tq")) and not views._write_views(("t", "q")):
		problems.append("PROJECT LISTS: not complete, see the warnings")
	print("\n".join(["%s: %d lines added" % row for row in added.items()] + problems))
	return 1 if problems else 0

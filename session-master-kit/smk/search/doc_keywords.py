"""The `Keywords:` line of the documents below docs/: `doc-search.py keywords`, the task loop's check and the after-edit reminder.

In a .md file the line stands directly under the first heading (after front matter where there is some), in a .txt file it is
the first or second line: `Keywords: a, b, c`. Only the first lines of a document are read. Setting (home config):
"doc_keywords": {"check": true, "interval_hours": 24, "remind": true, "exclude": [patterns, relative to the docs folder;
replaces EXCLUDE]}."""
import contextlib
import errno
import fnmatch
import io
import os
import re
import stat
import sys
import time

from smk.base import bounds
from smk.base import platform_compat as PC

HEAD_LINES = 60
HEAD_BYTES = 1 << 16	# no more of a document is read
KINDS = (".md", ".txt")
EXCLUDE = ("agent-status/*", "briefs/*", "tasks/*", "open-tasks.md", "open-questions.md", "handovers/*", "decisions/*",
           "task-outcomes/*", "archive/*", "archives/*", "*.history/*", "records/*")
LEAST, MOST = 3, 15
STATE_FILE = "doc-keywords.json"
DIRTY = "doc-keywords.dirty"
NAMED = 25	# documents named in a task
SHORT = 8	# documents named in one reminder
DAY = 86400
USAGE = "usage: doc-search.py keywords [--check] [--changed] [--project KEY|all] [PATH...]\n"
HINT = "add `Keywords: a, b, c` (5 to 10 terms the title does not say) directly under the title"


def settings(record):
	"""The setting "doc_keywords" with its defaults; a wrong value keeps the default."""
	raw = record.config.get("doc_keywords")
	raw = raw if isinstance(raw, dict) else {}
	hours, exclude = raw.get("interval_hours"), raw.get("exclude")
	return {"check": raw.get("check") is not False, "remind": raw.get("remind") is not False,
	        "interval_hours": hours if isinstance(hours, (int, float)) and not isinstance(hours, bool) and hours > 0 else 24,
	        "exclude": tuple(x for x in exclude if isinstance(x, str)) if isinstance(exclude, list) else EXCLUDE}


def problem(path):
	"""(line number, text) of what is wrong with the Keywords line of the document PATH, else None. OSError when unreadable."""
	if not stat.S_ISREG(os.stat(path).st_mode):	# opening a pipe would wait for its writer
		raise OSError(errno.EINVAL, "not a regular file", path)
	with open(path, "rb") as stream:
		head = io.TextIOWrapper(io.BytesIO(stream.read(HEAD_BYTES)), encoding="utf-8-sig", errors="replace")
	lines = [line.strip() for _, line in zip(range(HEAD_LINES), head)]
	if path.lower().endswith(".txt"):
		at = next((i for i, line in enumerate(lines[:2]) if line.lower().startswith("keywords:")), None)
		return (1, "no Keywords line in the first two lines") if at is None else _terms(at + 1, lines[at])
	start = 0
	if lines and lines[0] == "---" and "---" in lines[1:]:
		start = lines.index("---", 1) + 1
	title, fence = None, ""
	for i in range(start, len(lines)):
		mark = re.match(r"`{3,}|~{3,}", lines[i])
		if mark and (not fence or mark[0].startswith(fence)):	# a longer fence contains a shorter one
			fence = "" if fence else mark[0]
		elif not fence and (re.match(r"#{1,6}\s", lines[i]) or (i > start and lines[i - 1] and re.fullmatch(r"=+", lines[i]))):
			title = i
			break
	if title is None:
		return 1, "no Keywords line (and no title to put it under)"
	number, line = next(((i + 1, lines[i]) for i in range(title + 1, len(lines)) if lines[i]), (title + 1, ""))
	if not line.lower().startswith("keywords:"):
		return title + 1, "no Keywords line under the title"
	return _terms(number, line)


def _terms(number, line):
	"""The fault of the Keywords line LINE (line NUMBER), or None."""
	terms = [t for t in line.split(":", 1)[1].split(",") if t.strip()]
	if not terms:
		return number, "empty Keywords line"
	if not LEAST <= len(terms) <= MOST:
		return number, "Keywords line has %d term%s; write 5 to 10" % (len(terms), "" if len(terms) == 1 else "s")
	return None


def ide_hint(folder, kit_folder):
	"""The installer's line about the editor tasks, or None. tasks.json is never written."""
	path = os.path.join(folder, ".vscode", "tasks.json")
	try:
		with open(path, encoding="utf-8", errors="replace") as stream:
			if "keywords" in stream.read().lower():
				return None
		action = "add the entries of its \"tasks\" list to"
	except FileNotFoundError:
		if not os.path.isdir(os.path.dirname(path)):
			return None
		action = "copy it to"
	except OSError:
		return None
	return "editor tasks for the Keywords check: %s/templates/ide/vscode-tasks.json; %s .vscode/tasks.json" % (kit_folder, action)


def projects(record):
	"""{key: (project folder, docs folder)} of the home and every registered project."""
	registry = record.registry
	found = {"home": (record.path, os.path.join(record.path, "docs"))}
	for key in (registry.rows if registry else ()):
		if key != "home":
			try:
				found[key] = (registry.rows[key]["folder"], registry.place(key, "docs"))
			except (KeyError, ValueError):
				continue	# a wrong setting is named by `master.py projects`
	return {key: (os.path.realpath(root), os.path.realpath(docs)) for key, (root, docs) in found.items()}


def _below(path, folder):
	"""PATH relative to FOLDER with forward slashes, or None when it is not inside."""
	try:
		rel = os.path.relpath(path, folder)
	except ValueError:	# another drive
		return None
	return None if rel == ".." or rel.startswith(".." + os.sep) else rel.replace(os.sep, "/")


def excluded(rel, patterns):
	"""True when REL (relative to the docs folder) is one of the documents left out."""
	return any(fnmatch.fnmatchcase("/" + rel, "*/" + p) for p in patterns)


def documents(folder, docs, patterns):
	"""The .md and .txt files below FOLDER (inside or equal to the docs folder DOCS) that need the line, sorted."""
	found, inside = [], os.path.realpath(docs)
	for base, dirs, files in os.walk(folder):
		dirs[:] = [d for d in dirs if not d.startswith(".")]
		for name in files:
			path = os.path.join(base, name)
			rel = _below(path, docs)
			if (name.lower().endswith(KINDS) and not (rel is not None and excluded(rel, patterns)) and os.path.isfile(path)
			    and _below(os.path.realpath(path), inside) is not None):
				found.append(path)
	return sorted(found)


def _stamp(path):
	"""[mtime_ns, size] of PATH."""
	found = os.stat(path)
	return [found.st_mtime_ns, found.st_size]


def _known(state, key, root):
	"""The records of the last check of project KEY in folder ROOT, or None when there was none."""
	stored = PC.state_files().read_json(os.path.join(state, STATE_FILE), default={}, kind=dict)
	entry = (stored.get("projects") or {}).get(key)
	return entry.get("files") if isinstance(entry, dict) and entry.get("root") == root else None


def _look(path, rel, known):
	"""(stamp, changed since the last check, [line, text] or None) of the document; an unchanged one is not read."""
	stamp = _stamp(path)
	old = (known or {}).get(rel)
	if old and old[0] == stamp:
		return stamp, False, old[1]
	found = problem(path)
	return stamp, True, list(found) if found else None


def cli(args, record, state):
	"""`doc-search.py keywords`; returns the exit code: 1 with --check when a document is listed, 2 for wrong arguments."""
	check = changed = False
	key, paths = None, []
	rest = list(args)
	while rest:
		arg = rest.pop(0)
		if arg == "--check":
			check = True
		elif arg == "--changed":
			changed = True
		elif arg == "--project" and rest:
			key = rest.pop(0)
		elif arg.startswith("-"):
			sys.stderr.write(USAGE)
			return 0 if arg in ("-h", "--help") else 2
		else:
			paths.append(arg)
	all_rows = projects(record)
	if key not in (None, "all") and key not in all_rows:
		sys.stderr.write("unknown project: %s; known: %s\n" % (key, ", ".join(all_rows)))
		return 2
	patterns = settings(record)["exclude"]
	work = []	# (project key or None, project folder, document)
	for given in paths:
		path = os.path.realpath(given)
		if not os.path.exists(path):
			sys.stderr.write("no such file: %s\n" % given)
			return 2
		# the project with the deepest folder owns the file: a project may lie inside another
		owner = max((k for k, (root, _) in all_rows.items() if _below(path, root) is not None),
		            key=lambda k: len(all_rows[k][0]), default=None)
		root, docs = all_rows[owner] if owner else (os.getcwd(), path)
		if os.path.isdir(path):
			work += [(owner, root, p) for p in documents(path, docs, patterns)]
		elif path.lower().endswith(KINDS):
			rel = _below(path, docs) if owner else None
			if rel is None or rel == "." or not excluded(rel, patterns):
				work.append((owner, root, path))
	if not paths:
		current = record.registry.current() if record.registry else "home"
		for k in (all_rows if key == "all" else [key or current]):
			root, docs = all_rows[k]
			work += [(k, root, p) for p in documents(docs, docs, patterns)]
	here = os.path.realpath(os.getcwd())
	known, listed, since = {}, 0, time.time_ns() - DAY * 10 ** 9
	for owner, root, path in work:
		if owner not in known:
			known[owner] = _known(state, owner, root) if owner else None
		rel = _below(path, root) or path
		try:
			stamp, differs, found = _look(path, rel, known[owner])
		except OSError as ex:
			sys.stderr.write("cannot read %s: %s\n" % (path, ex.strerror))
			continue
		if not found or (changed and not (stamp[0] > since or (differs and known[owner] is not None))):
			continue
		listed += 1
		print("%s:%d: warning: %s" % (rel if root == here else PC.posix_path(path), found[0], found[1]))
	sys.stderr.write("keywords: %d of %d documents listed%s\n" % (listed, len(work), "; " + HINT if listed else ""))
	return 1 if check and listed else 0


def _task(led, key, name, bad, stale=False):
	"""Open, refresh or close the one task of project KEY for the documents BAD [(rel, [line, text])] -> its number or None.
	STALE: other documents than the task text names."""
	source = "keywords:" + key
	number = next((led.t_num(e) for e in led.t_load()[1] if led.q_field(e, "Source") == source), None)
	with contextlib.redirect_stdout(io.StringIO()):
		if not bad:
			if number is not None:
				led.t_done(number, "every document of docs/ has its Keywords line")
			return None
		title = "Keywords lines: %d document%s" % (len(bad), "" if len(bad) == 1 else "s")
		text = ("%s. Then check: doc-search.py keywords --check --project %s. Documents: %s%s" % (
			HINT[0].upper() + HINT[1:], key, "; ".join(rel for rel, _ in bad[:NAMED]),
			" (and %d more)" % (len(bad) - NAMED) if len(bad) > NAMED else ""))[:bounds.TEXT_MAX]
		if number is None:
			return led.t_add(text, title, source, project=name)
		block = next(e for e in led.t_load()[1] if led.t_num(e) == number)
		if stale or led.q_title(block) != title:
			try:
				led.item_event("t", number, "set", {"title": title, "text": text})
			except (Exception, SystemExit):
				pass	# a started task keeps its text
	return number


def loop_step(record, state, led, post, now=None):
	"""The task loop's check: once per interval, and in the next round after a document was edited. Each project with documents
	without a good line has one task in the ledger LED and gets one reminder (POST(text, key)) a day, at once for a new or changed
	document that was not named yet; the task is closed when none is left."""
	conf = settings(record)
	if not conf["check"]:
		return
	now = time.time() if now is None else now
	sf = PC.state_files()
	record_path, flag = os.path.join(state, STATE_FILE), os.path.join(state, DIRTY)
	stored = sf.read_json(record_path, default={}, kind=dict)
	last = stored.get("time")
	if not os.path.exists(flag) and isinstance(last, (int, float)) and 0 <= now - last < conf["interval_hours"] * 3600:
		return
	try:
		os.unlink(flag)
	except OSError:
		pass
	out = {}
	for key, (root, docs) in projects(record).items():
		entry = (stored.get("projects") or {}).get(key)
		entry = entry if isinstance(entry, dict) and entry.get("root") == root else {}
		known = entry.get("files")
		if not os.path.isdir(docs):
			if entry:
				out[key] = entry	# an unmounted folder is not a new project later
			continue
		files, bad, fresh, recent = {}, [], [], set()
		for path in documents(docs, docs, conf["exclude"]):
			rel = _below(path, root) or path
			try:
				stamp, differs, found = _look(path, rel, known)
			except OSError:
				continue
			old = (known or {}).get(rel)
			told = old[2] if old and found else None
			files[rel] = [stamp, found, told]
			if found:
				bad.append((rel, found))
				if stamp[0] > (now - DAY) * 1e9:
					recent.add(rel)
				if known is not None and differs and told != found[1]:
					fresh.append(rel)
		bad.sort(key=lambda item: (item[0] not in recent, item[0]))
		reminded = entry.get("reminded")
		listed = sorted(rel for rel, _ in bad)
		out[key] = {"root": root, "files": files, "reminded": reminded, "listed": entry.get("listed")}
		try:
			name = record.registry.rows[key]["name"] if key != "home" else None
			number = _task(led, key, name, bad, listed != entry.get("listed"))
			out[key]["listed"] = listed
			due = bad and (fresh or not isinstance(reminded, (int, float)) or not 0 <= now - reminded < DAY)
			if not due:
				continue
			named = ["%s:%d %s" % (rel, found[0], found[1]) for rel, found in bad if not fresh or rel in fresh]
			post("Keywords lines: %d document%s of project %s without a good line (T%s)%s: %s%s. List: doc-search.py keywords "
			     "--project %s" % (len(bad), "" if len(bad) == 1 else "s", key, number, ", new or changed" if fresh else "",
			                       "; ".join(named[:SHORT]), " (and %d more)" % (len(named) - SHORT) if len(named) > SHORT else "",
			                       key), key)
			out[key]["reminded"] = now
			for rel, found in bad:
				files[rel][2] = found[1]
		except (Exception, SystemExit) as ex:	# done again in the next run
			sys.stderr.write("keywords: project %s: %s\n" % (key, str(ex) or type(ex).__name__))
	sf.write_json(record_path, {"time": now, "projects": out})


def _created(data, path, known, rel):
	"""True when the edit call DATA made the document PATH."""
	response = data.get("tool_response")
	kind = response.get("type") if isinstance(response, dict) else None
	if kind in ("create", "update"):
		return kind == "create"
	inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
	patch = inp.get("patch") or inp.get("input") or inp.get("command")
	if isinstance(patch, str) and "*** " in patch:
		added = re.findall(r"^\*\*\* Add File: (.+)$", patch, re.M)
		return any(PC.path_key(path).endswith("/" + PC.path_key(re.sub(r"^(\./)+", "", name.strip()))) or
		           PC.path_key(path) == PC.path_key(name.strip()) for name in added)
	return data.get("tool_name") == "Write" and known is not None and rel not in known


def after_edit(data, paths, record, state, once):
	"""The reminder after an edit of the files PATHS, or None. It marks changed documents for the task loop. ONCE(kind) is true
	the first time a session meets KIND."""
	paths = [p for p in paths if p.lower().endswith(KINDS)]
	if not paths:
		return None
	conf = settings(record)
	rows, notes = projects(record), []
	for path in paths:
		real = os.path.realpath(path)
		for key, (root, docs) in rows.items():
			rel = _below(real, docs)
			if rel is None or excluded(rel, conf["exclude"]):
				continue
			if conf["check"]:
				with open(os.path.join(state, DIRTY), "a", encoding="utf-8"):
					pass
			name = _below(real, root) or real
			if conf["remind"] and os.path.isfile(real) and _created(data, real, _known(state, key, root), name):
				found = problem(real)
				if found and once("keywords:" + PC.path_key(real)):
					notes.append("KEYWORDS: %s:%d: %s; %s." % (name, found[0], found[1], HINT))
			break
	return "\n".join(notes) or None

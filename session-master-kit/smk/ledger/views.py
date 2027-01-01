"""Markdown views generated from the ledger: head, hash check, write, load and save of the questions and tasks files."""
import contextlib
import copy
from functools import lru_cache
import glob
import hashlib
import json
import os
import re
import shutil
import sys
from smk.base import reuse
from smk.base import once
from smk.base import platform_compat as PC
from smk.base import side_files
from smk.ledger import host
from smk.ledger import items
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import replay
from smk.ledger import revisions
from smk.project import folders
open = PC.text_open  # text files are UTF-8 on every OS


def question_task_waits(dependencies=None, *, only=None):
	"""Map each open question to its waiting tasks and the dependencies that would remain after answering it. ONLY = one question
	number or several: replay just the tasks that concern them; the result is complete for these questions."""
	if only is not None:
		dependencies = items.waits_for(*([only] if isinstance(only, int) else only))
	if dependencies is None:
		dependencies = {}
		t_load(dependencies=dependencies)
	result = {}
	for n, wait in sorted(dependencies.items()):
		for q in wait["questions"]:
			result.setdefault(q, []).append({"task_id": n, "remaining": [ref for ref in wait["remaining"] if ref != f"Q{q}"],
			                                "paused": wait["paused"], **({"project_id": wait["project_id"]} if "project_id" in wait else {})})
	return result


def _read_markdown(path):
	"""Return the text of a questions/tasks markdown file with CRLF line ends (an editor or a checkout on Windows) turned into LF."""
	with store._open_read(path, newline="", encoding="utf-8") as f:
		return f.read().replace("\r\n", "\n")


def _view_head(path, default):
	"""Return the part of a markdown view above its "## Open" heading (`default` when the view does not exist)."""
	try:
		return _read_markdown(path).partition("\n## Open\n")[0].rstrip("\n") + "\n"
	except (OSError, UnicodeDecodeError):
		return default


def _sha_file(path):
	"""Return the SHA-256 hex digest of a file's bytes, or None when the file does not exist."""
	import hashlib
	try:
		with store._open_read(path, "rb") as f:
			return hashlib.sha256(f.read()).hexdigest()
	except FileNotFoundError:
		return None


def _views_file():
	"""Return the file that stores the hashes of the generated markdown views."""
	return side_files.path(places.ledger_path(), ".views.json")


def _identity(ledger):
	"""SHA-256 of the oldest entry of the file LEDGER, wherever its project lies; '' without one."""
	for file in sorted(glob.glob(glob.escape(ledger) + ".history/*.jsonl"))[:1] or [ledger]:
		try:
			with open(file, "rb") as f:
				line = f.readline().strip()
		except OSError:
			line = b""
		return hashlib.sha256(line).hexdigest() if line else ""


def settle_side_files():
	"""Find the hashes and export settings of a renamed or moved project again (side_files.settle)."""
	side_files.settle(places.ledger_path(), _identity, (".views.json", ".decision-exports.json"))


def _known(key, own=False):
	"""Hashes under which a kit wrote the view KEY last: from this kit and, while its file is still there, from a kit before 15.1.0. When none
	is known for KEY (the project was moved): all recorded hashes; with OWN lists none, so that a file of a project counts as not written."""
	records = [host.up("_read_json")(f, {}) for f in (_views_file(), places.ledger_path() + ".views.json")]
	return {r[key] for r in records if r.get(key)} or (set() if own else {h for r in records for h in r.values()})


def _own_lists(kind):
	"""The Project record when every project has its own list KIND, else None (the setting is off, or a variable names another file)."""
	if not store._copies_on(places.ledger_path()) or os.environ.get(places.LIST_VARIABLES[kind]):
		return None
	record = host.up("PROJECT_RECORD")
	return record if record.path == host.up("REPO") else None


def _backup_path(kind, path, key):
	"""Where a hand edit of the view PATH of the project KEY is kept: in the side folder of its folder (side_files.keep adds the time),
	or with own lists in the state folder, there never in place of an earlier one with another content."""
	if _own_lists(kind) is None:
		return side_files.path(path, ".hand-edit") + "-<time>.bak"
	name = os.path.join(host.up("STATE"), "hand-edits", "%s-%s.hand-edit" % (key, os.path.basename(path)))
	backup, number = name + ".bak", 1
	while os.path.lexists(backup) and _sha_file(backup) != _sha_file(path):
		number += 1
		backup = "%s-%d.bak" % (name, number)
	return backup


def _keep(kind, path, key):
	"""Copy the view PATH aside before it is replaced; returns the copy."""
	if _own_lists(kind) is None:
		return side_files.keep(path, "hand-edit")
	backup = _backup_path(kind, path, key)
	os.makedirs(os.path.dirname(backup) or ".", exist_ok=True)
	shutil.copyfile(path, backup)
	return backup


def view_check(kind, path=None, key="home"):
	"""Warn (once per command) when a markdown view was edited by hand since it was last generated."""
	path = path or (places.q_path() if kind == "q" else places.t_path())
	known = _known(os.path.abspath(path), _own_lists(kind) is not None)
	if key == "home" and _moved_home(kind):
		try:
			found = _sha_file(path)
		except OSError:	# a folder or a file that cannot be read: _foreign() says so
			found = None
		if _foreign(kind, path, key, found if found in known else None):
			return
	cur = _sha_file(path)
	if known and cur and cur not in known and ("view", path) not in store._LEDGER_WARNED:
		store._LEDGER_WARNED.add(("view", path))
		backup = _backup_path(kind, path, key)
		print(f"WARNING: {places.rel_repo(path)} was edited by hand; it is a view of the ledger and the next q-*/t-* write regenerates it "
		      f"(your copy is kept as {backup}). Use the q-*/t-* commands, not the editor.", file=sys.stderr)


def list_path(kind, n):
	"""The list file with the entry N: that of its project, else the home's."""
	record = _own_lists(kind)
	if record and record.registry:
		key = store.project_ids(store.ledger_events(False)).get((kind, str(n)), "home")
		if key != "home" and key in record.registry.rows:
			try:
				return folders.list_file(key, kind, record)
			except ValueError:
				pass
	return places.q_path() if kind == "q" else places.t_path()


def write_view(*kinds):
	"""Atomically regenerate the markdown view from the ledger under the ledger lock."""
	_write_views(kinds)


def _split(kind, opn, closed, author, events, keys):
	"""{project: (open, closed, author messages)} for every one of KEYS; an entry of no registered project stays with the home."""
	owners = store.project_ids(events)
	number = replay.q_num if kind == "q" else entries.t_num

	def owner(n):
		"""The project of the entry N."""
		key = owners.get((kind, str(n)), "home")
		return key if key in keys else "home"

	out = {key: ([], [], None if author is None else {}) for key in keys}
	for i, blocks in enumerate((opn, closed)):
		for block in blocks:
			out[owner(number(block))][i].append(block)
	for n, block in (author or {}).items():
		out[owner(n)][2][n] = block
	return out


def is_list(kind, path, known=None):
	"""True when the file PATH is a list of the kit: as last written (hash KNOWN), or with the kit's head above its entries. What cannot
	be read is none."""
	try:
		if known and _sha_file(path) == known:
			return True
		head = "\n" + _read_markdown(path).partition("\n## Open\n")[0].strip("\n") + "\n"
	except (OSError, UnicodeDecodeError):
		return False
	return any("\n" + text.strip("\n") + "\n" in head for text in HEADS[kind])


def has_entries(path):
	"""True when the file PATH holds an entry in the form of the lists."""
	try:
		return bool(re.search(r"(?m)^### [QT]\d+ ", _read_markdown(path)))
	except (OSError, UnicodeDecodeError):
		return False


def _moved_home(kind):
	"""True when the home's list KIND does not stand where `tooling` or a variable names it: a file of the project can be there already."""
	return bool(not os.environ.get(places.LIST_VARIABLES[kind]) and places._moved_list(kind))


def _foreign(kind, path, key, known):
	"""True, with one warning that names it, when something that is no list of the kit lies at the list place PATH of the project KEY: a
	file of the project, or a link without its target. It stays. KNOWN = the hash of the list as last written."""
	if not os.path.lexists(path) or os.path.exists(path) and is_list(kind, path, known):
		return False
	if ("lists", path) not in store._LEDGER_WARNED:
		store._LEDGER_WARNED.add(("lists", path))
		print(f"WARNING: Project lists: {key}: {path} is not a list of the kit, or cannot be read, and stays as it is. Move it away, or give the project "
		      'another "tasks" folder; the next write then creates the list.', file=sys.stderr)
	return True


def _name_former(views):
	"""Name every list in VIEWS, the hashes of the lists as last written, that a change of the settings left behind. The file stays; its
	hash goes, so that it is named once."""
	current = {os.path.abspath(path) for path in (places.q_path(), places.t_path())}
	known, record = [path for path in views if path not in current], places._record()
	if not known or record is None or any(map(os.environ.get, ("MASTER_LEDGER_FILE", *places.LIST_VARIABLES.values()))):
		return
	keys = record.registry.rows if record.registry else ("home",)
	lists = {os.path.abspath(path) for key in keys for path in folders.list_places(key, record)[0].values()}
	named = {os.path.abspath(places.named_list(kind)) for kind in places.LIST_VARIABLES}
	roots = [record.path if key == "home" else record.registry.folder(key) for key in keys]
	for path in known:
		if folders.history_on(record):	# another file outside the projects is one that a variable named, or belongs to the home this one is a copy of
			former = path not in lists and (path in named or any(folders.path_inside(path, root) for root in roots))
		else:
			former = path in lists
		if former:
			del views[path]
			_warn_former(path)


def _warn_former(path):
	"""Say that the list PATH is no longer in use."""
	if os.path.lexists(path):
		print(f"WARNING: Project lists: {path} is a former list of the kit and is not renewed any more. Its entries are in the ledger: "
		      "delete it unless it holds something of yours.", file=sys.stderr)


def _clean_temps(path):
	"""Remove the temp files of the list PATH that a killed writer left in the project. The caller holds the ledger lock, so none is in use."""
	folder, name = os.path.split(path)
	for place in dict.fromkeys((folder, PC.state_files().temp_folder(path))):	# a temp file lies in the project's temporary folder
		with contextlib.suppress(OSError):
			for found in os.listdir(place):
				if re.fullmatch(re.escape(name) + r"\.tmp\.\d+\.\d+\.\d+", found):
					os.unlink(os.path.join(place, found))


def _write_added(record, key, kind, part, views):
	"""Write the list KIND of the added project KEY and return True. A missing or read-only project and a file that is no list of the
	kit get one warning and stop nothing."""
	try:
		root = record.registry.folder(key)
		if not os.path.isdir(root):
			raise OSError("the project folder %s is missing" % root)
		path = folders.list_file(key, kind, record)
		_clean_temps(path)
		if _foreign(kind, path, key, views.get(os.path.abspath(path))):
			return False
		os.makedirs(os.path.dirname(path), exist_ok=True)
		_write_one(kind, path, key, *part, views)
		return True
	except (OSError, ValueError) as ex:
		if ("lists", key) not in store._LEDGER_WARNED:
			store._LEDGER_WARNED.add(("lists", key))
			print(f"WARNING: Project lists: {key}: not written ({ex}); a later write catches up", file=sys.stderr)
		return False


def _write_one(kind, path, key, opn, closed, author, views):
	"""Keep any hand edit before replacing the view and recording its hash."""
	headdef, tail = (Q_HEAD, "Answered") if kind == "q" else (T_HEAD, "Done")
	head = _view_head(path, None)
	text = (head or headdef) + "\n## Open\n\n" + "\n".join(opn) + f"\n## {tail}\n\n" + "\n".join(closed)
	if author:
		text += "\n## From author\n\n" + "\n".join(author.values())
	known = os.path.abspath(path)
	cur = _sha_file(path)
	data = text.encode("utf-8")
	own = _own_lists(kind) is not None
	if own and cur:
		import hashlib
		if cur == hashlib.sha256(data).hexdigest():
			views[known] = cur
			return path
	recorded = _known(known, own)
	if cur and (head is None or recorded and cur not in recorded if own else cur not in recorded):	# edited, or (one list) nothing is known about it
		view_check(kind, path, key)
		_keep(kind, path, key)
	elif cur and own and not recorded:	# a file that was there before the first write
		print(f"Project lists: {key}: {path} was there before; kept as {_keep(kind, path, key)}", file=sys.stderr)
	store._atomic_write_bytes(path, data)
	views[known] = _sha_file(path)
	return path


def _write_views(kinds, report=None, *, _read=None):
	"""Refresh each view once, in request order, from one locked ledger read. Returns True when the list of every project is written."""
	def _entries(events, asked=None):
		"""Yield (kind, open, closed, author messages) of each view, in request order. ASKED: the replayed questions and the author
		messages of EVENTS, when they are there already."""
		order = dict.fromkeys(kinds)
		if "q" in order and "t" not in order and any(ev.get("kind") == "t" and ev.get("on") for ev in events):
			order["t"] = None	# tasks wait for questions: their Status follows
		author = asked[1] if asked else {}

		@lru_cache(maxsize=1)
		def questions():
			"""Task waits may need the open questions before the question file is written."""
			return asked[0] if asked else replay.ledger_replay("q", events, author=author)

		for kind in order:
			if kind == "q":
				yield (kind, *questions(), author)
			else:
				yield (kind, *replay._replay(kind, events, question_view=questions if "q" in order else None), None)

	def _prepare():
		"""Work the views out before the lock is taken: (ledger state, entries), or None when the locked write must do it. For an answer
		only (its events, what _entries takes as ASKED): its tasks depend on the clock and on running jobs, so they wait for the lock."""
		if store._LEDGER_LOCK_HELD[0]:
			return None
		try:
			if _read:
				events, author = _read.events(), {}
				return events, (replay.ledger_replay("q", events, author=author), author)
			state, events, _ = store.shared_facts()
			return state, list(_entries(list(events)))
		except Exception:
			return None	# the locked write reports the problem

	def _do_write():
		"""Publish the hashes of all completed replacements, even if a later one fails."""
		places.ledger_mode()
		settle_side_files()
		events = _read.events() if _read else store.ledger_events()
		current = ready is not None and (events if _read else revisions.load(places.ledger_path())) is ready[0]
		if not current and ready is not None and tries:	# another writer was first: worked out again, outside the lock while there are tries
			return None
		prepared = ready[1] if current else None
		hashes = _views_file()
		views = host.up("_read_json")(hashes, {})

		def publish():
			"""Save only hashes recorded after a successful view replacement."""
			store._atomic_write_bytes(hashes, (json.dumps(views, indent=1) + "\n").encode("utf-8"))

		written, complete = False, True
		try:
			for kind, opn, closed, author in _entries(events, prepared) if _read or not current else prepared:
				record = _own_lists(kind)
				keys = list(record.registry.rows) if record and record.registry else ["home"]
				parts = _split(kind, opn, closed, author, events, keys) if record else {"home": (opn, closed, author)}
				path = places.q_path() if kind == "q" else places.t_path()
				if _moved_home(kind) and _foreign(kind, path, "home", views.get(os.path.abspath(path))):
					complete = False
				else:
					_write_one(kind, path, "home", *parts["home"], views)
					if report:
						report(path)
				written = True
				for key in keys[1:]:
					complete &= _write_added(record, key, kind, parts[key], views)
		except BaseException:
			if written:
				try:
					publish()
				except Exception as ex:
					print(f"WARNING: could not save view hashes: {ex}", file=sys.stderr)
			raise
		_name_former(views)
		publish()
		return complete
	for tries in (2, 1, 0):
		ready = _prepare()
		done = store._with_ledger_lock(_do_write)
		if done is not None:
			return done


def ledger_hint():
	"""Entries present, ledger missing: one hint line."""
	problem = places.missing_ledger()
	if problem:
		print(problem, file=sys.stderr)


def _field_date(e, name):
	"""Return the first YYYY-MM-DD date in the field NAME of the entry E, or None."""
	m = re.search(r"(\d{4}-\d{2}-\d{2})", entries.q_field(e, name))
	return m.group(1) if m else None


# ---- open-questions file (numbered, board + marker coordinates, date asked, status; master re-asks the oldest) ----
Q_HEAD = ("# Questions\n\n"
          "Numbered; each entry: question, board + marker coordinates, date asked, status. Master: after every closed demo re-ask the next one\n"
          "(`master.py q-list` shows ASK NEXT = least recently asked), then `q-asked N`; when the user answers: `q-answer N \"answer\"`\n"
          "(moves it to Answered). New: `q-add --board B --where \"x,y\" --title T \"question\"`. Edit by hand is fine; keep the `### Q<n> | title` headers.\n"
          "EVERY unanswered user question lives here with its Q number: q-add BEFORE asking (chat, demo,\n"
          "review README, agent QUESTIONS), name it by number, q-answer when answered. Each entry self-contained: what, where, options, review path.\n")


HEADS = {"q": [Q_HEAD]}	# the heads by which a list of the kit is known
Q_HEAD = host.up("CONFIG").get("questions_head") or Q_HEAD	# 10.0.0: head of a NEW questions view (an existing file keeps its own head)
HEADS["q"].append(Q_HEAD)


def q_load(*, _read=None):
	"""Return the questions view from the ledger."""
	view_check("q")
	opn, ans = replay.ledger_replay("q", _read.events() if _read else store.ledger_events())
	return _view_head(places.q_path(), Q_HEAD), opn, ans


def _legacy_q_load(path=None):
	"""Return (head, open entries, answered entries) parsed from the questions markdown file."""
	try:
		text = _read_markdown(path or places.q_path())
	except FileNotFoundError:
		text = Q_HEAD
	head, _, rest = text.partition("\n## Open\n")
	open_txt, _, ans_txt = rest.partition("\n## Answered\n")
	split = lambda t: [x.strip("\n") + "\n" for x in re.split(r"(?m)^(?=### Q\d+ )", t) if x.startswith("### Q")]
	return head.rstrip("\n") + "\n", split(open_txt), split(ans_txt)


def q_save(head, opn, ans):
	"""Regenerate the questions view from the ledger."""
	write_view("q")


# ---- open-tasks file (numbered tasks file in the repo, master-only, like the questions file) ----
T_HEAD = ("# Open tasks\n\n"
          "Numbered T<n>; written ONLY by the master session (hook + master.py). The master copies the user's TODO items in (`t-add`),\n"
          "marks progress (`t-status N \"doing: ...\"`) and closes them (`t-done N \"result\"`, moves to Done). Agents report to the master,\n"
          "never edit this file. `master.py t-list [--all] [--full]`. Each entry self-contained: what, source, status, where the work is.\n")


HEADS["t"] = [T_HEAD]
T_HEAD = host.up("CONFIG").get("tasks_head") or T_HEAD	# 10.0.0: head of a NEW tasks view
HEADS["t"].append(T_HEAD)


TASKS_MAX_AGE_S = 4.0


def _copy_tasks(found):
	"""A copy of (open, done, active waits, waits) that a caller may change; far cheaper than a deep copy of the blocks."""
	opn, done, active, waits = found
	return list(opn), list(done), *({key: copy.deepcopy(value) for key, value in part.items()} for part in (active, waits))


def t_load(active_waits=None, dependencies=None, *, _read=None):
	"""Return (head, open entries, done entries), optionally including wait data from the same ledger replay."""
	view_check("t")
	def tasks():
		"""Replay the tasks with both kinds of wait data."""
		active, waits = {}, {}
		events = _read.events() if _read else store.ledger_events()
		return *replay.ledger_replay("t", events, active_waits=active, dependencies=waits), active, waits
	# The state is loaded before the events: a write in between makes the next call replay again.
	if _read or not once.reading():
		opn, done, active, waits = tasks()
	else:
		path = places.ledger_path()
		state = revisions.load(path)
		# Waits also depend on time and running jobs: a dashboard shares one replay for less than a refresh.
		found = once.once(("tasks", path), state, lambda: reuse.kept(("tasks", path), state, tasks, max_age=TASKS_MAX_AGE_S), _copy_tasks)
		opn, done, active, waits = found
	for given, found in ((active_waits, active), (dependencies, waits)):
		if given is not None:
			given.update(found)
	return _view_head(places.t_path(), T_HEAD), opn, done


def _legacy_t_load(path=None):
	"""Return (head, open entries, done entries) parsed from the tasks markdown file."""
	try:
		text = _read_markdown(path or places.t_path())
	except FileNotFoundError:
		text = T_HEAD
	head, _, rest = text.partition("\n## Open\n")
	open_txt, _, done_txt = rest.partition("\n## Done\n")
	split = lambda t: [x.strip("\n") + "\n" for x in re.split(r"(?m)^(?=### T\d+ )", t) if x.startswith("### T")]
	return head.rstrip("\n") + "\n", split(open_txt), split(done_txt)


def t_save(head, opn, done):
	"""Regenerate the tasks view from the ledger."""
	write_view("t")

"""Validate question topics and export their recorded decisions to Markdown."""
import contextlib
import difflib
import json
import os
import re
import sys
import uuid
from smk.ledger import access, topic_files
from smk.ledger.topic_files import _marker
from smk.base import side_files
from smk.base.errors import KitError
from smk.project import names

M = globals().get("M")	# supplied by master._submod


def topic_arg(value):
	"""Return a single-line topic label. An empty label removes the topic."""
	if not isinstance(value, str) or len(value.strip()) > 120 or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value.strip()):
		raise KitError("Topic must be a single line of up to 120 characters.")
	return value.strip()


def _fold(label):
	"""Labels that differ only in case or spaces are the same topic."""
	return "".join(label.split()).casefold()


def _bucket(project_id, label):
	"""The project a topic belongs to, from the ID and the label an entry carries."""
	if M.PROJECTS:
		return project_id or access.current(M._submod).label_key(label)
	return label or M.P.home_project_name(M.PROJECT, M.CONFIG)


def _counts(threads, bucket):
	"""{topic: number of questions} of one project."""
	counts = {}
	for thread in threads.values():
		if thread.get("topic") and _bucket(thread.get("project_id"), thread.get("project")) == bucket:
			counts[thread["topic"]] = counts.get(thread["topic"], 0) + 1
	return counts


def _task_topics(bucket):
	"""Topics of the tasks of one project; a topic used by tasks only exists too."""
	ledger = access.current(M._submod)
	opened, done = ledger.t_load()[1:]
	ids = ledger.project_ids(ledger.ledger_events(False))
	return {ledger.q_field(e, "Topic") for e in opened + done
	        if ledger.q_field(e, "Topic") and _bucket(ids.get(("t", str(ledger.t_num(e)))), ledger.q_field(e, "Project")) == bucket}


def reuse(label, project_id, project, allow_new=False, *, warn=False):
	"""The spelling a topic given on the command line is stored with. An unknown label of a project that has topics is
	refused unless ALLOW_NEW. Writes made on the dashboard page do not come here."""
	if not label:
		return label
	bucket = _bucket(project_id, project)
	counts = _counts(_threads(), bucket)
	for topic in _task_topics(bucket):
		counts.setdefault(topic, 0)
	if label in counts:
		return label
	same = [topic for topic in counts if _fold(topic) == _fold(label)]
	if same:
		return max(same, key=counts.get)
	if not counts:
		return label
	scores = {t: difflib.SequenceMatcher(None, _fold(label), _fold(t)).ratio() for t in counts}
	ranked = sorted(counts, key=lambda t: (-scores[t], -counts[t], t))
	if allow_new:
		if warn and scores[ranked[0]] >= 0.8:
			print('WARNING: new topic "%s" is similar to %s (questions: %d).' % (label, ranked[0], counts[ranked[0]]), file=sys.stderr)
		return label
	raise KitError('The project has no topic "%s". Nothing was changed. Its topics (questions), closest first:\n%s\n'
	               "REUSE one of these: too many topics make the list useless. Only if NONE of them fits, repeat the command with --new-topic."
	               % (label, "\n".join("  %s (%d)" % (t, counts[t]) for t in ranked)))


def merge(old, new, project):
	"""Move the active questions of one exact label in one revision-checked ledger append."""
	ledger = access.current(M._submod)
	old, new = topic_arg(old), topic_arg(new)
	if not old or not new or old == new:
		raise KitError("Choose two different, nonempty topics.")
	threads = ledger.question_threads(ledger.ledger_events(False))
	bucket = _bucket(None, project)
	counts = _counts(threads, bucket)
	if old not in counts or (new not in counts and new not in _task_topics(bucket)):
		raise KitError("Choose existing topics of this project. See q-topic --project NAME.")
	if old in _counts(ledger.question_threads(ledger.archived_question_events()), bucket):
		raise KitError("The source topic includes archived questions. Their topics cannot be changed.")
	changes = [{"kind": "q", "id": n, "event": "set", "topic": new, "_revision": thread["revision"], "topic_merge": True}
	           for n, thread in threads.items() if thread["topic"] == old and _bucket(thread.get("project_id"), thread["project"]) == bucket]
	ledger.ledger_append(changes)
	ledger.write_view("q")
	ledger.write_view("t")
	return f'Merged {len(changes)} questions from "{old}" into "{new}".'


def hint(threads, thread, limit=5):
	"""Short list of the most used topics of the project of THREAD, for a one-line hint; "" without any."""
	counts = _counts(threads, _bucket(thread.get("project_id"), thread.get("project")))
	shown = []
	for topic in sorted(counts, key=lambda t: (-counts[t], t)):
		if len(topic) > 60:	# a cut name would be a new topic: counted in "more"
			continue
		if len(shown) == limit or shown and len(", ".join(shown + [topic])) > 100:
			break
		shown.append(json.dumps(topic, ensure_ascii=False))
	if not shown:
		return ""
	more = len(counts) - len(shown)
	return ", ".join(shown) + (" (+%d more: master.py q-topic)" % more if more else "")


def _heading(threads, project):
	"""The project's name for the head of an export: the one its first question carries, never its ID."""
	label = threads[min(threads)].get("project") if threads else None
	listed = names.of(M.CONFIG, M.PROJECT)
	if listed:
		return listed.read(None if label == names.UNDECIDED else label, project)
	return label or (M.P.home_project_name(M.PROJECT, M.CONFIG) if project == "home" else project)


def _key(thread):
	"""Match the dashboard's grouping by project and topic label."""
	if thread and thread.get("topic"):
		return (thread.get("project_id") or thread["project"] or
		        M.P.home_project_name(M.PROJECT, M.CONFIG), thread["topic"])


def _ours(path, marker):
	return topic_files.ours(M, path, marker)


def _shown(project, record, name):
	"""The displayed path of an export, including a copy from an earlier version."""
	return topic_files.shown(M, project, record, name)


def _threads():
	"""Merge archive and active threads, preferring active copies during an archive write."""
	ledger = access.current(M._submod)
	threads = ledger.question_threads(ledger.archived_question_events())
	threads.update(ledger.question_threads(ledger.ledger_events(False)))
	return threads


def listing(project=None):
	"""Every topic ever used, per project: number of questions, last status change, two newest titles."""
	threads = _threads()
	groups = {}
	for n, thread in threads.items():
		if thread.get("topic"):
			groups.setdefault(_key(thread), {})[n] = thread
	blocks = {}
	for (key, topic), group in groups.items():
		name = _heading(group, key)
		if project and name != project:
			continue
		rows = sorted(group.items(), key=lambda row: (row[1].get("status_at", ""), row[0]), reverse=True)
		titles = " | ".join(f'"{thread["title"][:50]}"' for _, thread in rows[:2])
		last = rows[0][1].get("status_at", "")
		blocks.setdefault(name, []).append((last, f"  {topic} · {len(group)} · {last[:10]} · {titles}"))
	lines = []
	for name, found in sorted(blocks.items()):
		lines.append(f"{name}: topic · questions · last use · titles")
		lines.extend(line for _, line in sorted(found, reverse=True))
	return "\n".join(lines) or "No topics yet."


def _select(threads, n, revision):
	"""Resolve a topic from a current or archived question and reject stale requests."""
	seed = threads.get(n)
	key = _key(seed)
	if key is None:
		raise KitError(f"Q{n} has no topic to export.")
	if revision is not None and seed["revision"] != revision:
		raise KitError(f"Q{n} changed. Check its topic before exporting.")
	return key


def _write_locked(operation):
	"""Use the same master guard and ledger lock order as question writes."""
	ledger = access.current(M._submod)
	if not ledger.ledger_mode():
		raise KitError("Topic exports need the ledger. Run master.py ledger-import first.")
	me = ledger.master_only_write("topic decisions")
	def guarded():
		"""Recheck the master fence after acquiring the locks."""
		ledger.master_only_write("topic decisions", locked=True, me=me)
		return operation()
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		return ledger._with_ledger_lock(guarded)


def _filename(stem, number=1):
	"""Name a decision file, adding a suffix for collisions."""
	return stem + (f"-{number}" if number > 1 else "") + ".md"


def export(n, revision=None):
	"""Write the topic's decisions to a fresh one-off file."""
	return _write_locked(lambda: _export(n, revision))


def _export(n, revision):
	"""Render and save a one-off export under the ledger lock."""
	threads = _threads()
	project, topic = _select(threads, n, revision)
	group = _groups(threads)[project, topic]
	markdown, count = topic_files.decisions(group, topic, project, _heading)
	try:
		root, folder = topic_files.prepare(M, project)
		topic_files.sweep(M, folder)
		stem, number = f"decisions-Q{min(group)}", 1
		while True:
			path = folder / _filename(stem, number)
			if not os.path.lexists(path):
				try:
					_publish(path, markdown.encode("utf-8"), b"", replace=False, mode=0o666, linkless=True)
					break
				except FileExistsError:
					pass
			number += 1
	except OSError as ex:
		raise KitError(f"Could not export the decisions: {ex}") from ex
	shown = topic_files.relative(root, path)
	return {"path": shown, "decisions": count, "message": f"Exported {count} decisions to {shown}"}


def state_path():
	"""Export settings of the ledger, shared by its writers (outside the project; a file of a kit before 15.1.0 is moved there)."""
	access.current(M._submod).settle_side_files()
	return side_files.adopt(M.ledger_path(), ".decision-exports.json")


def _load():
	"""Read a snapshot of the topic settings and preserve unreadable state."""
	status, rows, reason = M.PC.state_files().load_json(state_path(), dict)
	if status == "missing":
		return {}
	if status != "ok":
		raise OSError(reason)
	from smk.base import local_rows
	for record in rows.values():
		local_rows.check(record, "decision export")
		if (not isinstance(record, dict)
		        or not re.fullmatch(r"decisions-Q[0-9]+", str(record.get("stem")))
		        or not re.fullmatch(re.escape(record["stem"]) + r"(?:-[0-9]+)?\.md", str(record.get("path")))
		        or not re.fullmatch(re.escape(record["stem"]) + r"(?:-[0-9]+)?\.md", str(record.get("old", record["path"])))
		        or not re.fullmatch(r"[0-9a-f]{32}", str(record.get("token")))):
			raise OSError("Invalid decision export settings")
	return rows


def _save(rows):
	"""Publish settings to dashboard readers in one atomic write."""
	from smk.base import local_rows
	old = _load()
	rows = {k: v if v == old.get(k) else local_rows.new("decision export", v) for k, v in rows.items()}
	M.P.write_atomic(state_path(), json.dumps(rows, ensure_ascii=False) + "\n")


def _index(key):
	"""Encode a project and label without ambiguity in the settings file."""
	return json.dumps(key, ensure_ascii=False)


def _pair(index):
	"""The project and label of a settings key. A key the kit did not write has none: its row is kept and ignored."""
	try:
		pair = json.loads(index)
	except ValueError:
		pair = None
	return tuple(pair) if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair) else (None, None)


def _groups(threads):
	"""The conversations of every topic by project and label."""
	groups = {}
	for n, thread in threads.items():
		if key := _key(thread):
			groups.setdefault(key, {})[n] = thread
	return groups


def _written(project, record):
	"""The change times of the files this record wrote in PROJECT. Any of them proves that the export was turned on there."""
	try:
		root, folder = topic_files.decision_folder(M, project)
	except OSError:
		return []
	marker, times = _marker(record["token"]), []
	for path in (folder / record["path"], root / record.get("old", record["path"])):
		if _ours(path, marker):
			with contextlib.suppress(OSError):	# removed by a writer in this moment
				times.append(path.stat().st_mtime_ns)
	return times


def _place(label, topic, record, groups, listed):
	"""The topic that settings stored under LABEL belong to, and whether they may be used there. No topic when nothing tells which."""
	if label != "home" and ((label, topic) in groups or M.PROJECTS and label in M.PROJECTS.rows):
		return (label, topic), True
	if label in listed.known() and listed.read(label) != label:	# one project's name that is another one's key
		return None, False
	if label != "home" and listed.find(label):
		project = listed.key(label) if M.PROJECTS else listed.read(label)
	else:	# "home" is a position and an unlisted label names nobody: the export's own file tells the project
		live, home = {key[0] for key in groups if key[1] == topic}, "home" if M.PROJECTS else listed.known()[0]
		proven = [project for project in (live | {home} if label == "home" else live) if _written(project, record)] if M.PROJECTS else []
		if len(proven) == 1:
			project = proven[0]
		elif label == "home" and (home in live if M.PROJECTS else live == {home}):
			project = home
		else:
			return None, False
	if not M.PROJECTS or project != "home" or label == "home":
		return (project, topic), True
	# Projects without a folder share the home folder: a name is used there only while every question of the topic is its own.
	asked = {listed.read(thread["project"] or listed.known()[0]) for thread in groups.get(("home", topic), {}).values()}
	return ("home", topic), asked == {listed.read(label)}


def _find(rows, key, groups):
	"""The one place that decides which stored settings belong to the topic KEY: their settings keys, the one in use first, and a note.

	Without a list of projects these are the settings under the topic's own key. In doubt none are used, and the note says where they stay."""
	own = _index(key)
	same = {index: record for index, record in rows.items() if _pair(index)[1] == key[1]}
	listed = names.of(M.CONFIG, M.PROJECT) if same else None
	if not listed:
		return [own] if own in same else [], ""
	mine, stay = [], []
	for index, record in same.items():
		label = _pair(index)[0]
		place, sure = _place(label, key[1], record, groups, listed)
		if place == key and sure:
			mine.append(index)
		elif record.get("enabled") and (place in (None, key)
		                                or place not in groups and int(record["stem"].partition("Q")[2]) in groups.get(key, {})):
			stay.append(label)	# nobody else's, or the question it is named after has come here
	mine.sort(key=lambda index: (index == own, bool(rows[index].get("enabled")), max(_written(key[0], rows[index]), default=0), index), reverse=True)
	left = [index for index in mine[1:] if rows[index].get("enabled")]
	if left:
		return mine, (f'An earlier export of this topic, {rows[left[0]]["path"]} (stored under "{_pair(left[0])[0]}"), is no longer updated. '
		              "Set the export here again to end this note.")
	if stay and not mine:
		return mine, f'The automatic export of this topic stays with "{min(stay)}". Turn it on here to write it for this project.'
	return mine, ""


def _put(rows, index, record):
	"""Store RECORD under INDEX. Settings of another project's topic that are found there are kept under a label of their own."""
	if index in rows:
		label, topic = _pair(index)
		while (other := _index((label, topic))) in rows:
			label += " (earlier)"
		rows[other] = rows.pop(index)
	rows[index] = record


def _status(record, project, preview="", warning=""):
	"""Expose the file path and latest warning without exposing the ownership token."""
	return {"enabled": bool(record.get("enabled")), "path": _shown(project, record, record.get("path", preview)),
	        "warning": record.get("warning") or warning}


def statuses(threads, others=None):
	"""Return export controls for a question snapshot, with suggested names for new exports. OTHERS = the topic and project of every
	question, archived ones included, for a snapshot that holds only some conversations."""
	keys = {n: key for n, thread in threads.items() if (key := _key(thread))}
	if not keys:
		return {}
	try:
		rows, warning = _load(), ""
	except (OSError, KitError) as ex:
		rows, warning = {}, f"Could not read decision export settings: {ex}"
	lowest = {}
	if others is not None:
		threads = {**others, **threads}
		for n, thread in others.items():
			if key := _key(thread):
				lowest[key] = min(n, lowest.get(key, n))
	elif any(_index(key) not in rows for key in keys.values()) or names.of(M.CONFIG, M.PROJECT):
		ledger = access.current(M._submod)
		archived = ledger.question_threads(ledger.archived_question_events())
		for n, thread in archived.items():
			if n not in threads and (key := _key(thread)):
				lowest[key] = min(n, lowest.get(key, n))
		threads = {**archived, **threads}
	for n, key in keys.items():
		lowest[key] = min(n, lowest.get(key, n))
	groups, out = _groups(threads), {}
	for key in set(keys.values()):
		mine, note = _find(rows, key, groups)
		out[key] = _status(rows[mine[0]] if mine else {}, key[0], _filename(f"decisions-Q{lowest[key]}"), warning or note)
	return {n: out[key] for n, key in keys.items()}


def show(n):
	"""Describe an enabled export for q-show."""
	try:
		rows = _load()
	except (OSError, KitError) as ex:
		return f"Could not read decision export settings: {ex}"
	if not rows:
		return ""
	ledger = access.current(M._submod)
	key = _key(ledger.question_threads(ledger.all_events(["Q%d" % n])).get(n))
	if not key or all(_pair(index)[1] != key[1] for index in rows):
		return ""	# no settings under this topic: the other threads are not needed
	threads = _threads()
	key = _key(threads.get(n))
	if not key:
		return ""
	mine, note = _find(rows, key, _groups(threads))
	record = rows[mine[0]] if mine else {}
	if record.get("enabled"):
		message = "Export decisions: on · " + _shown(key[0], record, record["path"])
		warning = record.get("warning") or note
		return message + (" · " + warning if warning else "")
	return note


def _staging(folder):
	return topic_files.staging(M, folder)


def _publish(path, data, marker, replace, mode=0o600, linkless=False, place=None):
	return topic_files.publish(M, path, data, marker, replace, mode, linkless, place)


def _sync(rows, index, key, groups):
	"""Refresh the enabled export stored under INDEX for the topic KEY, remembering its filename and any recoverable error.

	Settings found under another key move to the topic's own key only after the file is written: until then every write tries again."""
	record, own = rows[index], _index(key)
	project, topic = key
	markdown, count = topic_files.decisions(groups.get(key, {}), topic, project, _heading)
	marker = _marker(record["token"])
	data = marker + b"> This file is generated by Session Master Kit and will be overwritten.\n\n" + markdown.encode("utf-8")
	warning = ""
	try:
		root, folder = topic_files.prepare(M, project)
		topic_files.sweep(M, folder)
		if index != own or not record.get("moved"):
			record.setdefault("old", record["path"])	# the name of the earlier copy, kept when the export takes another one
		number = 2
		while True:
			path = folder / record["path"]
			owned, current = topic_files.existing(M, path, marker)
			if owned and current == data:
				break
			if owned:
				try:
					_publish(path, data, marker, replace=current is not None)
					break
				except FileExistsError:
					pass
			while True:
				name = _filename(record["stem"], number)
				number += 1
				if name != record["path"] and not os.path.lexists(folder / name):
					break
			record["path"] = name
			_save(rows)
		if "old" in record:
			places = topic_files.earlier(M, _pair(index)[0], key, root, record.get("moved"))
			warning = topic_files.retire(M, path, record, places, key, groups)
			if not warning:
				_save(rows)
	except OSError as ex:
		name = topic_files.target(M, project, record["path"])
		warning = f"Could not write {name}: {ex}"
	if record.get("warning", "") != warning:
		record["warning"] = warning
		_save(rows)
	if index != own and not warning:
		_put(rows, own, rows.pop(index))
		_save(rows)
	return count


def set_auto(n, enabled, revision=None):
	"""Set one topic's automatic export and return the saved checkbox state."""
	return _write_locked(lambda: _set_auto(n, enabled, revision))


def _set_auto(n, enabled, revision):
	"""Save the ownership record before publishing the first version of the file."""
	threads = _threads()
	key = _select(threads, n, revision)
	groups = _groups(threads)
	rows = _load()
	mine, _ = _find(rows, key, groups)
	for index in mine[1:]:
		rows[index]["enabled"] = False	# the user decides about this topic here: earlier exports of it end
	stem = f"decisions-Q{min(groups[key])}"
	count = 0
	record = rows[mine[0]] if mine else {}
	if enabled:
		if not mine:
			record, mine = {"stem": stem, "path": _filename(stem), "token": uuid.uuid4().hex}, [_index(key)]
			_put(rows, mine[0], record)
		record["enabled"] = True
		_save(rows)
		count = _sync(rows, mine[0], key, groups)
	elif mine:
		record.update(enabled=False, warning="")
		_save(rows)
	info = _status(record, key[0], _filename(stem))
	message = "Export decisions " + (f"enabled · {info['path']}" if enabled else "disabled")
	return {"path": info["path"], "decisions": count, "decision_export": info,
	        "message": info["warning"] or message}


def refresh(events, saved=(), archived=()):
	"""Refresh topics touched by a committed question write while the ledger lock is held."""
	ids = set(archived) | {int(ev["id"]) for ev in saved if str(ev["id"]).isdigit()}
	if not ids:
		return
	try:
		rows = _load()
		if not rows:
			return
		ledger = access.current(M._submod)
		archive, previous = ledger.question_threads(ledger.archived_question_events()), ledger.question_threads(events)
		after = {**archive, **ledger.question_threads([*events, *saved])}
		was, now = _groups({**archive, **previous}), _groups(after)
		# Settings found under another key first hold what was decided before this write.
		for key in sorted(was):
			mine, _ = _find(rows, key, was)
			if mine and mine[0] != _index(key) and rows[mine[0]].get("enabled"):
				_sync(rows, mine[0], key, was)
		merged = {int(ev["id"]) for ev in saved if ev.get("topic_merge")}
		affected, renamed = set(), set()
		for n in sorted(ids):
			old, new = _key(previous.get(n)), _key(after.get(n))
			affected.update(key for key in (old, new) if key)
			# An edit to a new label renames the topic when no other conversation retains it. Only settings of its own stop that.
			if not (old and new and old != new and old[0] == new[0] and old not in now) or old in renamed:
				continue
			mine, _ = _find(rows, old, was)
			if n in merged:
				# Retire the old label before refresh can publish an empty group. Keep a live destination's file.
				renamed.add(old)
				target, _ = _find(rows, new, now)
				if mine:
					if target and rows[target[0]].get("enabled"):
						for index in mine:
							rows[index]["enabled"] = False
					else:
						_put(rows, _index(new), rows.pop(mine[0]))
					_save(rows)
			elif len(now[new]) == 1:
				if mine and _index(new) not in _find(rows, new, now)[0]:
					_put(rows, _index((_pair(mine[0])[0], new[1])), rows.pop(mine[0]))
					_save(rows)
					renamed.add(old)
		for key in sorted((now.keys() | affected) - renamed):
			mine, _ = _find(rows, key, now if key in now else was)
			if mine and rows[mine[0]].get("enabled") and (key in affected or mine[0] != _index(key)):
				_sync(rows, mine[0], key, now)
	except (OSError, KitError) as ex:
		print(f"WARNING: could not update decision export settings: {ex}", file=sys.stderr)

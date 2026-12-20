"""Validate question topics and export their recorded decisions to Markdown."""
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid
from smk.base.errors import KitError


def topic_arg(value):
	"""Return a single-line topic label. An empty label removes the topic."""
	if not isinstance(value, str) or len(value.strip()) > 120 or len(value.splitlines()) > 1 or "\0" in value:
		raise KitError("Topic must be a single line of up to 120 characters.")
	return value.strip()


def _literal(text):
	"""Escape Markdown punctuation that could turn a topic or message into active markup."""
	return re.sub(r"([\\`*_{}\[\]<>()#+.!|&~>=-])", r"\\\1", text)


def _decisions(threads, topic, project):
	"""Render answered turns with their prompts, omitting pending turns and supersession notices."""
	lines = ["# Decisions for " + _literal(topic), "", "Project " + _literal(project)]
	count = 0
	for n, thread in sorted(threads.items()):
		prompt = None
		titled = False
		for message in thread["messages"]:
			if message.get("superseded"):
				continue
			if message["side"] == thread["starter"]:
				prompt = message
				continue
			if prompt is None:
				continue
			if not titled:
				lines.extend(("", f"## Q{n} " + _literal(thread["title"])))
				titled = True
			lines.extend(("", "**Question**", ""))
			lines.extend("> " + _literal(line) for line in prompt["text"].splitlines())
			label = "Decision" + (" · " + _literal(message["time"]) if message["time"] else "")
			lines.extend(("", "**" + label + "**", ""))
			lines.extend("> " + _literal(line) for line in message["text"].splitlines())
			count += 1
			prompt = None
	if not count:
		lines.extend(("", "No decisions recorded yet."))
	return "\n".join(lines) + "\n", count


def _key(thread):
	"""Match the dashboard's grouping by project and topic label."""
	if thread and thread.get("topic"):
		return (thread.get("project_id") or thread["project"] or
		        M.P.home_project_name(M.PROJECT, M.CONFIG), thread["topic"])


def _root(project):
	"""Resolve a topic's registered project, or the home folder in single-project mode."""
	try:
		return Path(M.PROJECTS.folder(project) if M.PROJECTS else M.PROJECT)
	except ValueError as ex:
		raise OSError(str(ex)) from ex


def _threads(events=None):
	"""Merge archive and active threads, preferring active copies during an archive write."""
	ledger = M._submod("ledger")
	threads = ledger.question_threads(ledger.archived_question_events())
	threads.update(ledger.question_threads(ledger.ledger_events(False) if events is None else events))
	return threads


def _group(threads, key):
	"""Select all conversations sharing a project and topic label."""
	return {qid: thread for qid, thread in threads.items() if _key(thread) == key}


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
	ledger = M._submod("ledger")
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
	group = _group(threads, (project, topic))
	markdown, count = _decisions(group, topic, project)
	root, stem = _root(project), f"decisions-Q{min(group)}"
	number = 1
	while True:
		path = root / _filename(stem, number)
		try:
			handle = path.open("x", encoding="utf-8", newline="\n")
		except FileExistsError:
			number += 1
			continue
		try:
			with handle:
				handle.write(markdown)
		except OSError:
			path.unlink(missing_ok=True)
			raise
		return {"path": path.name, "decisions": count, "message": f"Exported {count} decisions to {path.name}"}


def state_path():
	"""Keep export settings beside the ledger shared by its writers."""
	return M.ledger_path() + ".decision-exports.json"


def _load():
	"""Read a snapshot of the topic settings and preserve unreadable state."""
	status, rows, reason = M.PC.state_files().load_json(state_path(), dict)
	if status == "missing":
		return {}
	if status != "ok":
		raise OSError(reason)
	for record in rows.values():
		if (not isinstance(record, dict)
		        or not re.fullmatch(r"decisions-Q[0-9]+", str(record.get("stem")))
		        or not re.fullmatch(re.escape(record["stem"]) + r"(?:-[0-9]+)?\.md", str(record.get("path")))
		        or not re.fullmatch(r"[0-9a-f]{32}", str(record.get("token")))):
			raise OSError("Invalid decision export settings")
	return rows


def _save(rows):
	"""Publish settings to dashboard readers in one atomic write."""
	M.P.write_atomic(state_path(), json.dumps(rows, ensure_ascii=False) + "\n")


def _index(key):
	"""Encode a project and label without ambiguity in the settings file."""
	return json.dumps(key, ensure_ascii=False)


def _status(record, preview="", warning=""):
	"""Expose the filename and latest warning without exposing the ownership token."""
	return {"enabled": bool(record.get("enabled")), "path": record.get("path", preview),
	        "warning": record.get("warning", warning)}


def statuses(threads):
	"""Return export controls for a question snapshot, with suggested names for new exports."""
	keys = {n: key for n, thread in threads.items() if (key := _key(thread))}
	if not keys:
		return {}
	try:
		rows, warning = _load(), ""
	except OSError as ex:
		rows, warning = {}, f"Could not read decision export settings: {ex}"
	lowest = {}
	if any(_index(key) not in rows for key in keys.values()):
		ledger = M._submod("ledger")
		archived = ledger.question_threads(ledger.archived_question_events())
		for n, thread in archived.items():
			if n not in threads and (key := _key(thread)):
				lowest[key] = min(n, lowest.get(key, n))
	for n, key in keys.items():
		lowest[key] = min(n, lowest.get(key, n))
	return {n: _status(rows.get(_index(key), {}), _filename(f"decisions-Q{lowest[key]}"), warning)
	        for n, key in keys.items()}


def show(n):
	"""Describe an enabled export for q-show."""
	try:
		rows = _load()
	except OSError as ex:
		return f"Could not read decision export settings: {ex}"
	key = _key(_threads().get(n)) if rows else None
	record = rows.get(_index(key), {}) if key else {}
	if record.get("enabled"):
		message = "Export decisions: on · " + record["path"]
		return message + (" · " + record["warning"] if record.get("warning") else "")
	return ""


def _publish(path, data, marker, replace):
	"""Write a synced sibling and replace only an owned file or publish to a free name."""
	fd, tmp = tempfile.mkstemp(prefix=".decisions-", dir=path.parent)
	try:
		with os.fdopen(fd, "wb") as handle:
			handle.write(data)
			handle.flush()
			os.fsync(handle.fileno())
		if replace:
			owned, current = _existing(path, marker)
			if not owned:
				raise FileExistsError(path)
			if current is not None:
				M.P.replace_retry(tmp, path)
				return
		if not M.PC.move_exclusive(tmp, path, atomic=True):
			raise FileExistsError(path)
	finally:
		Path(tmp).unlink(missing_ok=True)


def _existing(path, marker):
	"""Check ownership before reading content. Links and special files are always foreign."""
	try:
		if not stat.S_ISREG(path.lstat().st_mode):
			return False, None
		with M.P.open_retry(path, "rb") as handle:
			if handle.read(len(marker)) != marker:
				return False, None
			return True, marker + handle.read()
	except FileNotFoundError:
		return True, None


def _sync(rows, key, group):
	"""Refresh one enabled export, remembering its filename and any recoverable error."""
	record = rows[_index(key)]
	project, topic = key
	markdown, count = _decisions(group, topic, project)
	marker = f"<!-- session-master-kit decision export {record['token']} -->\n".encode()
	data = marker + b"> This file is generated by Session Master Kit and will be overwritten.\n\n" + markdown.encode("utf-8")
	warning = ""
	try:
		root = _root(project)
		number = 2
		while True:
			path = root / record["path"]
			owned, current = _existing(path, marker)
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
				if name != record["path"] and not os.path.lexists(root / name):
					break
			record["path"] = name
			_save(rows)
	except OSError as ex:
		warning = f"Could not write {record['path']}: {ex}"
	if record.get("warning", "") != warning:
		record["warning"] = warning
		_save(rows)
	return count


def set_auto(n, enabled, revision=None):
	"""Set one topic's automatic export and return the saved checkbox state."""
	return _write_locked(lambda: _set_auto(n, enabled, revision))


def _set_auto(n, enabled, revision):
	"""Save the ownership record before publishing the first version of the file."""
	threads = _threads()
	key = _select(threads, n, revision)
	group = _group(threads, key)
	rows = _load()
	index = _index(key)
	stem = f"decisions-Q{min(group)}"
	count = 0
	if enabled:
		record = rows.setdefault(index, {"stem": stem, "path": _filename(stem), "token": uuid.uuid4().hex})
		record["enabled"] = True
		_save(rows)
		count = _sync(rows, key, group)
	elif index in rows:
		rows[index].update(enabled=False, warning="")
		_save(rows)
	info = _status(rows.get(index, {}), _filename(stem))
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
		after = _threads([*events, *saved])
		previous = M._submod("ledger").question_threads(events)
		affected = set()
		for n in sorted(ids):
			old, new = _key(previous.get(n)), _key(after.get(n))
			affected.update(key for key in (old, new) if key)
			# An edit to a new label renames the topic when no other conversation retains it.
			if (old and new and old != new and old[0] == new[0] and _index(old) in rows and _index(new) not in rows
			        and not _group(after, old) and len(_group(after, new)) == 1):
				rows[_index(new)] = rows.pop(_index(old))
				_save(rows)
		for key in sorted(affected):
			if rows.get(_index(key), {}).get("enabled"):
				_sync(rows, key, _group(after, key))
	except OSError as ex:
		print(f"WARNING: could not update decision export settings: {ex}", file=sys.stderr)

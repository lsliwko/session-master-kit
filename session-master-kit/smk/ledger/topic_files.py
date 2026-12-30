"""Rendering, ownership and publication of decision exports for one master."""
import contextlib
import errno
import os
from pathlib import Path
import re
import stat
import uuid
from smk.project import names


def _literal(text):
	"""Escape Markdown punctuation that could turn a topic or message into active markup."""
	return re.sub(r"([\\`*_{}\[\]<>()#+.!|&~>=-])", r"\\\1", text)


def decisions(threads, topic, project, heading):
	"""Render answered turns with their prompts, omitting pending turns and supersession notices."""
	lines = ["# Decisions for " + _literal(topic), "", "Project " + _literal(heading(threads, project))]
	count = 0
	for n, thread in sorted(threads.items()):
		prompt = None
		titled = False
		for message in thread["messages"]:
			if message.get("superseded") or message.get("followup"):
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
			for choice in prompt.get("proposed_answers", ()):
				option = "(" + choice["id"] + ") " + choice["text"]
				lines.extend("> " + _literal(line) for line in option.splitlines())
			label = "Decision" + (" · " + _literal(message["time"]) if message["time"] else "")
			lines.extend(("", "**" + label + "**", ""))
			lines.extend("> " + _literal(line) for line in message["text"].splitlines())
			count += 1
			prompt = None
	if not count:
		lines.extend(("", "No decisions recorded yet."))
	return "\n".join(lines) + "\n", count


def project_root(master, project):
	"""Resolve a topic's registered project, or the home folder in single-project mode."""
	try:
		return Path(master.PROJECTS.folder(project) if master.PROJECTS else master.PROJECT)
	except ValueError as ex:
		raise OSError(str(ex)) from ex


def decision_folder(master, project):
	"""The project root and the folder its decision files go to."""
	root = Path(os.path.normpath(project_root(master, project)))
	docs = Path(master.PROJECTS.place(project, "docs")) if master.PROJECTS else root / "docs"
	return root, Path(os.path.normpath(docs / "decisions"))


def prepare(master, project):
	"""Create the decision folder of an existing project, never inside another project's folder."""
	root, folder = decision_folder(master, project)
	if not root.is_dir():
		raise FileNotFoundError(f"Project folder not found: {root}")
	owner = master.PROJECTS.on_disk(str(folder)) if master.PROJECTS else None	# links and other spellings resolved
	if owner not in (None, project):
		raise PermissionError(f"Decision folder {folder} lies in the project {owner}")
	folder.mkdir(parents=True, exist_ok=True)
	return root, folder


def relative(root, path):
	"""PATH relative to the project root when inside it, else absolute."""
	return (path.relative_to(root) if path.is_relative_to(root) else path).as_posix()


def target(master, project, name):
	"""The path a write of NAME goes to, as shown."""
	try:
		root, folder = decision_folder(master, project)
	except OSError:
		return name
	return relative(root, folder / name)


def _marker(token):
	"""The first line that makes a continuous export the kit's own."""
	return f"<!-- session-master-kit decision export {token} -->\n".encode()


def ours(master, path, marker):
	"""True when PATH is a file that carries MARKER; an unreadable file is not ours."""
	try:
		owned, current = existing(master, path, marker)
	except OSError:
		return False
	return owned and current is not None


def shown(master, project, record, name):
	"""The path of an export: the root copy an earlier version wrote while it is the only one, else the decisions folder."""
	try:
		root, folder = decision_folder(master, project)
	except OSError:
		return name
	path = folder / name
	if record and not record.get("moved"):
		marker, old = _marker(record["token"]), root / record.get("old", name)
		if not ours(master, path, marker) and ours(master, old, marker):
			path = old
	return relative(root, path)


def staging(master, folder):
	"""Where a file is built before it is published: the state folder, outside the repos; when that is on another volume the temporary
	folder of the project that holds FOLDER, and FOLDER itself outside every project."""
	try:
		if os.stat(master.STATE).st_dev == folder.stat().st_dev:
			return Path(master.STATE)
	except OSError:
		pass
	place = master.PC.TEMP_PLACE and master.PC.TEMP_PLACE(folder / "x")
	return Path(place) if place else folder


def sweep(master, folder):
	"""Remove the unpublished files of writers that were stopped. Writers hold the ledger lock, so none of them is in use."""
	for place in (folder, staging(master, folder)):
		for left in place.glob(".decisions-export-*.tmp"):
			with contextlib.suppress(OSError):
				left.unlink()


def publish(master, path, data, marker, replace, mode=0o600, linkless=False, place=None):
	"""Write a synced staging file (in PLACE, else in staging()) and replace only an owned file or publish to a free name."""
	tmp = (place or staging(master, path.parent)) / f".decisions-export-{uuid.uuid4().hex}.tmp"
	try:
		with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as handle:
			handle.write(data)
			handle.flush()
			os.fsync(handle.fileno())
		if replace:
			owned, current = existing(master, path, marker)
			if not owned:
				raise FileExistsError(path)
			if current is not None:
				master.P.replace_retry(str(tmp), path)
				return
		try:
			moved = master.PC.move_exclusive(str(tmp), path, atomic=True)
		except OSError:
			if not linkless:
				raise
			# No hard links here: rename the whole file to the name that is still free (kit writers hold the ledger lock).
			moved = not os.path.lexists(path)
			if moved:
				master.P.replace_retry(str(tmp), path)
		if not moved:
			raise FileExistsError(path)
	except OSError as ex:
		if place or errno.EXDEV not in (ex.errno, getattr(ex.__cause__, "errno", None)):
			raise
		# One volume mounted twice: links and renames stop at the mount, so the file is built beside its target.
		publish(master, path, data, marker, replace, mode, linkless, path.parent)
	finally:
		tmp.unlink(missing_ok=True)


def existing(master, path, marker):
	"""Check ownership before reading content. Links and special files are always foreign."""
	try:
		if not stat.S_ISREG(path.lstat().st_mode):
			return False, None
		with master.P.open_retry(path, "rb") as handle:
			if handle.read(len(marker)) != marker:
				return False, None
			return True, marker + handle.read()
	except FileNotFoundError:
		return True, None


def earlier(master, label, key, root, moved):
	"""The folders, with their project, that can hold an earlier copy of an export of the topic KEY stored under LABEL."""
	places = [] if moved else [(root, key[0])]
	if master.PROJECTS and label not in ("home", key[0]) and names.of(master.CONFIG, master.PROJECT).find(label):
		# Stored under a name: written while the project had no folder of its own, so into what is another project's folder now.
		places += [(place, other) for other in master.PROJECTS.rows if other != key[0] for place in decision_folder(master, other)]
	return places


def retire(master, path, record, places, key, groups):
	"""Remove the earlier copy the record names from PLACES, once the file at PATH is written. Return a warning when one has to stay."""
	marker = _marker(record["token"])
	for place, project in places:
		old = place / record["old"]
		try:
			# samefile: a decision folder that links back to the root must keep its file.
			if not ours(master, old, marker) or old.samefile(path):
				continue
			if project != key[0]:
				read = names.of(master.CONFIG, master.PROJECT).read
				if any(read(thread["project"]) == read(key[0]) for thread in groups.get((project, key[1]), {}).values()):
					return f"The old export {old} stays while questions of this topic are stored in the project {project}."
			old.unlink()
		except OSError as ex:
			return f"Could not remove the old export in {place}: {ex}"
	del record["old"]
	record["moved"] = True
	return ""

"""One short file per finished task in its project: <task-outcomes folder>/YYYY-MM/T<n>-<title>.md (setting `tooling.task_outcomes`,
default off; `"task_outcomes": false` in projects.KEY leaves one project out).

The ledger stays the record, the file is a copy for the readers of the repo: a file that cannot be written gives one warning and never
stops the command. A file is only added to, never rewritten, so text written into it by hand stays. When the task gets another project, its
file moves there."""
import contextlib
import glob
import os
import re
import sys
import unicodedata

from smk.base import side_files, timefmt
from smk.base import platform_compat as PC
from smk.ledger import host, places, revisions, store
from smk.project import folders

NOT_RECORDED = "Not recorded."


def _on():
	"""False when the outcome files are off or the ledger in use is not the configured one: a copy in a test must not write into the projects."""
	tooling = host.up("TOOLING")
	return bool(tooling.get("task_outcomes")) and os.path.abspath(places.ledger_path()) == os.path.abspath(places.configured_ledger(host.up("REPO"), tooling))


def _folder(key, record):
	"""The task-outcomes folder of the project KEY, or None when that project is left out."""
	if record.registry and record.registry.rows[record.registry.require(key)].get("task_outcomes") is False:
		return None
	root = record.registry.folder(key) if record.registry else record.path
	if not os.path.isdir(root):
		raise OSError("no folder " + root)
	return folders.folder(key, "task-outcomes", record)


def _name(n, title):
	"""File name of task N: its number and up to 48 plain characters of TITLE."""
	plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
	words = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:48].strip("-")
	return "T%d%s.md" % (n, "-" + words if words else "")


def _inside(path, key, record):
	"""PATH, when no link on its way leads out of the folder of project KEY; else ValueError."""
	return folders.place_below(record.registry.folder(key) if record.registry else record.path, path, "the outcome file")


def _file(folder, n):
	"""The file of task N in any month below FOLDER, or None. Temp files of killed writers go away."""
	for month in glob.glob(os.path.join(glob.escape(folder), "[0-9]*-[0-9]*")):
		if os.path.isdir(month) and not os.path.islink(month):
			side_files.clean_temps(month)
	found = [p for p in glob.glob(os.path.join(glob.escape(folder), "*", "T%d*.md" % n)) if re.fullmatch(r"T%d(-.*)?\.md" % n, os.path.basename(p))]
	return min(found, default=None)


def _elsewhere(n, key, record):
	"""[(project, its task-outcomes folder, the file of task N there)] of the projects other than KEY that had the task before."""
	found = []
	for other in record.registry.rows:
		if other != key:
			with contextlib.suppress(ValueError):	# its folder is a link out of the project: the kit writes nothing there
				place = folders.folder(other, "task-outcomes", record)
				found.append((other, place, _file(place, n)))
	found = [row for row in found if row[2]]
	if found:	# such a file can also be one that the project made itself
		tasks = [row["put"]["T%d" % n] for row in revisions.history(places.ledger_path(), "T%d" % n)]
		had = {t.get("project_id", "home") for t in tasks if isinstance(t, dict)}
		found = [row for row in found if row[0] in had]
	return found


def _settled(n, record):
	"""(project KEY of task N, its folder or None, its file there or None), after moving the file here from a project that had the task before."""
	if not _on():
		return None, None, None
	key = store.project_ids(store.ledger_events(False)).get(("t", str(n)), "home") if record.registry else "home"
	folder = _folder(key, record)
	path = folder and _file(folder, n)
	for old, place, there in _elsewhere(n, key, record) if record.registry else ():
		if not folder:
			raise OSError("project %s has no outcome files; the one of its former project stays: %s" % (key, there))
		with open(_inside(there, old, record), "rb") as f:
			head, sign, rest = f.read().partition(b"\n## ")
		text = re.sub(rb"(?m)^- Project: [^\r\n]*", lambda m: b"- Project: " + record.registry.rows[key]["name"].encode("utf-8"), head) + sign + rest
		if path:	# both projects have one
			with open(path, "rb") as f:
				text = f.read() + b"\n" + text
		path = _inside(path or os.path.join(folder, os.path.relpath(there, place)), key, record)
		os.makedirs(os.path.dirname(path), exist_ok=True)
		PC.state_files().write_file(path, text)
		os.remove(there)
	return key, folder, path


def _agents(n):
	"""The registered agents of task N with their status files, as one text."""
	rows = [e for e in host.read_registry() if e.get("kind") == "agent" and str(n) in {str(x) for x in e.get("tasks") or []}] if host.read_registry else []
	return ", ".join(dict.fromkeys("%s (%s)" % (e.get("agent"), e["status"]) if e.get("status") else str(e.get("agent")) for e in rows))


def _write(n, make):
	"""Add the text make(True when the file is new, project name) to the file of task N. One warning when that fails."""
	try:
		record = host.up("PROJECT_RECORD")
		key, folder, path = _settled(n, record)
		if not folder:
			return
		name, text = make(path is None, record.registry.rows[key]["name"] if record.registry else record.name)
		if path is None:
			if name is None:
				return
			path, old = _inside(os.path.join(folder, name), key, record), b""
			os.makedirs(os.path.dirname(path), exist_ok=True)
		else:
			with open(_inside(path, key, record), "rb") as f:
				old = f.read()
		PC.state_files().write_file(path, old + text.encode("utf-8"))
	except Exception as ex:	# the task is closed in the ledger: this copy must not turn that into a failed command
		print("WARNING: no outcome file for T%d: %s" % (n, ex), file=sys.stderr)


def finished(n, title, date, text, outcome=None, checks=None, left=None):
	"""Write what task N changed (TEXT), its CHECKS and what is LEFT open into its file; a task closed for another reason gets none."""
	if outcome not in (None, "done", "failed"):
		return
	date = date if re.fullmatch(r"\d{4}-\d\d-\d\d", date or "") else timefmt.format_local(fmt="%Y-%m-%d")

	def make(new, project):
		"""The name of a new file and the text to add."""
		state = "Failed" if outcome == "failed" else "Finished"
		agents = _agents(n)
		head = "# T%d %s\n\n- Project: %s\n" % (n, " ".join(title.split()), project) if new else ""
		body = ("- %s: %s\n" % (state, date) if new else "\n## %s again: %s\n\n" % (state, date)) + ("- Agents: %s\n" % agents if agents else "")
		mark = "##" if new else "###"
		for name, value in (("What changed", text), ("Checks", checks), ("Open", left)):
			body += "\n%s %s\n\n%s\n" % (mark, name, (value or "").strip() or NOT_RECORDED)
		return "%s/%s" % (date[:7], _name(n, title)), head + body
	_write(n, make)


def reopened(n, reason):
	"""Note in the file of task N, when it has one, that the task is open again."""
	_write(n, lambda new, project: (None, "\n## Reopened: %s\n\n%s\n" % (timefmt.format_local(fmt="%Y-%m-%d"), (reason or "").strip() or NOT_RECORDED)))


def moved(n):
	"""Bring the file of task N along after the task got another project."""
	try:
		_settled(n, host.up("PROJECT_RECORD"))
	except Exception as ex:	# the ledger has the new project: this copy must not turn that into a failed command
		print("WARNING: the outcome file of T%d is not moved: %s" % (n, ex), file=sys.stderr)

"""Places of the ledger and of its two markdown views."""
import os
import re
import shlex
from smk.base.errors import KitError
from smk.ledger import host
from smk.project import folders


def configured_ledger(project, tooling, questions=None):
	"""Resolve a project's ledger without inheriting the serving dashboard's environment overrides."""
	path = tooling.get("ledger_file")
	if path:
		return os.path.join(project, os.path.expanduser(path))
	if not questions:
		questions = os.path.join(project, os.path.expanduser(tooling.get("questions_file", "docs/open-questions.md")))
	return os.path.join(os.path.dirname(questions), "ledger.jsonl")


def ledger_path():
	"""Return the ledger file: $MASTER_LEDGER_FILE, else tooling `ledger_file`, else ledger.jsonl next to the questions file."""
	p = os.environ.get("MASTER_LEDGER_FILE")
	if p:
		return p
	return configured_ledger(host.up("REPO"), host.up("TOOLING"), os.environ.get("MASTER_QUESTIONS_FILE"))


def ledger_mode():
	"""Protect unconverted views, and the entries of every project after the ledger was lost, from a new ledger."""
	problem = missing_ledger()
	if problem:
		raise KitError(problem)
	return True


def missing_ledger():
	"""One line with the way out when the ledger is missing and a new one would lose entries, else None."""
	if os.path.exists(ledger_path()):
		return None
	return lost_ledger() or ("Missing project ledger (%s). Run the installer to migrate existing tasks and questions." % rel_repo(ledger_path())
	                         if has_lists() else None)


def lost_ledger():
	"""The line of missing_ledger() when a project has a history copy or a list with entries that no import of the home's Markdown
	brings back, else None. Always None without the project copies and with a sandbox ledger."""
	from smk.ledger import store
	path, record = ledger_path(), _record()
	if record is None or not store._copies_on(path):
		return None
	from smk.ledger import views	# not in a stand-alone script
	copies, lists = [], []
	for key in record.registry.rows if record.registry else ("home",):
		files, history = folders.list_places(key, record)
		copies += _parts(history)
		lists += [file for kind, file in files.items() if file != named_list(kind) and views.is_list(kind, file) and views.has_entries(file)]
	if copies:
		old = [name for name in (path, path + ".history") if os.path.lexists(name)]
		return "Missing project ledger (%s). The history copies of the projects hold its entries: %srun `master.py ledger-copies --restore %s`." % (
			rel_repo(path), "move %s away and " % " and ".join(old) if old else "", shlex.quote(path))
	if lists:
		return "Missing project ledger (%s), and no project has a history copy. Put the ledger back from a backup. To begin a new one, first move these lists away: %s" % (
			rel_repo(path), ", ".join(lists))
	return None


def _parts(history):
	"""The parts of a history copy in the folder HISTORY; the folder itself when it cannot be read."""
	try:
		return [name for name in os.listdir(history) if re.fullmatch(r"history-\d{4,}\.jsonl", name)]
	except (FileNotFoundError, NotADirectoryError):
		return []
	except OSError:
		return [history]


def has_lists():
	"""True when a list of the home stands at its place, or at the place that `tooling` names when "folders" moves the lists. There, and
	at the place that "folders" gives, a file of the project's own is none."""
	for kind in LIST_VARIABLES:
		moved = None if os.environ.get(LIST_VARIABLES[kind]) or _sandbox() else _moved_list(kind)
		if moved is None:
			if os.path.exists(import_list(kind)):
				return True
			continue
		from smk.ledger import views	# not in a stand-alone script
		if any(views.is_list(kind, path) or path != moved and views.has_entries(path) for path in {moved, import_list(kind)}):
			return True
	return False


LIST_VARIABLES = {"q": "MASTER_QUESTIONS_FILE", "t": "MASTER_TASKS_FILE"}


def named_list(kind):
	"""The home's list KIND where the `tooling` settings name it."""
	field, default = {"q": ("questions_file", "docs/open-questions.md"), "t": ("tasks_file", "docs/open-tasks.md")}[kind]
	return os.path.join(host.up("REPO"), os.path.expanduser(host.up("TOOLING").get(field, default)))


def import_list(kind):
	"""The Markdown from which a first ledger is made: a list that "folders" moves is still at its former place then."""
	return os.environ.get(LIST_VARIABLES[kind]) or (_moved_list(kind) if _sandbox() else None) or named_list(kind)


def q_path():
	"""Return the questions markdown file ($MASTER_QUESTIONS_FILE, else the place of the list)."""
	return os.environ.get("MASTER_QUESTIONS_FILE") or _moved_list("q") or named_list("q")


def _sandbox():
	"""True when the project copies are on but a variable names another ledger: no list of a project belongs to it."""
	from smk.ledger import store
	return bool(host.up("TOOLING").get("project_history")) and not store._copies_on(ledger_path())


def _record():
	"""The Project record of the home, None in a stand-alone script, which gives the settings only."""
	try:
		record = host.get("PROJECT_RECORD")
	except RuntimeError:
		return None
	return record if record is not None and record.path == host.up("REPO") else None


def _moved_list(kind):
	"""With the project copies on, the home's list KIND where `tooling` does not name it: beside a sandbox ledger, or where the home's own
	"folders" setting moves it. Else None."""
	if not host.up("TOOLING").get("project_history"):
		return None
	if _sandbox():
		return os.path.abspath(ledger_path()) + "." + folders.LISTS[kind]
	record = _record()
	if record is None or "tasks" not in (record.config.get("folders") or {}):
		return None
	try:
		return folders.list_file("home", kind, record)
	except ValueError:
		return None


def rel_repo(path):
	"""Path relative to the repo for messages; the absolute path when it is on another drive (Windows relpath raises ValueError)."""
	try:
		return os.path.relpath(path, host.up("REPO"))
	except ValueError:
		return os.path.abspath(path)


def t_path():
	"""Return the tasks markdown file ($MASTER_TASKS_FILE, else the place of the list)."""
	return os.environ.get("MASTER_TASKS_FILE") or _moved_list("t") or named_list("t")

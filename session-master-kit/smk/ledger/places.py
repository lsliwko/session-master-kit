"""Places of the ledger and of its two markdown views."""
import os
from smk.base.errors import KitError
from smk.ledger import host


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
	"""Protect unconverted views until installation has migrated the project."""
	if not os.path.exists(ledger_path()) and (os.path.exists(q_path()) or os.path.exists(t_path())):
		raise KitError("Missing project ledger. Run the installer to migrate existing tasks and questions.")
	return True


def q_path():
	"""Return the questions markdown file ($MASTER_QUESTIONS_FILE or tooling `questions_file`)."""
	return os.environ.get("MASTER_QUESTIONS_FILE") or os.path.join(
		host.up("REPO"), os.path.expanduser(host.up("TOOLING").get("questions_file", "docs/open-questions.md")))


def rel_repo(path):
	"""Path relative to the repo for messages; the absolute path when it is on another drive (Windows relpath raises ValueError)."""
	try:
		return os.path.relpath(path, host.up("REPO"))
	except ValueError:
		return os.path.abspath(path)


def t_path():
	"""Return the tasks markdown file ($MASTER_TASKS_FILE or tooling `tasks_file`)."""
	return os.environ.get("MASTER_TASKS_FILE") or os.path.join(
		host.up("REPO"), os.path.expanduser(host.up("TOOLING").get("tasks_file", "docs/open-tasks.md")))

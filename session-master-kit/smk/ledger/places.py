"""Places of the ledger and of its two markdown views."""
import os
from smk.base.errors import KitError
from smk.ledger import host


def ledger_path():
	"""Return the ledger file: $MASTER_LEDGER_FILE, else tooling `ledger_file`, else ledger.jsonl next to the questions file."""
	p = os.environ.get("MASTER_LEDGER_FILE")
	if p:
		return p
	rel = host.up("TOOLING").get("ledger_file")
	if rel:
		return rel if os.path.isabs(rel) else os.path.join(host.up("REPO"), rel)
	return os.path.join(os.path.dirname(q_path()), "ledger.jsonl")


def ledger_mode():
	"""Protect unconverted views until installation has migrated the project."""
	if not os.path.exists(ledger_path()) and (os.path.exists(q_path()) or os.path.exists(t_path())):
		raise KitError("Missing project ledger. Run the installer to migrate existing tasks and questions.")
	return True


def q_path():
	"""Return the questions markdown file ($MASTER_QUESTIONS_FILE or tooling `questions_file`)."""
	return os.environ.get("MASTER_QUESTIONS_FILE") or os.path.join(host.up("REPO"), host.up("TOOLING").get("questions_file", "docs/open-questions.md"))


def rel_repo(path):
	"""Path relative to the repo for messages; the absolute path when it is on another drive (Windows relpath raises ValueError)."""
	try:
		return os.path.relpath(path, host.up("REPO"))
	except ValueError:
		return os.path.abspath(path)


def t_path():
	"""Return the tasks markdown file ($MASTER_TASKS_FILE or tooling `tasks_file`)."""
	return os.environ.get("MASTER_TASKS_FILE") or os.path.join(host.up("REPO"), host.up("TOOLING").get("tasks_file", "docs/open-tasks.md"))

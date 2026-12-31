"""The names the ledger reads from the layers above it (project record, locks, inbox, plugin events, optional file modules).

The entry file `ledger.py` registers one resolver; the ledger asks for a name when it needs it, so the package imports nothing from a higher layer."""

import sys
from contextlib import contextmanager
from contextvars import ContextVar

from smk.base.errors import KitError

_read_scope = ContextVar("ledger_read_scope", default={})
question_settled = ContextVar("question_settled", default=None)
_posts = ContextVar("ledger_answer_posts", default=None)	# Q681 3: the inbox posts of one author answer, sent as one message
_resolver = None
_loader = None
provider_usable = check_message = message_reminders = read_registry = None


def register(resolver, usable=None, check=None, reminders=None, registry=None):
	"""Register master name lookup and callbacks for quota checks, agent messages and registry reads."""
	global _resolver, provider_usable, check_message, message_reminders, read_registry
	_resolver = resolver
	provider_usable, check_message, message_reminders = usable, check, reminders
	read_registry = registry


@contextmanager
def read_scope(**values):
	"""Resolve project-specific replay inputs for this request without changing the host of concurrent readers."""
	token = _read_scope.set(values)
	try:
		yield
	finally:
		_read_scope.reset(token)


def up(name):
	"""The current value of the master name NAME."""
	scope = _read_scope.get()
	if name in scope:
		return scope[name]
	if _resolver is None:
		raise RuntimeError("the ledger has no host: load it through ledger.py")
	return _resolver(name)


def scoped(name):
	"""The value that `read_scope` gives NAME for this request, else None."""
	return _read_scope.get().get(name)


def get(name, default=None):
	"""The value of the master name NAME, DEFAULT when master has no such name."""
	try:
		return up(name)
	except AttributeError:
		return default


def has(name):
	"""True when master has the name NAME."""
	try:
		up(name)
	except AttributeError:
		return False
	return True


_WARNED = set()


def project_names():
	"""The stored project names (smk.project.names.Names) of this project, or None without a list or without a host."""
	try:
		config = get("CONFIG")
	except RuntimeError:
		return None
	if not config or not (config.get("projects") or "project_aliases" in config):
		return None
	from smk.project import names
	listed = names.of(config, up("PROJECT"))
	if listed and listed.problems:
		line = "session-master.json: project list: " + "; ".join(listed.problems)
		if line not in _WARNED:
			_WARNED.add(line)
			sys.stderr.write(line + "\n")
	return listed


def progress_plugin():
	"""Return the enabled progress implementation selected by the host, if available."""
	return next((r["task_progress"] for r in get("load_plugins", list)()
	             if r.get("state") == "loaded" and "task_progress" in r), None)


def module_loader():
	"""Return this ledger's master loader, including any caller replacement."""
	return up("_submod")


def submod(name):
	"""Load a file module by name for callers of the old host API."""
	return module_loader()(name)


def set_loader(loader):
	"""Set LOADER, a function that imports the module `smk.ledger.NAME` of this copy of the package and returns it."""
	global _loader
	_loader = loader


class _Lazy:
	"""Stands for the module NAME of the package; the module is loaded when the first attribute is read."""

	def __init__(self, name):
		"""Remember NAME."""
		self._name = name

	def __getattr__(self, attr):
		"""Load the module and return its attribute ATTR."""
		mod = _loader(self._name) if _loader is not None else __import__("smk.ledger." + self._name, fromlist=["x"])
		return getattr(mod, attr)


def lazy(name):
	"""The module NAME of the package, loaded on first use (a command that never needs it does not read the file)."""
	return _Lazy(name)


@contextmanager
def one_post():
	"""Collect the inbox posts made while one author answer is saved (answer notice, released tasks, plugins) and send them as
	ONE post at the end: per project, the first sender, the texts joined, the first answer id. Nested scopes join the outer one."""
	if _posts.get() is not None:
		yield
		return
	box = []
	token = _posts.set(box)
	try:
		yield
	finally:
		send_posts()
		_posts.reset(token)


def send_posts():
	"""Send what `one_post` has collected so far; later posts of the scope make a second message."""
	box = _posts.get() or []
	token = _posts.set(None)
	try:
		groups = {}
		for p in box:
			groups.setdefault(p["project_id"], []).append(p)
		for project, posts in groups.items():
			first = posts[0]
			texts = [p["text"] if p["sender"] == first["sender"] else "[%s] %s" % (p["sender"], p["text"]) for p in posts]
			try:
				up("post")(first["sender"], " | ".join(dict.fromkeys(texts)), quiet=all(p["quiet"] for p in posts), project_id=project,
				           answer_id=next((p["answer_id"] for p in posts if p["answer_id"]), None))
			except (OSError, KitError) as ex:
				print(f"Answer saved. Inbox notification unavailable: {ex}", file=sys.stderr)
	finally:
		box.clear()
		_posts.reset(token)


def settled():
	"""The message is saved, its result printed and the master told: a waiting page is answered now, the lists follow."""
	tell = question_settled.get()
	if tell:
		send_posts()
		tell()


def collect_post(sender, text, quiet, project_id, answer_id):
	"""True when an answer scope is open: the post is kept for its one message instead of being written now."""
	box = _posts.get()
	if box is None:
		return False
	box.append({"sender": sender, "text": text, "quiet": quiet, "project_id": project_id, "answer_id": answer_id})
	return True

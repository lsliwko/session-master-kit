"""Hooks from the session and agent code up to the plugin host: events, claim/status lines and brief pitfalls.

The entry file registers the host functions with register(); without a host (before it, or in a process that never loads plugins)
emit() and show() do nothing and lines() returns an empty list."""

_HOST = {}


def register(event=None, show=None, lines=None, commands=None, hook=None, complete=None, totals=None,
             nudge_rows=None, task_progress_api=None, services=None):
	"""Set callbacks for plugin events, display, commands, hooks, cleanup, usage totals, task loop services and master services."""
	_HOST.update(event=event, show=show, lines=lines, commands=commands, hook=hook, complete=complete, totals=totals,
	             nudge_rows=nudge_rows, task_progress_api=task_progress_api, services=services)


def nudge_rows(config, settings):
	"""Return resolved reminders, or no overrides when running without a host."""
	func = _HOST.get("nudge_rows")
	return func(config, settings) if func else []


def task_progress_api():
	"""Return the registered task loop API when available."""
	func = _HOST.get("task_progress_api")
	return func() if func else None


def services():
	"""Services of the master defined above the session layer (the dashboard, plugin services); empty without a host."""
	func = _HOST.get("services")
	return list(func()) if func else []


def emit(event, **fields):
	"""Send the plugin event EVENT with FIELDS to the host."""
	func = _HOST.get("event")
	if func:
		func(event, **fields)


def show(kind):
	"""Print the plugin lines of KIND ("claim", "status")."""
	func = _HOST.get("show")
	if func:
		func(kind)


def lines(kind, *args, **options):
	"""Plugin lines of KIND ("claim", "status", "pitfalls"), as a list."""
	func = _HOST.get("lines")
	return func(kind, *args, **options) if func else []


def commands():
	"""Names of the built-in commands (empty without a registered function: a plugin may not take these names)."""
	func = _HOST.get("commands")
	return func() if func else frozenset()


def run_hook(name):
	"""Run a hook by command name through the entry point."""
	return _HOST["hook"](name)


def complete(name):
	"""Notify the registered cleanup service after an agent finishes."""
	if _HOST.get("complete"):
		_HOST["complete"](name)


def token_totals_lines(stats, ledger, project_id, lo, hi):
	"""Render usage totals through the host's shared dashboard calculation."""
	return _HOST["totals"](stats, ledger, project_id, lo, hi)

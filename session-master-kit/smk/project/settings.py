"""Settings that an added project has of its own, under the names they have at the top level of the home's configuration.

SETTINGS is the one list. An added project has them in its entry `projects.KEY`; without one it gets the neutral default, never the value
of the home (INHERITED names the exceptions). A wrong value costs one warning line per process, never an error."""
import os
import re
import sys


def _busy_rule(rule):
	"""What is wrong with one "a demo is open" rule, or None."""
	if not isinstance(rule, dict) or "regex" not in rule:
		return 'has no "regex"'
	if rule.get("arg") is not None and type(rule["arg"]) is not int:
		return 'has an "arg" that is not a whole number'
	for name in ("regex", "exe"):
		if not _is_pattern(rule.get(name, "")):
			return 'has an "%s" that is not a regular expression' % name
	return None


def _busy(rules):
	"""(usable rules, problem or None) of the "a demo is open" rules RULES; a wrong rule does not cost the others."""
	if not isinstance(rules, (list, tuple)):
		return None, "expected a list of rules; none applies"
	problems = ["rule %d %s" % (n, wrong) for n, rule in enumerate(rules, 1) if (wrong := _busy_rule(rule))]
	return [rule for rule in rules if not _busy_rule(rule)], "; ".join(problems) + "; skipped" if problems else None


def _argv(value):
	"""(VALUE, None) for a program with its arguments or an empty list (off), else (None, problem)."""
	if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value) and (not value or value[0].strip()):
		return value, None
	return None, 'expected a program and its arguments as a list of texts, such as ["make", "-q"]; ignored'


def _is_pattern(text):
	"""True when TEXT is a regular expression."""
	try:
		re.compile(text)
	except (TypeError, re.error, OverflowError, RecursionError):
		return False
	return True


def _texts(value, patterns=False):
	"""(usable entries, problem or None) of a list of nonempty texts, with PATTERNS of regular expressions. A wrong entry does not cost the
	others; None when no usable one is left."""
	if not isinstance(value, (list, tuple)):
		return None, "expected a list of texts; the default applies"
	good = [v for v in value if isinstance(v, str) and v.strip() and (not patterns or _is_pattern(v))]
	if len(good) == len(value):
		return value, None
	return good or None, "%d of %d entries skipped: no %s" % (len(value) - len(good), len(value), "regular expression" if patterns else "text")


def _names(value):
	"""Like _texts; a single text is a list with one entry."""
	return _texts([value] if isinstance(value, str) else value)


def _env_names(value):
	"""Like _texts for exact names of environment variables."""
	if not isinstance(value, (list, tuple)):
		return None, "expected a list of variable names; none applies"
	good = [v for v in value if isinstance(v, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v)]
	return good, None if len(good) == len(value) else "%d of %d entries skipped: not an exact variable name" % (len(value) - len(good), len(value))


def _command(value):
	"""(VALUE, None) for a command line or a program with its arguments, else (None, problem)."""
	return _text(value) if isinstance(value, str) else _argv(value)


def _patterns(value):
	"""Like _texts for a list of regular expressions."""
	return _texts(value, patterns=True)


def _group(value):
	"""(VALUE, None) for a group of settings, else (None, problem)."""
	return (value, None) if isinstance(value, dict) else (None, "expected a group of settings { }; ignored")


def _text(value):
	"""(VALUE, None) for a text (empty = not set), else (None, problem)."""
	if isinstance(value, str) and (not value or value.strip()):
		return value or None, None
	return None, "expected a text; the default applies"


def _board_line(value):
	"""Like _text for a line whose only fields are {board} and {job}."""
	text, problem = _text(value)
	try:
		(text or "").format(board="", job="")
	except (LookupError, ValueError, AttributeError, TypeError):
		return None, "expected a line with no other fields than {board} and {job}; the line of the template applies"
	return text, problem


def _switch(value):
	"""(VALUE, None) for true or false (also 1 or 0), else (None, problem)."""
	return (value, None) if isinstance(value, int) and value in (0, 1) else (None, "expected true or false; the default applies")


def _gigabytes(value):
	"""(VALUE, None) for a number of GB (0 = off), else (None, problem)."""
	if type(value) in (int, float) and value >= 0:
		return value, None
	return None, "expected a number of GB; no limit applies"


def _git(value):
	"""(VALUE, None) for a git policy, else (None, problem)."""
	if value in ("read-only", "deny", "commit"):
		return value, None
	return None, 'expected "read-only", "deny" or "commit"; read-only applies'


def _folders(value):
	"""(VALUE, None) for a list of absolute folder paths, else (None, problem); one wrong entry drops the whole list."""
	if isinstance(value, (list, tuple)) and all(isinstance(v, str) and os.path.isabs(os.path.expanduser(v)) for v in value):
		return value, None
	return None, "expected a list of absolute folder paths; no repository is allowed"


def _wait_minutes(value):
	"""(VALUE, None) for minutes a batch waits, else (None, problem)."""
	if type(value) in (int, float) and 0 <= value <= 525600:
		return value, None
	return None, "expected a number of minutes; the default applies"


def _every(value):
	"""(VALUE, None) for the minutes between joint reviews (0 = at once, else a whole divisor of a day), else (None, problem)."""
	if type(value) is int and (value == 0 or value > 0 and 1440 % value == 0):
		return value, None
	return None, "expected 0 or a number of minutes that divides a day evenly; 60 applies"


def _review_group(value):
	"""(VALUE, None) for a limit of one review (changes, KB, files), else (None, problem)."""
	if type(value) is int and value > 0:
		return value, None
	return None, "expected a whole number above 0; the default applies"


def _score(value):
	"""(VALUE, None) for a minimum score (0 = none), else (None, problem)."""
	if type(value) in (int, float) and 0 <= value < float("inf"):
		return value, None
	return None, "expected a number of 0 or more; the default applies"


# name -> (value of an added project without it, check)
SETTINGS = {
	"tooling.busy": ((), _busy),
	"tooling.build_check": (None, _argv),
	"tooling.build_cmd": (None, _text),
	"tooling.install_board_line": (None, _board_line),
	"tooling.code_exts": (None, _texts),
	"tooling.skip_dirs": ((), _texts),
	"tooling.brief_write": (None, _switch),
	"private_marker": ("", _text),
	"disk_stop_gb": (None, _gigabytes),
	"master_only_commands": (None, _patterns),
	"protected_files": (None, _texts),
	"agent_env": (None, _env_names),
	"pitfalls": (None, _texts),
	"code_search": (None, _group),
	"doc_search": (None, _group),
	"messages.blocked_master_only": (None, _text),
	"messages.blocked_protected": (None, _text),
	"messages.brief_fill": (None, _text),
	"reread_guard.search_dir": (None, _text),
	"copies.test": (None, _command),
	"copies.ignore": (None, _names),
	"copies.keep_both": (None, _names),
	"copies.next": (True, _switch),
	"copies.merge_export": (False, _switch),
	"copies.hardlink_readonly": (None, _names),
	"batch.quiet_minutes": (10, _wait_minutes),
	"batch.max_minutes": (60, _wait_minutes),
	"batch.max_lines": (2000, _wait_minutes),
	"batch.review": (False, _switch),
	"batch.review_every_minutes": (60, _every),
	"batch.review_group": (4, _review_group),
	"batch.review_max_kb": (300, _review_group),
	"batch.review_max_files": (100, _review_group),
	"batch.auto_check": (True, _switch),
	"batch.check_test": (None, _command),
	"batch.check_minutes": (10, _wait_minutes),
}
# settings of the home only that the guards read; checked like those above
HOME_CHECKS = {"handover_file": (None, _text), "task_categories": (None, _texts), "question_categories": (None, _texts)}
HOME_CHECKS["questions.similar_min_score"] = (0.85, _score)	# suggestions of similar questions
HOME_CHECKS["git"] = ("read-only", _git)	# the home and projects.KEY
HOME_CHECKS["git_write_repos"] = ((), _folders)
INHERITED = ("tooling.brief_write",)	# a habit of the one master, no path or tool of the home: without an own value the home's applies
LISTS = ("master_only_commands", "protected_files", "pitfalls", "agent_env")	# read from the registry row
OTHER_NAME = {"tooling.pitfalls": "pitfalls", "tooling.template": "brief_template"}	# older fields of projects.KEY
# Settings that exist once, for the home, the machine or all agents. In projects.KEY they have no effect, so they are named.
HOME_ONLY = (
	"git_write_repos", "guard_whitelist", "project_name", "devices", "state_dir", "hard_rules_file", "handover_file", "start_load", "todo_file", "brief", "brief_hook",
	"brief_hook_exempt_types", "agent_ground_rules", "agent_sandbox", "agent_lean_start", "agent_kind_tiers", "agent_kind_efforts", "agent_api_keys", "general_settings",
	"master_model", "model_tiers", "gate_dirs", "gate_install_command", "gate_flag", "context_cap", "context_cap_hook", "main_context",
	"context_tuning", "end_by_name_check", "large_output_guard", "precompact_guard", "index_hints", "docs_first", "auto_reindex", "antigravity_shell_default", "feedback_ledger",
	"ollama_host", "backends", "helper_llm", "plugins", "plugin_command_log", "task_categories", "question_categories", "kind_aliases",
	"kind_categories", "questions_head", "tasks_head", "pricing", "report_dir", "report", "model_quality", "provider_quotas", "dashboard",
	"system_optimisations", "doc_keywords", "index_watch", "takeover_skills", "machine", "services", "task_loop", "recurring", "maintenance", "compression", "daily_check", "projects", "reviews",
	# fields of the group "tooling", written beside it
	"max_load", "max_heavy_agents", "agent_cache_dir", "keep_days", "watchdog_minutes", "status_dir", "briefs_dir")
_WARNED = set()


def _warn(where, problem):
	"""Write one line for a wrong setting, once per process."""
	line = "session-master: %s: %s\n" % (where, problem)
	if line not in _WARNED:
		_WARNED.add(line)
		sys.stderr.write(line)


def checked(name, value, where=""):
	"""The usable VALUE of the setting NAME (None = not set), else its neutral default after a warning that names WHERE + NAME."""
	default, check = SETTINGS.get(name) or HOME_CHECKS[name]
	if value is None:
		return default
	value, problem = check(value)
	if problem:
		_warn(where + name, problem)
	return default if value is None else value


def _lookup(entry, name):
	"""The raw value of the setting NAME in the configuration entry ENTRY, or None."""
	block, _, field = name.rpartition(".")
	values = entry.get(block) if block else entry
	return values.get(field) if isinstance(values, dict) else None


def check(key, entry):
	"""{name: value} of all SETTINGS of the added project KEY, whose entry `projects.KEY` is ENTRY. Wrong and unknown settings in it are named."""
	where = "projects.%s." % key
	for name in HOME_ONLY:
		if name in entry:
			_warn(where + name, "ignored; an added project does not have this setting")
	for block in dict.fromkeys(n.partition(".")[0] for n in SETTINGS if "." in n):
		values = entry.get(block)
		if values is not None and not isinstance(values, dict):
			_warn(where + block, "expected a group of settings { }; ignored")
		for field in values if isinstance(values, dict) else ():
			full = "%s.%s" % (block, field)
			if full in OTHER_NAME:
				_warn(where + full, "ignored; a project has this setting as %s%s" % (where, OTHER_NAME[full]))
			elif full not in SETTINGS:
				_warn(where + full, "ignored; an added project does not have this setting")
	return {name: checked(name, _lookup(entry, name), where) for name in SETTINGS}


def usable(key, entry):
	"""Copy of ENTRY (`projects.KEY`) for the registry: LISTS hold usable entries only; one without any is left out, so its default applies."""
	out = dict(entry)
	for name in LISTS:
		value = checked(name, out.pop(name, None), "projects.%s." % key)
		if value is not None:
			out[name] = value
	return out


def own(name, key, entry):
	"""Setting NAME of the added project KEY; every wrong setting of its entry ENTRY is named, not only this one."""
	return check(key, entry)[name]

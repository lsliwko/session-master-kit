"""Project reminder defaults and the validated overrides shared by dashboard and task loop."""
import re

from smk.base import bounds
from smk.upkeep import crontab, recurring_nudges

_CUSTOM = re.compile(r"custom_[a-zA-Z0-9_-]{1,73}")
_SPECIAL = (
	("ready", "Ready tasks to start", "repeat_seconds", 1800, "Repeat every"),
	("stalled", "Stalled tasks", "stall_seconds", 1200, "After inactivity of"),
	("unclosed", "Completed or failed tasks still open", "repeat_seconds", 1800, "Repeat every"),
	("unowned", "Tasks without an owner or dependency", None, 3600, "Repeat every"),
	("dependency_closed", "A dependency closed", None, None, "When closed"),
	("dependency_ready", "All dependencies satisfied", None, None, "When ready"),
	("unassigned", "Agent without a task", None, None, "Once per run"),
	("handoff", "Agent needs a handoff", None, None, "When requested"),
	("finished", "Agent finished", None, None, "On completion"),
	("orphan", "Agent lost contact", None, None, "When detected"),
	("all_finished", "All workers finished", None, None, "On completion"),
	("completion", "Check a quiet agent for completion", "completion_quiet_seconds", 300, "After inactivity of"),
	("watchdog", "Agent status stalled", None, None, "On watchdog alert"),
	("unhandled_answer", "Unhandled author answers", "unhandled_answer_seconds", 600, "After"),
	("doc_consolidation", "Suggest similar document consolidations", None, None, "Daily when matches exist"),
)


def _mapping(data):
	"""Ignore malformed optional configuration blocks."""
	return data if isinstance(data, dict) else {}


def _seconds(value, fallback):
	"""Take a delay of the project config within the limits of the dashboard, else FALLBACK."""
	return value if bounds.whole_seconds(value) else fallback


def ignored_seconds(config, settings):
	"""Return one line per configured or saved reminder interval that is outside the limits and therefore not used."""
	loop = _mapping(config.get("task_loop"))
	found = [("task_loop." + key, key, loop[key]) for key in ["task_review_seconds"] + [s[2] for s in _SPECIAL if s[2]] if key in loop]
	for where, edits in (("task_loop.nudges", loop.get("nudges")), ("task_loop_nudges", settings.get("task_loop_nudges"))):
		found += [("%s.%s.seconds" % (where, key), key, edit["seconds"]) for key, edit in _mapping(edits).items() if "seconds" in _mapping(edit)
		          and edit["seconds"] is not None]
	out = {}
	for where, key, value in found:
		if not _valid_delay(key, value):
			out[where] = "%s %s is not used: it must be a whole number of seconds from %d to %d" % (
				where, str(value)[:40], _lowest(key), bounds.SECONDS_MAX)
	return list(out.values())


def _defaults(config, settings):
	"""Yield the original schedules, including legacy settings and resolved recurring presets."""
	loop = _mapping(config.get("task_loop"))
	yield dict(id="task_review", kind="reminder", source="plugin: task_progress", text="Review active tasks, close released ones.",
	           enabled=loop.get("task_review_nudges") is not False, seconds=_seconds(loop.get("task_review_seconds"), 3600), timing="Every")
	for key, text, old, seconds, timing in _SPECIAL:
		enabled = True
		if key == "completion":
			enabled = loop.get("completion_nudges") is not False
		if key == "doc_consolidation":
			enabled = settings.get("suggest_doc_consolidations", True) is True
		delay = _seconds(loop.get(old), seconds) if old else seconds
		source = "system" if key in ("watchdog", "doc_consolidation") else "plugin: task_progress"
		yield dict(id=key, kind="special", source=source, text=text, enabled=enabled, seconds=delay, timing=timing)
	for entry in recurring_nudges.settings(config, include_source=True)[0]:
		window = entry.get("window")
		timing = "Every"
		if window:
			timing = "Daily at " + "–".join("%02d:%02d" % divmod(t, 60) for t in window if t is not None)
		row = dict(id="task:" + entry["id"], kind="task", text=entry["text"], enabled=entry["enabled"],
		           source=entry["source"],
		           seconds=None if window or "cron" in entry else round(entry["every_hours"] * 3600), timing=timing, title=entry["title"])
		row["cron"] = entry.get("cron", "")
		if row["cron"]:
			row.update(seconds=None, timing="Cron")
		elif not window:
			row["min_seconds"] = recurring_nudges.MIN_SECONDS
		if entry["mode"] == "questions":
			row.update(kind="special", text=entry["title"] + " when questions need review")
		yield row


def rows(config, settings):
	"""Resolve project defaults, then dashboard edits. Never suppress a conditional row by deletion."""
	loop = _mapping(config.get("task_loop"))
	changes = dict(_mapping(loop.get("nudges")))
	for key, edit in _mapping(settings.get("task_loop_nudges")).items():
		changes[key] = {**_mapping(changes.get(key)), **_mapping(edit)}
	defaults = {row["id"]: row for row in _defaults(config, settings)}
	for key, patch in changes.items():
		if _CUSTOM.fullmatch(key):
			defaults[key] = dict(id=key, kind="reminder", source="user", text="", enabled=True, seconds=3600, timing="Every")
		if key not in defaults or key == "doc_consolidation" or not isinstance(patch, dict):
			continue
		row = defaults[key]
		if row["kind"] != "special":
			if patch.get("deleted") is True:
				del defaults[key]
				continue
			text = patch.get("text")
			if isinstance(text, str) and text.strip() and len(text) <= 3500:
				row["text"] = text.strip()
		if isinstance(patch.get("enabled"), bool):
			row["enabled"] = patch["enabled"]
		if "cron" in row and patch.get("cron") and _cron_reason(patch["cron"]) is None:
			row.update(cron=patch["cron"], seconds=None, timing="Cron")
			row.pop("min_seconds", None)
		seconds = patch.get("seconds")
		if row["seconds"] is not None and _valid_delay(key, seconds):
			row["seconds"] = seconds
	return [row for row in defaults.values() if row["text"]]


def _cron_reason(line):
	"""Why LINE is no crontab line, or None."""
	try:
		crontab.parse(line)
	except ValueError as ex:
		return str(ex)
	return None


def _lowest(key):
	"""The shortest interval of reminder KEY in seconds."""
	return recurring_nudges.MIN_SECONDS if key.startswith("task:") else 1


def _valid_delay(key, seconds):
	"""New intervals use whole seconds that the browser can represent exactly."""
	return bounds.whole_seconds(seconds, _lowest(key))


def editor_rows(config, settings, intervals):
	"""Include registered intervals only when reading or saving the editor, outside loop dispatch."""
	result = rows(config, settings)
	overrides = _mapping(settings.get("task_loop_nudges"))
	for item in intervals:
		key = item["id"]
		edit = _mapping(overrides.get(key))
		delay = edit.get("seconds")
		result.append(dict(id=key, kind="special", source="plugin: " + item["plugin"], text=item["text"],
		                   enabled=edit.get("enabled") is not False, timing="Minimum interval",
		                   seconds=delay if _valid_delay(key, delay) else item["seconds"]))
	return result


def update(config, settings, proposed, intervals):
	"""Validate a complete editor submission and return only the changed settings keys."""
	if not isinstance(proposed, list):
		raise ValueError("rows must be a list")
	current = {r["id"]: r for r in editor_rows(config, settings, intervals)}
	if len(proposed) > max(bounds.REMINDER_ROWS_MAX, len(current)):
		raise ValueError("At most %d reminders can be saved in the list" % bounds.REMINDER_ROWS_MAX)
	overrides = dict(_mapping(settings.get("task_loop_nudges")))
	changes = {"task_loop_nudges": overrides}
	seen = set()
	for row in proposed:
		if not isinstance(row, dict) or set(row) - {"id", "kind", "source", "text", "enabled", "seconds", "min_seconds", "timing", "title", "cron"}:
			raise ValueError("Invalid reminder fields")
		key = row.get("id")
		if not isinstance(key, str) or key in seen or (key not in current and not _CUSTOM.fullmatch(key)):
			raise ValueError("Each reminder needs a valid, unique id")
		seen.add(key)
		old = current.get(key, {"kind": "reminder", "source": "user", "seconds": 3600})
		if "source" in row and row["source"] != old["source"]:
			raise ValueError("Cannot change a reminder source")
		if row.get("kind") != old["kind"] or any(k in row and row[k] != old.get(k) for k in ("title", "min_seconds")):
			raise ValueError("Cannot change the reminder type, schedule title or lowest interval")
		if not isinstance(row.get("enabled"), bool) or "seconds" not in row:
			raise ValueError("Each reminder needs an enabled switch and seconds")
		text, seconds = row.get("text"), row["seconds"]
		if not isinstance(text, str) or not text.strip() or len(text) > bounds.REMINDER_MAX:
			raise ValueError("Use 1 to %d characters for each reminder" % bounds.REMINDER_MAX)
		if old["kind"] == "special" and text != old["text"]:
			raise ValueError("Cannot edit a special condition message")
		if type(seconds) is bool or (seconds != old["seconds"] and (old["seconds"] is None or not _valid_delay(key, seconds))):
			name = old.get("title") or key
			if old["seconds"] is None:
				raise ValueError("Reminder %s has a fixed trigger: it takes no interval" % name)
			raise ValueError("Reminder %s: the interval must be a whole number of seconds from %d to %d" % (name, _lowest(key), bounds.SECONDS_MAX))
		if "cron" in row and row["cron"] != old.get("cron"):
			if "cron" not in old or not isinstance(row["cron"], str):
				raise ValueError("Only a scheduled task takes a cron line")
			row = dict(row, cron=row["cron"].strip())
			name = old.get("title") or key
			if row["cron"] and _cron_reason(row["cron"]):
				raise ValueError("Schedule %s: cron: %s" % (name, _cron_reason(row["cron"])))
		if key == "doc_consolidation":
			if row["enabled"] != old["enabled"]:
				changes["suggest_doc_consolidations"] = row["enabled"]
			continue
		values = {k: row[k] for k in ("text", "seconds", "enabled", "cron") if k in row and (key not in current or old.get(k) != row[k])}
		if values:
			overrides[key] = dict(_mapping(overrides.get(key)), **values)
			if values.get("cron") == "":	# back to the configured schedule
				del overrides[key]["cron"]
	for key in current.keys() - seen:
		if current[key]["kind"] == "special":
			raise ValueError("Cannot delete a special condition")
		if _CUSTOM.fullmatch(key) and key not in _mapping(_mapping(config.get("task_loop")).get("nudges")):
			overrides.pop(key, None)
		else:
			overrides[key] = {"deleted": True}
	return changes


def patched(config, settings, changes, deleted, intervals):
	"""Return the complete list: the saved rows with the sent fields of single rows, whole new rows and the deletions applied."""
	if not isinstance(changes, list) or not isinstance(deleted, list) or not all(isinstance(key, str) for key in deleted):
		raise ValueError("changes must be a list of rows and deleted a list of ids")
	result = {r["id"]: r for r in editor_rows(config, settings, intervals)}
	for change in changes:
		if not isinstance(change, dict) or not isinstance(change.get("id"), str):
			raise ValueError("Each reminder needs a valid, unique id")
		key = change["id"]
		if key not in result and "kind" not in change:
			raise ValueError("Reminder %s no longer exists: cancel the changes to read the list again" % key)
		result[key] = {**result.get(key, {}), **change}
	for key in deleted:
		result.pop(key, None)
	return list(result.values())


def effective_config(config, settings):
	"""Overlay only edited schedule fields, preserving project metadata, presets and windows."""
	loop = _mapping(config.get("task_loop"))
	if not isinstance(loop.get("recurring"), list):
		return config
	if not any(k.startswith("task:") for d in (loop.get("nudges"), settings.get("task_loop_nudges")) for k in _mapping(d)):
		return config
	by_id = {r["id"]: r for r in rows(config, settings)}
	entries, seen = [], set()
	for i, raw in enumerate(loop["recurring"]):
		entry, _ = recurring_nudges._entry(raw, i)
		if entry and entry["id"] not in seen:	# the edited fields belong to the first entry of an id; the reader leaves a second one out
			seen.add(entry["id"])
			row = by_id.get("task:" + entry["id"])
			if not row:
				continue
			raw = dict(raw)
			if entry["enabled"] != row["enabled"]:
				raw["enabled"] = row["enabled"]
			if row["kind"] == "task" and entry["text"] != row["text"]:
				raw["text"] = row["text"]
			if row.get("cron") and row["cron"] != entry.get("cron"):
				raw.pop("every_hours", None)
				raw.pop("window", None)
				raw["cron"] = row["cron"]
			if row["seconds"] is not None and row["seconds"] != round(entry["every_hours"] * 3600):
				raw["every_hours"] = row["seconds"] / 3600
		entries.append(raw)
	return dict(config, task_loop=dict(loop, recurring=entries))

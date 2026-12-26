"""Dashboard REST API v2: panel table and the saved view settings."""
import json
import os
import re
import time

from smk.dashboard import api_core
from smk.dashboard import api_panels
from smk.dashboard import metrics_sqlite
from smk.dashboard import projects_panel
from smk.dashboard import shared
from smk.dashboard import snapshot
from smk.dashboard import snapshot_cache
from smk.upkeep import facts
from smk.upkeep import perf


PANELS = (
	("context", "Context window", api_panels._panel_context),
	("efficiency", "Efficiency", api_panels._panel_efficiency),
	("providers", "Providers", api_panels._panel_providers),
	("usage", "Token usage", api_panels._usage),
	("task-groups", "Tokens by task group", api_panels._panel_task_groups),
	("agents", "Tokens by agent", api_panels._panel_agents),
	("activities", "Activities", api_panels._panel_activities),
	("tasks", "Tasks", api_panels._panel_tasks),
	("questions", "Open questions", api_panels._panel_questions),
	("notes", "Self-improvement notes", api_panels._panel_notes),
	("models", "Agent results by model", lambda snap, args: {"rows": snap.get("model_feedback") or []}),
	("processes", "Processes", api_panels._panel_processes),
	("locks", "File locks", api_panels._panel_locks),
	("savings", "Guard savings", api_panels._panel_savings),
	("sqlite", "SQLite", api_panels._panel_sqlite),
	("refusals", "Safety refusals by agent", api_panels._panel_refusals),
	("test-timings", "Test and CI durations", api_panels._panel_test_timings),
	("ledger", "Ledger", lambda snap, args: {"files": snap.get("ledger_metrics") or []}),
	("projects", "Projects", projects_panel.panel),
	("speed", "Speed", lambda snap, args: perf.view(shared.M.STATE, *perf.settings(shared.M.CONFIG))),
)
_PANEL_BY_ID = {pid: fn for pid, _title, fn in PANELS}
LIVE_PANELS = ("context", "tasks", "questions", "processes", "locks", "refusals", "speed", "test-timings", "ledger", "projects")
_VIEW_PANELS = (set(_PANEL_BY_ID) - {"usage", "savings"}) | {"usage-recent", "usage-history", "task-loop", "queue"}
_PROJECT_PANELS = _VIEW_PANELS - {"providers", "notes", "ledger", "task-loop", "projects", "speed", "queue"}
_VIEW_OPTIONS = {
	"height": ("small", "medium", "large", "extra_large"), "wide": bool, "limit": int,
	"sortBy": ("weekly", "daily", "group", "agent", "provider", "est_usd", "fresh", "total_in", "sessions",
	           "bytes", "avg_ms", "queries", "rows", "name"),
}
_USAGE_VIEW_OPTIONS = {"range": tuple(row[0] for row in api_core.USAGE_RANGES), "provider": "providers", "mode": ("fresh", "all")}
_PANEL_VIEW_OPTIONS = {
	"context": {"subagentsLimit": int, "inboxLimit": int, "showSubagents": bool},
	"efficiency": {"showDetails": bool, "showColdCache": bool, "showSavings": bool},
	"providers": {"showAll": bool, "settingsOpen": bool, "showUsage": bool},
	"usage-recent": _USAGE_VIEW_OPTIONS, "usage-history": _USAGE_VIEW_OPTIONS,
	"activities": {"range": ("24h", "7d", "30d", "all"), "model": "digest"},
	"tasks": {"group": ("active", "blocked", "question", "waiting", "paused", "prerelease", "all"),
	          "onlyProvider": "providers", "showRecent": bool, "recentOpen": bool, "recentLimit": int, "hidePaused": bool, "onlyBookmarks": bool,
	          "onlyJoint": bool},
	"questions": {"onlyBookmarks": bool, "topic": "digest"},
	"processes": {"runningOnly": bool, "doneOpen": bool},
	"speed": {"shown": bool},
}


def _valid_view_option(rule, value):
	"""Match a view control's type or fixed choices. Text labels are represented by SHA-256 digests."""
	if rule is bool:
		return type(value) is bool
	if rule is int:
		return type(value) is int and 0 <= value <= 86400
	if rule == "providers":
		return isinstance(value, str) and (value in ("", "all", "*") or value in api_core.registered_providers())
	if rule == "digest":
		if isinstance(value, dict) and value.keys() == {"sha256"}:
			digest = value["sha256"]
			return isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
		return value in ("", "all")
	return isinstance(rule, tuple) and value in rule


def _view_pointer(path, key):
	"""Append a key or index to a JSON Pointer."""
	return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def _clean_view(settings):
	"""Return the valid settings and the JSON Pointers of rejected entries."""
	dropped = []

	def fields(obj, path, validate):
		"""Keep valid keys, including explicitly empty objects used to reset settings."""
		if not isinstance(obj, dict):
			dropped.append(path)
			return None
		result = {}
		for key, value in obj.items():
			child = validate(key, value, _view_pointer(path, key))
			if child is not None:
				result[key] = child
		return result if result or not obj else None

	def option(rule, value, path):
		"""Keep a typed option or record its path."""
		if _valid_view_option(rule, value):
			return value
		dropped.append(path)

	def panel_options(panel, values, path):
		"""Validate the options of a known panel."""
		if panel not in _VIEW_PANELS:
			dropped.append(path)
			return None
		rules = {**_VIEW_OPTIONS, **_PANEL_VIEW_OPTIONS.get(panel, {})}
		if panel in _PROJECT_PANELS:
			rules["project"] = "digest"
		return fields(values, path, lambda key, value, child: option(rules.get(key), value, child))

	def panel_ids(value, path):
		"""Keep the first occurrence of each valid panel id."""
		if not isinstance(value, list):
			dropped.append(path)
			return None
		ids, seen = [], set()
		for index, panel in enumerate(value):
			if isinstance(panel, str) and panel in _VIEW_PANELS and panel not in seen:
				ids.append(panel)
				seen.add(panel)
			else:
				dropped.append(_view_pointer(path, index))
		return ids if ids or not value else None

	def layout_field(key, value, path):
		"""Validate one collection or setting inside a layout."""
		if key in ("order", "hidden"):
			return panel_ids(value, path)
		if key == "opts":
			return fields(value, path, panel_options)
		return option(int if key == "refresh" else None, value, path)

	def view_field(key, value, path):
		"""Validate the theme or layout and discard unknown fields."""
		if key == "layout":
			return fields(value, path, layout_field)
		return option(("light", "dark") if key == "theme" else None, value, path)

	return fields(settings, "", view_field) or {}, dropped


def _view_path():
	"""The view preferences file in the project state folder."""
	return os.path.join(shared.M.STATE, "dashboard-view-settings.json")


def get_view_settings(_ctx, _query):
	"""Read the bounded preferences file for the API and the initial page."""
	try:
		with open(_view_path(), "rb") as f:
			raw = f.read(api_core.MAX_BODY + 1)
		if len(raw) <= api_core.MAX_BODY:
			return _clean_view(json.loads(raw))[0]
	except (OSError, ValueError, RecursionError):
		pass
	return {}


def patch_view_settings(_ctx, body):
	"""Atomically replace the accepted view fields and report discarded paths."""
	clean, dropped = _clean_view(body)
	if not clean:
		raise api_core.ApiError(400, "bad_request", "invalid dashboard view settings", dropped=dropped)
	settings = shared.PC.state_files().update_json(_view_path(), lambda old: {**_clean_view(old)[0], **clean},
	                                            tag="damaged", separators=(",", ":"))
	facts.note_setting(shared.M.STATE, "dashboard-view-settings.json", "dashboard")
	return 200, {**settings, "dropped": dropped}


def panel_data(snap, spec):
	"""Data of the panel SPEC ("id" or "id:arg:arg", e.g. "usage:7d:all")."""
	parts = spec.split(":")
	fn = _PANEL_BY_ID.get(parts[0])
	if fn is None:
		raise api_core.ApiError(404, "not_found", "unknown panel " + parts[0])
	return fn(snap, parts[1:])


def sqlite_probe(probes, project):
	"""Return the database statistics of one project, collected once per request."""
	if project not in probes:
		probes.setdefault(project, metrics_sqlite._collect_sqlite_stats(project_id=project))
	return probes[project]


# Their numbers cannot be told apart in the page: the answer carries one variant per project. The other panels' rows carry `project_id`.
PER_PROJECT_PANELS = {"efficiency", "savings", "usage", "task-groups", "agents", "activities", "models", "sqlite"}


def project_data(snap, ids, ctx):
	"""{spec: {project: that panel's data}} for the panels of IDS that need the server to tell the projects apart.

	A project whose variant fails is left out of that panel; the other projects and panels stay."""
	specs = tuple(sorted(spec for spec in ids if spec.partition(":")[0] in PER_PROJECT_PANELS))
	keys = tuple(shared.M.PROJECTS.rows)
	found, failed = {}, []

	def each(result, spec, key, compute):
		"""Put one computed panel into the result; a failure is noted and the other panels go on."""
		try:
			result[spec][key] = compute()
		except Exception as ex:
			failed.append(api_core.internal_error("panel", ex))

	def collect(wanted_specs, sqlite=False):
		"""Build the wanted panels for every selected project."""
		wanted = {spec.partition(":")[0] for spec in wanted_specs}
		result = {spec: {} for spec in wanted_specs}

		def one(key):
			"""Build the wanted panels of one project."""
			view = (snap.get("_views") or {}).get(key) or snapshot.project_snapshot(snap, key, wanted - {"sqlite"})
			return dict(view, sqlite=sqlite_probe(ctx.get("sqlite_probes", (None, {}))[1], key)) if sqlite else view
		for key in keys:
			views = {"view": {}}
			each(views, "view", key, lambda: one(key))
			if key in views["view"]:
				for spec in wanted_specs:
					each(result, spec, key, lambda: panel_data(views["view"][key], spec))
		return result

	if "sqlite" in specs:	# probed anew like the panel of all projects
		found.update(collect(("sqlite",), True))
	specs = tuple(spec for spec in specs if spec != "sqlite")
	if specs:
		# The variants are computed again when a source of the snapshot changes, else each minute.
		key = (snap.get("_sources"), hash(snap.get("_usage_events", ())), int(time.time() // 60), json.dumps([shared.M.PROJECTS.rows,
		       shared.M.CONFIG.get("pricing"), shared.M.CONFIG.get("task_category_hints")], sort_keys=True, default=str))
		name = "project_panels " + " ".join(specs)
		found.update(snapshot_cache._cached_part(name, key, lambda: collect(specs)))
		if failed:	# a failure is not remembered: the next read tries again
			snapshot_cache._SNAP_CACHE.pop(name, None)
	if "context" in ids:	# its sub-agents carry `project_id`; only the unread count needs the server
		found["context"] = {}
		for key in keys:
			each(found, "context", key, lambda: {"inbox_unread": (snapshot.project_snapshot(snap, key, {"context"}).get("master") or {}).get("inbox_unread")})
	return found


def by_project(found, spec, data):
	"""`by_project` of the panel SPEC: for each project only the fields that differ from DATA, the answer of all projects."""
	if spec not in found:
		return data
	return dict(data, by_project={key: own if spec == "context" else {f: v for f, v in own.items() if f not in data or data[f] != v}
	                              for key, own in found[spec].items()})


def _project_key():
	"""Short stable key of the project folder (browser storage namespace)."""
	return shared.PC.folder_key(shared.M.PROJECT)


def _task_categories():
	"""Task categories of the ledger (configured fallback when the ledger module has none)."""
	try:
		return list(shared.ledger.T_CATEGORIES)
	except Exception:
		return list(shared.M.CONFIG.get("task_categories") or ("code", "ui", "test", "docs", "ops", "kit"))

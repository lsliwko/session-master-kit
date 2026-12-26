#!/usr/bin/env python3
"""Dashboard panels work on demand: the server computes for a request only what the panels it names need.

Covered: every panel has a row in snapshot.PANEL_WORK; each panel computed from its own row equals the panel of a full snapshot (all
projects, per project and one project); a request for one panel runs no computation of another; project views are built for the requested
panels only.
Usage: python3 test-kit-dashboard-on-demand.py KIT_PROJECT_ROOT"""
import json
import os
import pickle
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ.setdefault("DASHFIX_PLUGINS", "")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

_D = {}
# computation -> (module, function) that does it
WORK = {"collect": ("snapshot", "_collect_snapshot"), "hourly": ("metrics_hourly", "_collect_hourly_tokens_24h"),
        "events": ("metrics_usage_rows", "_store_usage_events"), "context": ("metrics_usage_rows", "_activity_ranges"),
        "settings": ("settings", "_read_general_settings"), "savings": ("metrics_sqlite", "_guard_savings"),
        "sqlite": ("metrics_sqlite", "_collect_sqlite_stats"), "notes": ("snapshot_parts", "_collect_improvement_notes_detail"),
        "self_test": ("snapshot_parts", "_provider_self_test"), "views": ("snapshot", "project_snapshot")}
WORK["activities"] = WORK.pop("context")


def mods():
	"""The dashboard modules of the fixture project, loaded once."""
	if not _D:
		F.CONFIG["projects"] = {}	# more projects, so that the per-project views are built too; the fixture names "otherproj"
		for key in ("two", "otherproj"):
			F.CONFIG["projects"][key] = {"folder": os.path.join(F.TMP, key)}
			os.makedirs(F.CONFIG["projects"][key]["folder"], exist_ok=True)
		F.build()
		with open(os.path.join(F.STATE, "session-stats.jsonl"), "a", encoding="utf-8") as f:
			f.write(json.dumps(F.session_row("of-two", "agent", "claude-opus-5-5", -600, 5000, project_id="two",
			                                 activities={"test": {"cost_weight": 7}})) + "\n")
		os.environ.update(F.ENV)
		sys.path.insert(0, F.KIT)
		tkit.load_path("dash_demand_test", F.DASH)
		import importlib
		for name in ("api_core", "api_reads", "api_views", "snapshot", "snapshot_cache", "snapshot_parts", "metrics_hourly", "metrics_usage_rows",
		             "metrics_sqlite", "settings", "server", "shared"):
			_D[name] = importlib.import_module("smk.dashboard." + name)
	return _D


class Ran:
	"""Records which computations of WORK run; `quota` budgets of the configuration are switched off."""

	def __enter__(self):
		m = mods()
		self.names, self.saved, self.parts = [], [], []
		for name, (module, attr) in WORK.items():
			real = getattr(m[module], attr)
			self.saved.append((m[module], attr, real))

			def fn(*a, _real=real, _name=name, **kw):
				self.names.append(_name)
				if _name == "views":
					self.parts.append(a[2] if len(a) > 2 else kw.get("panels"))
				return _real(*a, **kw)
			setattr(m[module], attr, fn)
		config = m["shared"].M.CONFIG
		self.quotas = config.get("provider_quotas")
		config["provider_quotas"] = {}
		fresh()
		return self

	def __exit__(self, *_):
		for module, attr, real in self.saved:
			setattr(module, attr, real)
		mods()["shared"].M.CONFIG["provider_quotas"] = self.quotas
		fresh()


def fresh():
	"""Forget every kept result, so that the next request computes."""
	m = mods()
	with m["api_core"]._MEMO["lock"]:
		m["api_core"]._retire_snapshots()
		m["api_core"]._drop_stats()
	m["snapshot_cache"]._SNAP_CACHE.clear()


def panels(ids, **query):
	return mods()["api_reads"].get_panels({"server_id": "x"}, dict({"ids": [ids]}, **{k: [v] for k, v in query.items()}))["panels"]


def specs():
	return [p[0] for p in mods()["api_views"].PANELS] + ["usage:7d:all"]


def check_every_panel_has_its_work_row():
	m = mods()
	ids = {p[0] for p in m["api_views"].PANELS} | {"queue"}	# the queue panel reads GET /queue, not the snapshot
	rows = set(m["snapshot"].PANEL_WORK) - {"quota"}
	assert ids == rows, "a panel without a row in snapshot.PANEL_WORK (or a row without a panel): %s" % sorted(ids ^ rows)


VOLATILE = {"generated_at", "age", "age_s", "seconds_ago", "idle_s", "duration_s", "now", "probed_at", "checked_at", "computed_at",
            "interval_s", "lines_per_second"}


def stable(value):
	if isinstance(value, dict):
		return {k: stable(v) for k, v in value.items() if k not in VOLATILE}
	return [stable(v) for v in value] if isinstance(value, (list, tuple)) else value


def check_a_panel_from_its_own_work_equals_the_full_one():
	m = mods()
	snap, views, cache = m["snapshot"], m["api_views"], m["snapshot_cache"]
	assert m["shared"].M.PROJECTS and set(m["shared"].M.PROJECTS.rows) >= {"home", "two"}

	def collect(parts=None):
		cache._SNAP_CACHE.clear()
		return snap.collect_snapshot() if parts is None else snap.collect_snapshot(parts=parts)

	def shown(s, spec, part):
		found = views.project_data(s, [spec], {})
		scoped = snap.project_snapshot(s, "two", {part})
		return json.loads(json.dumps(stable([views.panel_data(s, spec), found, views.panel_data(scoped, spec)]), default=str, sort_keys=True))

	full = pickle.dumps(collect())	# the inputs stay the same, so one reference serves every panel; a read gets its own copy
	for spec in specs():
		if spec == "sqlite":
			continue	# probed per request, not part of the snapshot
		part = spec.partition(":")[0]
		own = shown(collect({part}), spec, part)
		expected = shown(pickle.loads(full), spec, part)
		if own != expected:	# the clock can have passed a boundary of a time window: compare with a reference of this moment
			full = pickle.dumps(collect())
			own, expected = shown(collect({part}), spec, part), shown(pickle.loads(full), spec, part)
		assert own == expected, (spec, differences(own, expected))


def differences(a, b, path=""):
	if type(a) is type(b) and isinstance(a, dict):
		return [d for k in sorted(set(a) | set(b)) for d in differences(a.get(k), b.get(k), path + "/" + k)][:8]
	if type(a) is type(b) and isinstance(a, list) and len(a) == len(b):
		return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, "%s/%d" % (path, i))][:8]
	return [] if a == b else [(path, str(a)[:120], str(b)[:120])]


ALLOWED = {
	"tasks": set(), "questions": set(), "processes": set(), "locks": set(), "ledger": set(), "projects": set(), "refusals": set(),
	"test-timings": set(), "sqlite": {"sqlite", "settings"}, "context": {"collect", "hourly", "events"}, "savings": {"collect", "savings"},
	"models": {"collect", "events"}, "activities": {"collect", "events", "activities"}, "usage:24h:all": {"collect", "hourly", "events"},
	"task-groups": {"collect", "hourly", "events"}, "agents": {"collect", "hourly", "events"}, "providers:strip": {"collect", "settings"},
	"efficiency": {"collect", "hourly", "events"}, "notes": {"collect", "notes", "settings", "self_test"},
	"providers": {"collect", "hourly", "events", "settings", "self_test"},
}


def check_one_panel_computes_nothing_of_another():
	for spec, allowed in ALLOWED.items():
		with Ran() as ran:
			found = panels(spec)
			assert not found[spec].get("error"), (spec, found[spec])
			extra = set(ran.names) - allowed - {"views"}
			assert not extra, "%s alone ran %s" % (spec, sorted(extra))
	with Ran() as ran:
		panels("savings", projects="all")
		wanted = set().union(*[p for p in ran.parts if p is not None] or [set()])
		assert ran.parts and None not in ran.parts and wanted <= {"savings"}, ("project views of panels nobody asked for", ran.parts)


def check_the_strip_shows_the_same_providers():
	with Ran():
		full = panels("providers")["providers"]["data"]
		fresh()
		strip = panels("providers:strip")["providers:strip"]["data"]

	def shown(data):
		return [(r.get("id"), r.get("enabled"), r.get("is_master"), r.get("quota_view")) for r in data["providers"]]
	assert shown(strip) == shown(full), (shown(strip), shown(full))
	assert strip["by_provider"] == {} and strip["usage_windows"] == {}, strip


def check_a_narrow_result_is_not_served_for_a_wider_request():
	with Ran() as ran:
		panels("savings")
		found = panels("activities")["activities"]
		assert not found.get("error") and ran.names.count("collect") == 2, ran.names


def check_the_usage_read_takes_the_asked_range():
	with Ran():
		assert mods()["api_reads"].get_usage({"server_id": "x"}, {"range": ["7d"]})["range"] == "7d"


def check_a_budget_makes_the_strip_measure_the_usage():
	with Ran() as ran:
		mods()["shared"].M.CONFIG["provider_quotas"] = {"budgets": {"claude": {"weekly_tokens": 1000}}}
		assert not panels("providers:strip")["providers:strip"].get("error")
		assert "hourly" in ran.names, ran.names


def check_a_follower_left_without_a_result_computes_its_own_parts():
	import threading
	m = mods()
	snap, cache = m["snapshot"], m["snapshot_cache"]

	class Unfinished(threading.Event):
		"""A leader that is still busy when the follower's time is up: the wait ends at once."""

		def wait(self, timeout=None):
			return False

	for parts in ({"savings"}, None):
		for ended in (True, False):
			with Ran():
				over = threading.Event() if ended else Unfinished()	# no result and no failure
				over.result, over.error = None, None
				if ended:
					over.set()
				number = cache.current_generation()
				slot = number if parts is None else (number, frozenset(parts))
				cache._SNAP_FLIGHT["events"][slot] = over
				try:
					found = snap.shared_snapshot(parts=parts)
				finally:
					del cache._SNAP_FLIGHT["events"][slot]
				assert "guard_savings" in found and ("usage_windows" in found) == (parts is None), (parts, ended, sorted(found))


def check_a_closed_panel_is_not_computed_for_another_page():
	with Ran() as ran:
		panels("notes")
		del ran.names[:]
		assert not panels("providers:strip")["providers:strip"].get("error")
		assert not {"notes", "self_test"} & set(ran.names), ran.names


def check_unknown_panels_are_not_kept():
	with Ran() as ran:
		core = mods()["api_core"]
		for n in range(12):
			try:
				panels("bad%d" % n)
				raise AssertionError("an unknown panel was answered")
			except mods()["api_core"].ApiError:
				pass
		kept = [k[0].get("_parts") or set() for k in (core._STATS["last"], core._STATS["other"]) if k]
		assert kept and all(parts <= set(mods()["snapshot"].PANEL_WORK) for parts in kept), kept
		assert set(ran.names) <= {"collect", "views"}, ran.names


def check_two_pages_with_different_panels_keep_their_results():
	core = mods()["api_core"]
	slow, gap = core.STATS_SLOW_S, core.STATS_GAP_FACTOR
	try:
		with Ran() as ran:
			core.STATS_SLOW_S, core.STATS_GAP_FACTOR = 0.0, 1e12
			for spec in ("savings", "notes", "savings", "notes"):
				assert not panels(spec)[spec].get("error")
				if core._STATS["last"]:
					core._STATS["last"] = core._STATS["last"][:2] + (1.0,)
			assert ran.names.count("collect") == 2, ran.names
	finally:
		core.STATS_SLOW_S, core.STATS_GAP_FACTOR = slow, gap


def check_only_the_strip_variant_narrows_the_providers():
	with Ran():
		assert mods()["snapshot"].panel_part("providers:full") == "providers"
		assert panels("providers:full")["providers:full"]["data"]["by_provider"]


if __name__ == "__main__":
	for name, fn in list(globals().items()):
		if name.startswith("check_"):
			fn()
			print("ok", name[6:])

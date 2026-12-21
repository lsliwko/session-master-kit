"""Task preferences, current progress and historical progress in the project ledger."""
from contextlib import contextmanager
from contextvars import ContextVar
import re

from smk.base.errors import KitError
from smk.ledger import host, places, revisions, store


_fields = ContextVar("task_fields", default=None)


def pending():
	"""Additional fields for the current task command only."""
	return _fields.get() or {}


@contextmanager
def command(**fields):
	"""Keep compound changes together until the guarded task append."""
	token = _fields.set(fields)
	try:
		yield
	finally:
		_fields.reset(token)


def load():
	"""Load one consistent snapshot for readers."""
	return revisions.load(places.ledger_path())


def settings(n):
	"""Return preferences separately from the provider restriction."""
	task = load().values.get(f"T{n}", {})
	return {k: task[k] for k in ("pref_provider", "pref_model", "importance") if k in task}


def preferences(provider, model):
	"""Read a paired provider and model from the dashboard task command."""
	if provider is None and model is None:
		return {}
	model = " ".join((model or "").split())
	provider = (provider or "").strip().lower() or host.up("P").infer_provider_from_model(model)
	if (provider and provider not in host.up("P").PROVIDERS) or len(model) > 80:
		raise KitError("Invalid task provider or model")
	return dict(pref_provider=provider or "", pref_model=model)


def priority(value):
	"""Validate task priority even without the progress plugin."""
	if value not in ("low", "medium", "high", "critical"):
		raise KitError("Invalid priority")
	return value


def tasks():
	"""Task records keyed by their decimal ID, including completed tasks."""
	return {key[1:]: value for key, value in load().values.items() if re.fullmatch(r"T\d+", key)}


def row(values, tid):
	"""Join the task's priority with the most recent progress record."""
	ref = f"T{tid}"
	value = values.get(ref + "/progress")
	if value is not None:
		return dict(value, task_id=int(tid), importance=values.get(ref, {}).get("importance") or "medium")


def rows(state=None):
	"""Current progress for every task with a stored estimate or state."""
	values = (state or load()).values
	return [row(values, tid) for tid in sorted(int(k[1:-9]) for k in values if re.fullmatch(r"T\d+/progress", k))]


def started_ids(state=None):
	"""A reset or reopen must never make prior work editable."""
	return {r["task_id"] for r in rows(state) if r.get("ever_started") or r["state"] != "idle"
	        or (r.get("progress_pct") or 0) > 0 or (r.get("accumulated_seconds") or 0) > 0}


def history(tid=None, through=None):
	"""Progress updates in order, with the priority in effect at each revision."""
	importance = {}
	for revision in revisions.history(places.ledger_path()):
		if through is not None and revision["n"] > through:
			break
		put = revision["put"]
		for key, value in put.items():
			if re.fullmatch(r"T\d+", key):
				importance[key] = value.get("importance") or "medium"
		if revision["op"] in ("progress-state", "snooze"):
			continue
		for key, value in put.items():
			if re.fullmatch(r"T\d+/progress", key) and (tid is None or key == f"T{tid}/progress"):
				ref = key[:-9]
				yield dict(value, task_id=int(ref[1:]), importance=value.get("importance") or importance.get(ref, "medium"))


def write(build, *, by, op="progress"):
	"""Publish all progress changes from a checked command under one ledger lock."""
	def locked():
		"""Build and publish checked progress changes with their task ownership metadata."""
		path = places.ledger_path()
		store.kit_checkout_guard(path)
		state = revisions.load(path, fresh=True)
		put = {}
		result = build(state, put)
		if result is None or not put:
			return result
		projects = {}
		for key in put:
			ref = key.split("/")[0]
			task = state.values.get(ref)
			if not task:
				raise KitError(f"Unknown task {ref}")
			projects[ref] = task.get("project_id", "home")
		meta = {"owners": projects} if len(set(projects.values())) > 1 else {}
		fence = host.up("current_fence_token")()
		if fence:
			meta["fence"] = fence
		revisions.publish(path, revisions.entry(state, by=by, project=next(iter(projects.values())), ts=store.ts_now(),
		                                       op=op, put=put, kit=host.up("kit_version")(), **meta), base=state)
		return result
	return store._with_ledger_lock(locked)

"""What every dashboard action needs: the master.py environment, the notice project and task preferences."""
import re

from smk.dashboard import shared
from smk.dashboard import task_tokens


LOCK_WAIT = 5	# seconds a command of the page waits for a lock: less than its time limit, so that it answers "busy"

def _master_env(allow_offline=False):
	"""Environment for running master.py from the dashboard: project and state folders, the claimed session, no keep-awake, no stats; returns (env, lock)."""
	env = shared.P.child_env(shared.M.PROJECT, shared.M.STATE)
	env["MASTER_NO_CAFFEINE"] = "1"
	env["MASTER_NO_STATS"] = "1"
	env["SESSION_MASTER_DASHBOARD_WRITE"] = "1"
	env["SESSION_MASTER_LOCK_WAIT"] = str(LOCK_WAIT)
	lock = shared.M.read_lock()
	if allow_offline and shared.M.owner_state(lock) == "dead":
		return env, None	# do not borrow a dead session's PID, identity or fence
	if isinstance(lock, dict):
		if lock.get("pid"):
			env.update(shared.P.child_env(pid=lock["pid"], base=env))
		if lock.get("fence_token") is not None:
			env["SESSION_MASTER_FENCE_TOKEN"] = str(lock["fence_token"])
		if lock.get("session_id"):
			env["SESSION_MASTER_SESSION_ID"] = str(lock["session_id"])
		# A detached dashboard may outlive the thread that launched it.
		if lock.get("thread_id"):
			thread_env = getattr(shared.P.provider(lock.get("provider")), "THREAD_ID_ENV", None)
			if thread_env:
				env[thread_env] = str(lock["thread_id"])
	return env, lock


def _post_project(kind, n):
	"""Pass the current ledger owner to dashboard-generated inbox notices."""
	if not shared.M.PROJECTS:
		return []
	key = shared.ledger.project_ids(shared.ledger.ledger_events(False)).get((kind, str(n)), "home")
	return ["--project", key]


def _validated_task_override(provider, model):
	"""Apply the same provider and local model checks to new tasks and changed overrides."""
	clean_prov = str(provider or "").strip().lower()
	if clean_prov and clean_prov not in shared.P.PROVIDERS:
		raise ValueError(f"unknown provider: {clean_prov}")
	clean_model = re.sub(r"\s+", " ", str(model or "")).strip()
	if len(clean_model) > 80:
		raise ValueError("model override exceeds 80 chars")
	if clean_model and not clean_prov:
		clean_prov = task_tokens._infer_provider_from_model(clean_model)
	if clean_prov in shared.P.LOCAL_PROVIDERS:
		discovery, installed_local = shared.P.local_models(clean_prov)
		if discovery == "unavailable":
			raise ValueError(f"model probe unavailable for {clean_prov}")
		if clean_model:
			if not shared.P.model_installed(clean_prov, clean_model, installed_local):
				raise ValueError(f"local model '{clean_model}' is not installed in {clean_prov}")
		elif not installed_local:
			raise ValueError(f"no local models are installed in {clean_prov}")
	return clean_prov, clean_model


def _validated_only_provider(value, override_provider=""):
	"""Return the provider id of a task bound to one provider ("" = not bound); raise ValueError for an unknown provider or when it
	contradicts the preferred provider override."""
	only = str(value or "").strip().lower()
	if only and only not in shared.P.PROVIDERS:
		raise ValueError(f"unknown provider: {only}")
	conflict = shared.ledger.only_provider_conflict(only, str(override_provider or "").strip().lower())
	if conflict:
		raise ValueError(conflict)
	return only


def _load_task_model_overrides(tasks=None):
	"""Preferred providers and models for open and closed tasks."""
	if tasks is None:
		tasks = shared.ledger.progress.tasks()
	return {n: dict(provider=t.get("pref_provider") or "", model=t.get("pref_model") or "")
	        for n, t in tasks.items() if t.get("pref_provider") or t.get("pref_model")}


def _load_task_priority_overrides(tasks=None):
	"""Read priority even when the optional plugin is disabled."""
	if tasks is None:
		tasks = shared.ledger.progress.tasks()
	return {n: t["importance"] for n, t in tasks.items() if t.get("importance")}

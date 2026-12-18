"""What every dashboard action needs: the master.py environment, the notice project and the per-task override files."""
import json
import os
import re
import subprocess
import sys

from smk.base import timefmt
from smk.dashboard import shared
from smk.dashboard import task_tokens


def _master_env(allow_offline=False):
	"""Environment for running master.py from the dashboard: project and state folders, the claimed session, no keep-awake, no stats; returns (env, lock)."""
	env = shared.P.child_env(shared.M.PROJECT, shared.M.STATE)
	env["MASTER_NO_CAFFEINE"] = "1"
	env["MASTER_NO_STATS"] = "1"
	env["SESSION_MASTER_DASHBOARD_WRITE"] = "1"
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


def _task_model_overrides_path():
	"""Path of task-overrides.json (provider and model chosen per task)."""
	return os.path.join(shared.M.STATE, "task-overrides.json")


def _load_task_model_overrides():
	"""Load the per-task provider/model overrides; an empty dict when missing or unreadable."""
	try:
		with open(_task_model_overrides_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def _save_task_model_override(tid, provider="", model=""):
	"""Store the provider and model chosen for task `tid` in the model-override file; both empty removes the override."""
	path = _task_model_overrides_path()
	os.makedirs(os.path.dirname(path), exist_ok=True)

	def update(data):
		"""Set or drop the override of the task in the locked state."""
		if provider or model:
			data[str(tid)] = {
				"provider": str(provider or "").strip().lower(),
				"model": str(model or "").strip(),
				"updated_at": timefmt.format_local(),
			}
		else:
			data.pop(str(tid), None)
	shared.P.locked_json_update(path, update, hook=False)


def _task_priority_overrides_path():
	"""Path of task-priorities.json (importance chosen per task)."""
	return os.path.join(shared.M.STATE, "task-priorities.json")


def _load_task_priority_overrides():
	"""Load the per-task priority overrides; an empty dict when missing or unreadable."""
	try:
		with open(_task_priority_overrides_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except Exception:
		return {}


def _save_task_priority_override(tid, imp):
	"""Store the importance `imp` chosen for task `tid` in task-priorities.json (written through a temp file and replaced)."""
	path = _task_priority_overrides_path()
	os.makedirs(os.path.dirname(path), exist_ok=True)
	shared.P.locked_json_update(path, lambda data: data.__setitem__(str(tid), imp), hook=False)


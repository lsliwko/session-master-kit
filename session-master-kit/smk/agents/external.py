"""Recover a verified external launch interrupted before the registry replacement."""
import hashlib
import json
import os

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.session import home, locking, master_lock, processes, running


def _digest(row):
	"""Compare a complete prior registration without storing its description or prompt."""
	return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def _directory():
	"""Keep launch receipts in the project state, separate from provider logs."""
	return os.path.join(os.path.dirname(running.PROCS), "external-launches")


def commit(rows, previous, entry):
	"""Stage only registration evidence under the caller's guard. Retire it after the atomic write."""
	sf = PC.state_files()
	path = os.path.join(_directory(), _digest(entry["agent"]) + ".json")
	keys = ("agent", "kind", "owner", "pid", "lstart", "run_id", "project_id", "external", "added", "status", "status_root", "status_base", "tasks",
	        "worker_pid", "worker_lstart", "manual_devices", "provider", "observed_model", "observed_effort", "brief_model", "brief_effort",
	        "work_dir", "job_kind", "brief_path")
	evidence = {k: entry[k] for k in keys if k in entry}
	receipt = dict(project=PC.folder_key(home.PROJECT), before=_digest(previous), after=_digest(entry), evidence=evidence)
	if processes.identity_state(entry.get("worker_pid"), entry.get("worker_lstart")) != "alive":
		raise KitError("agent-add: worker identity unconfirmed")
	if os.path.exists(path) and sf.read_json(path) != receipt:
		raise KitError("agent-add: unresolved external launch, run maintenance before retrying")
	sf.write_file(path, json.dumps(receipt))
	running.write_procs(rows)
	os.unlink(path)


def recover(dry):
	"""Replay a pending observation only for an unchanged job and a matching live worker."""
	actions, warnings = [], []
	if not os.path.isdir(_directory()):
		return actions, warnings
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		for file in sorted(os.listdir(_directory())):
			if not file.endswith(".json"):
				continue
			path = os.path.join(_directory(), file)
			rec = PC.state_files().read_json(path, {}, dict)
			entry = rec.get("evidence")
			if (rec.get("project") != PC.folder_key(home.PROJECT) or not isinstance(entry, dict)
			    or not entry.get("agent") or not entry.get("run_id") or file != _digest(entry["agent"]) + ".json"):
				warnings.append("unverified external launch receipt " + file)
				continue
			status, rows, _ = PC.state_files().load_json(running.PROCS, list)
			if status not in ("ok", "missing") or not all(isinstance(r, dict) for r in rows or []):
				warnings.append("cannot verify the process registry")
				break
			rows = rows or []
			name = entry["agent"]
			found = [r for r in rows if r.get("kind") == "agent" and (
				name in (r.get("agent"), r.get("agent_id")) or r.get("run_id") == entry["run_id"]
				or (r.get("worker_pid") == entry.get("worker_pid") and r.get("worker_lstart") == entry.get("worker_lstart")
				    and not (r.get("worker_exit") or r.get("done")))
				or (entry.get("status") and r.get("status") == entry["status"]))]
			prior = found[0] if found else {}
			prior.pop("schema", None)	# Launch receipts hash the registry view, without the storage tag.
			if len(found) == 1 and (_digest(prior) == rec.get("after") or all(prior.get(k) == v for k, v in entry.items())):
				if not dry:
					os.unlink(path)
				continue
			state = processes.identity_state(entry.get("worker_pid"), entry.get("worker_lstart"))
			same = len(found) <= 1 and _digest(prior) == rec.get("before")
			if not same or not entry.get("external") or entry.get("kind") != "agent" or state != "alive":
				if not rec.get("reported"):
					warnings.append("external launch unconfirmed for " + name)
					if not dry:
						PC.state_files().write_file(path, json.dumps(dict(rec, reported=True)))
				if same and state == "dead" and not dry:	# nothing can be recovered: kept as evidence, out of the next attachment's way
					PC.replace_atomic(path, "%s.dead-%s" % (path[:-5], _digest(entry["run_id"])[:12]))
				continue
			if not dry:
				if not found:
					rows.append(prior)
				prior.update(entry)
				prior.setdefault("what", "external worker")
				running.write_procs(rows)
				os.unlink(path)
			actions.append(("would recover" if dry else "recovered") + " external launch for " + name)
	return actions, warnings

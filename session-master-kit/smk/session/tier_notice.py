"""Session-scoped state and delivery of the static model tier reminder."""
import os
import time

from smk.base import platform_compat as PC


NOTICE = ("SUB-AGENT MODEL TIERS: default mid for implementation and review, light for lookups and mechanical work. "
          "Use top for design and deep for research only with --task and --model-reason. "
          "Select the target with master.py brief JOB --provider P --model TIER.")
STATE_FILE = "tier-notices.json"


def first_notice(state, session_id):
	"""Record delivery for this session and master claim; return True when the reminder is due."""
	if not session_id:
		return True
	sid = str(session_id)
	sf = PC.state_files()
	lock = sf.read_json(os.path.join(state, "master.json"), {}, dict)
	owner = str(lock.get("session_id") or lock.get("thread_id") or "")
	fence = lock.get("fence_token") if lock.get("name") and (not owner or owner == sid) else None
	now = time.time()
	fresh = True

	def mark(records):
		"""Refresh the record under the shared state lock, at most once a minute for a seen reminder."""
		nonlocal fresh
		prior = records.get(sid)
		if isinstance(prior, dict) and (fence is None or prior.get("fence") == fence):
			fresh = False
			if isinstance(prior.get("seen"), (int, float)) and 0 <= now - prior["seen"] < 60:
				return None
			prior["seen"] = now
		else:
			records[sid] = {"fence": fence, "seen": now}
		return records

	sf.update_json(os.path.join(state, STATE_FILE), mark, hook=True, fsync=False)
	return fresh


def reset(state, session_id):
	"""Forget a session's delivery when its context has been replaced."""
	path = os.path.join(state, STATE_FILE)
	if not session_id or not os.path.isfile(path):
		return

	def forget(records):
		"""Remove only the entry of the session whose context changed."""
		return records if records.pop(str(session_id), None) is not None else None
	sf = PC.state_files()
	sf.update_json(path, forget, hook=True, fsync=False)


def sweep(state, cutoff, dry):
	"""Remove reminder records last used before CUTOFF, or count them without writing for a dry run."""
	path = os.path.join(state, STATE_FILE)
	if not os.path.isfile(path):
		return 0
	sf = PC.state_files()
	count = 0

	def prune(records):
		"""Drop expired entries while holding the same lock used to record delivery."""
		nonlocal count
		old = [sid for sid, rec in records.items() if not isinstance(rec, dict)
		       or not isinstance(rec.get("seen"), (int, float)) or rec["seen"] < cutoff]
		count = len(old)
		for sid in old:
			del records[sid]
		return records if old else None

	if dry:
		prune(sf.read_json(path, {}, dict))
	else:
		sf.update_json(path, prune, fsync=False)
	return count

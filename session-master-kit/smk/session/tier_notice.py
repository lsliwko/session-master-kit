"""Session-scoped delivery state of the hook notices: the static model tier reminder and the changed-only notice groups."""
import os
import time

from smk.base import platform_compat as PC


NOTICE = ("SUB-AGENT MODEL TIERS: default mid for implementation and review, light for lookups and mechanical work. "
          "Use top for design and deep for research only with --task and --model-reason. "
          "Select the target with master.py brief JOB --provider P --model TIER.")
STATE_FILE = "tier-notices.json"


def _fence(state, sid):
	"""The master claim fence when SID holds the claim (or the lock names no session), else None."""
	lock = PC.state_files().read_json(os.path.join(state, "master.json"), {}, dict)
	owner = str(lock.get("session_id") or lock.get("thread_id") or "")
	return lock.get("fence_token") if lock.get("name") and (not owner or owner == sid) else None


def first_notice(state, session_id):
	"""Record delivery for this session and master claim; return True when the reminder is due."""
	if not session_id:
		return True
	sid = str(session_id)
	sf = PC.state_files()
	fence = _fence(state, sid)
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


def deliver(state, session_id, group, signatures):
	"""Record the notice SIGNATURES ({kind: text}) of GROUP for this session; return (fresh, changed).

	FRESH is True when the session has no record of GROUP yet: a new session, a new master claim, or a context replaced by a
	compaction or clear (reset). CHANGED lists the kinds whose signature differs from the recorded one, including kinds that
	are gone. Callers show a fresh group in full and otherwise only the changed kinds. Without a session id every call is fresh.
	"""
	current = {str(k): str(v) for k, v in signatures.items() if v}
	if not session_id:
		return True, sorted(current)
	sid = str(session_id)
	fence = _fence(state, sid)
	now = time.time()
	result = [True, sorted(current)]

	def mark(records):
		"""Compare and store the group under the shared state lock; skip the write when nothing changed within a minute."""
		prior = records.get(sid)
		if not isinstance(prior, dict) or (fence is not None and prior.get("fence") != fence):
			prior = records[sid] = {"fence": fence, "seen": now}
		groups = prior.get("notices") if isinstance(prior.get("notices"), dict) else {}
		old = groups.get(group)
		if isinstance(old, dict):
			result[0] = False
			result[1] = sorted(k for k in set(old) | set(current) if old.get(k) != current.get(k))
			if not result[1] and isinstance(prior.get("seen"), (int, float)) and 0 <= now - prior["seen"] < 60:
				return None
		groups[group] = current
		prior["notices"] = groups
		prior["seen"] = now
		return records

	PC.state_files().update_json(os.path.join(state, STATE_FILE), mark, hook=True, fsync=False)
	return result[0], result[1]


BINARY_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff", ".svgz", ".pdf", ".zip", ".gz", ".tgz",
                   ".bz2", ".xz", ".7z", ".jar", ".class", ".pyc", ".so", ".dylib", ".dll", ".exe", ".bin", ".wav", ".ogg", ".mp3", ".mp4",
                   ".mov", ".webm", ".ttf", ".otf", ".woff", ".woff2", ".sqlite", ".db", ".docx", ".xlsx", ".pptx", ".xls", ".doc")


def is_binary(path):
	"""True for a picture, archive, media or other binary file: by name, else by a NUL byte in its first 4 KB."""
	if str(path).lower().endswith(BINARY_SUFFIXES):
		return True
	try:
		with open(path, "rb") as f:
			return b"\0" in f.read(4096)
	except OSError:
		return False


def once(state, session_id, kind):
	"""True the first time this session meets the tip KIND, then False for the rest of the session (a compaction keeps it)."""
	if not session_id:
		return True
	key, now, due = str(session_id) + "~tips", time.time(), [True]

	def mark(records):
		"""Record the tip under the shared state lock."""
		rec = records.get(key)
		if not isinstance(rec, dict):
			rec = records[key] = {"seen": now, "tips": []}
		tips = rec.get("tips") if isinstance(rec.get("tips"), list) else []
		if kind in tips:
			due[0] = False
			return None
		rec["tips"], rec["seen"] = tips + [kind], now
		return records

	PC.state_files().update_json(os.path.join(state, STATE_FILE), mark, hook=True, fsync=False)
	return due[0]


TURN_SECONDS = 10	# hooks of one prompt event run side by side and end within this time


def first_hook(state, session_id, kind, hook):
	"""True unless another HOOK already printed the line KIND for this prompt (within TURN_SECONDS): two prompt hooks that
	both carry a line show it once. The same hook always gets True, so the line still comes on every later prompt."""
	if not session_id:
		return True
	key, now, due = str(session_id) + "~turn", time.time(), [True]

	def mark(records):
		"""Claim the line for this hook under the shared state lock."""
		rec = records.get(key)
		if not isinstance(rec, dict):
			rec = records[key] = {"seen": now}
		last = rec.get(kind)
		if isinstance(last, dict) and last.get("hook") != hook and 0 <= now - (last.get("ts") or 0) < TURN_SECONDS:
			due[0] = False
			return None
		rec[kind], rec["seen"] = {"hook": hook, "ts": now}, now
		return records

	PC.state_files().update_json(os.path.join(state, STATE_FILE), mark, hook=True, fsync=False)
	return due[0]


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

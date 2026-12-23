"""One-use exceptions to the home Git policy, serialized with master changes."""
import os
import time
from contextlib import contextmanager

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import settings
from smk.session import home, locking, master_lock, processes


def enabled():
	"""Home is opt-in, even when other folders have a Git policy."""
	guard = home.CONFIG.get("git_guard")
	settings.checked("git", home.CONFIG.get("git"))	# names a wrong value
	return guard is True or guard in ("read-only", "deny") or home.CONFIG.get("git") in ("read-only", "deny", "commit")


AGENT_ENV = ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SESSION_MASTER_PROJECT_ID")	# set in the processes of a started agent


@contextmanager
def master_only(what="The Git gate", session_id=None):
	"""Hold the claim lock while checking identity and changing the permit; WHAT names the caller in a refusal."""
	if any(os.environ.get(k) for k in AGENT_ENV):
		raise KitError(what + " is master-only.")
	me = processes.session_pid()
	os.makedirs(os.path.dirname(master_lock.GUARD), exist_ok=True)
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		lock = master_lock.read_lock() or {}
		if (not me or not lock.get("name") or processes.owner_state(lock) != "alive"
		    or master_lock.owner_mismatch(lock, me, session_id)):
			raise KitError(what + " requires a live master claim by this session.")
		yield {key: lock.get(key) for key in ("pid", "lstart", "fence_token")}


def _log(event, permit, **details):
	"""Record gate transitions without copying Git arguments or messages."""
	row = dict(permit, event=event, time=int(time.time()), **details)
	PC.state_files().append_jsonl(os.path.join(home.STATE, "git-gate.jsonl"), [row], fsync=True)


def open_gate(scope, minutes):
	"""Replace any outstanding permit with one for the current master claim."""
	if not enabled():
		raise KitError('Enable "git_guard": true in the home project configuration first.')
	with master_only() as owner:
		permit = dict(owner=owner, scope=scope, expires=int(time.time()) + 60 * minutes)
		path = os.path.join(home.STATE, "git-gate.json")
		locking.write_json(path, permit)
		try:
			_log("open", permit)
		except OSError:
			locking._unlink_retry(path)
			raise


def consume(command, session_id):
	"""Remove a matching permit before allowing the hook, including under concurrent calls."""
	path = os.path.join(home.STATE, "git-gate.json")
	if not os.path.isfile(path):
		return False
	with master_only(session_id=session_id) as owner:
		permit = locking.read_json(path, {})
		if not isinstance(permit, dict) or permit.get("owner") != owner:
			return False
		expires = permit.get("expires")
		if type(expires) is not int or expires <= time.time():
			locking._unlink_retry(path)
			_log("expired", permit)
			return False
		if permit.get("scope") not in (command, "both"):
			return False
		if not locking._unlink_retry(path):
			return False
		_log("used", permit, command=command)
		return True

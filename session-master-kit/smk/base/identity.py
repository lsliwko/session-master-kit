"""Strict process identity for service transitions and launchers, independent of the master session."""
import os
import re
import sys

from smk.base import platform_compat as PC


def normalize_session_id(value):
	"""Return an opaque, safe CLI session identifier, preserving its case, or None."""
	return value if isinstance(value, str) and re.fullmatch(r"[\w][\w-]*", value) else None


def process_identity(pid, role, project):
	"""Capture a fresh process start token. Never promote an incomplete observation to ownership."""
	if type(pid) is not int or pid <= 1:
		raise OSError("invalid process id")
	start = PC.process_start(pid, fresh=True)
	if not isinstance(start, str) or not start or start == "0":
		raise OSError("cannot determine start identity of pid %d" % pid)
	rec = dict(pid=pid, lstart=start, role=role, project=PC.folder_key(project))
	if pid == os.getpid() and sys.argv and sys.argv[0] and not os.path.isabs(sys.argv[0]):
		rec["relative_script"] = sys.argv[0]
	return rec


def identity_state(pid, start, matches=None):
	"""Strict, uncached identity for a specific run. A command mismatch cannot prove exit."""
	if type(pid) is not int or pid <= 1:
		return "unknown"
	try:
		exists = PC.pid_alive(pid)
		if exists is False:
			return "dead"
		if not exists or not isinstance(start, str) or not start or start == "0":
			return "unknown"
		if matches is None:	# no command line is needed
			row, now = None, PC.process_start(pid, fresh=True)
		else:
			row = PC.fresh_process_row(pid)
			now = row.get("start") if row and row.get("pid") == pid else None
		if not now or now == "0":
			return "unknown"
		if now != start:
			return "dead"
		return "alive" if matches is None or matches(row) else "unknown"
	except (OSError, ValueError, OverflowError):
		return "unknown"


def service_state(rec, role, project, script, action=""):
	"""Verify the launch scope, exact script argument and optional detached generation before signalling."""
	def matches(row):
		"""Require the script in the interpreter's script position, never inside a later argument."""
		cmd = (row.get("cmd") or "").replace("\0", " ")
		paths = {os.path.abspath(script), os.path.realpath(script)}
		relative = rec.get("relative_script")
		if relative and isinstance(relative, str) and not rec.get("detached"):
			cwd = PC.proc_cwd(row["pid"])
			if cwd and os.path.realpath(os.path.join(cwd, relative)) in paths:
				paths.add(relative)
		# The command column may contain an unquoted executable with spaces.
		exe = r'(?:(?:[^\s"]+[/\\])?(?:pythonw?[\d.]*|pypy[\d.]*)(?:\.exe)?|%s)' % re.escape(sys.executable)
		prefix = r'^(?i:"?' + exe + r'"?)\s+(?:-I\s+)?'
		for path in paths:
			match = re.match(prefix + r'"?' + re.escape(path) + r'"?(?=\s|$)', cmd)
			if match:
				args = cmd[match.end():].split()
				if action and args[:1] != [action]:
					return False
				if role == "dashboard":
					if any(flag in args for flag in ("--json", "--once", "--self-test", "--help", "-h")):
						return False
					if "--port" in args:
						i = args.index("--port")
						if args[i + 1:i + 2] != [str(rec.get("port"))]:
							return False
				if rec.get("detached"):
					return bool(rec.get("generation")) and args[-2:] == ["--generation", rec["generation"]]
				return "--generation" not in args
		return False

	key = PC.folder_key(project)
	if rec.get("role", role) != role or rec.get("project", key) != key:
		return "unknown"
	if not rec.get("role") or not rec.get("project") or not rec.get("generation"):
		return identity_state(rec.get("pid"), None)
	return identity_state(rec.get("pid"), rec.get("lstart"), matches)


OWNER_ENV = "SESSION_MASTER_SERVICE_OWNER"	# JSON owner record a master service is started with; kept across self-restarts


def owner_of(lock):
	"""Return the owner record of a service started for the master lock LOCK (session name, fence, process id and start time),
	or None when LOCK does not name a verified process."""
	if (not isinstance(lock, dict) or type(lock.get("pid")) is not int or lock["pid"] <= 1 or not isinstance(lock.get("lstart"), str)
	        or lock["lstart"] in ("", "0") or type(lock.get("fence_token")) is not int):
		return None
	return {"name": str(lock.get("name") or ""), "fence": lock["fence_token"], "pid": lock["pid"], "lstart": lock["lstart"]}


def env_owner(env=None):
	"""Return the owner record in OWNER_ENV of ENV (default os.environ), or None when it is missing or malformed."""
	import json
	raw = (os.environ if env is None else env).get(OWNER_ENV)
	try:
		rec = json.loads(raw) if raw else None
	except ValueError:
		return None
	return rec if isinstance(rec, dict) and type(rec.get("pid")) is int and isinstance(rec.get("lstart"), str) else None


def same_session(a, b):
	"""True when the owner records A and B name the same session process (pid and start time); the fence may differ (a re-claim)."""
	return (isinstance(a, dict) and isinstance(b, dict) and type(a.get("pid")) is int and a.get("pid") == b.get("pid")
	        and isinstance(a.get("lstart"), str) and a["lstart"] not in ("", "0") and a["lstart"] == b.get("lstart"))

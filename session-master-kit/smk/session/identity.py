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
	row = PC.fresh_process_row(pid)
	start = row and row.get("start")
	if not isinstance(start, str) or not start or start == "0" or row.get("pid") != pid:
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
		row = PC.fresh_process_row(pid)
		if not row or row.get("pid") != pid or not row.get("start") or row["start"] == "0":
			return "unknown"
		if row["start"] != start:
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

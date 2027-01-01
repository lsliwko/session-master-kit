"""The warning of the Context window panel that .smk folders are backed up, indexed or not skipped by editors, and its Apply button. The check runs in the
background and its result is kept; the page sends only the name and the token of the preview. The setting "tool_hints" silences it
(false, or "smk-exclude" in its "ignore" list)."""
import hashlib
import os
import shutil
import threading
import time

from smk.dashboard import shared, tool_notice
from smk.upkeep import backup_index

NAME = "smk-exclude"
TTL = 600	# seconds a result is kept; a new or removed .smk folder ends it at once

RECENT = 10	# seconds a result serves the preview, which the page asks again and again while a command runs

_busy = threading.Lock()	# one check or one run at a time
_last = {}	# "at", "key", "result"
_job = {}	# the last run: running, exit_code, output, command


def _silenced():
	ignore = tool_notice._ignored()
	return ignore is None or NAME in ignore


def wait(seconds):
	"""Wait until no check or run goes on; False when it still does after SECONDS."""
	if not _busy.acquire(timeout=seconds):
		return False
	_busy.release()
	return True


def forget():
	"""Drop the kept result and the last run."""
	wait(60)
	_last.clear()
	_job.clear()


def _check():
	"""Check now, keep the result and tell the master about the editors."""
	key = tuple(backup_index.folders())
	result = backup_index.check()
	_last.update(at=time.monotonic(), key=key, result=result)
	backup_index.tell_master(result, shared.M.post)
	return result


def _background(key):
	try:
		_check()
	except Exception as ex:	# a warning must never break the server; the next TTL tries again
		_last.update(at=time.monotonic(), key=key, result=None)
		print("%s check: %s" % (NAME, ex))
	finally:
		_busy.release()


def warning():
	"""The warning of the last check, None without one. Starts a check beside the page when the result is old."""
	try:
		if _silenced():
			return None
		key = tuple(backup_index.folders())
		if (not _last or _last["key"] != key or time.monotonic() - _last["at"] > TTL) and _busy.acquire(blocking=False):
			try:
				threading.Thread(target=_background, args=(key,), name=NAME, daemon=True).start()
			except BaseException:
				_busy.release()
				raise
		result = _last.get("result")
		if not result or not (backup_index.system_open(result) or result["editors"]):
			return None
		return dict(tool=NAME, text=backup_index.WHY, lines=backup_index.lines(result), command=backup_index.command_text(result),
		            apply=bool(backup_index.commands(result)), editors=backup_index.editor_lines(result["missing"]))
	except Exception:	# a warning must never break the panel
		return None


def skip_request():
	"""The text of the request to the master, looked up now; "" when there is nothing to ask."""
	return "" if _silenced() else backup_index.skip_request()


def _token(argvs):
	return hashlib.sha256(repr(argvs).encode()).hexdigest()


def _plan(fresh=False):
	"""(result, argument lists) of a check that is a few seconds old at most; FRESH: of one made now."""
	if _silenced():
		raise tool_notice.Refused("There is no warning about .smk folders.")
	result = _last.get("result")
	if fresh or not result or time.monotonic() - _last["at"] > RECENT or _last["key"] != tuple(backup_index.folders()):
		key = tuple(backup_index.folders())
		result = backup_index.check()
		_last.update(at=time.monotonic(), key=key, result=result)
	argvs = backup_index.commands(result)
	if not argvs:
		raise tool_notice.Refused("There is nothing to run. Refresh the panel.")
	return result, argvs


def _view(command, token):
	return dict(tool=NAME, command=command, text=backup_index.WHY, token=token, last=dict(_job) or None)


def preview(_name):
	"""What Apply would run, the token that Apply wants back and the last run."""
	if _job.get("running") and not _silenced():
		return _view(_job["command"], "")
	try:
		result, argvs = _plan()
	except tool_notice.Refused:
		if _silenced() or not _job:
			raise
		return _view(_job["command"], "")
	return _view(backup_index.command_text(result), _token(argvs))


def _run(argvs):
	code, out = None, []
	try:
		path = os.environ.get("PATH", os.defpath)
		for argv in argvs:
			if not backup_index.current(argv):
				code = 1
				out.append("Stopped: a folder of the command is no longer the .smk folder of a project.")
				break
			code, text = tool_notice._run([shutil.which(argv[0], path=path) or argv[0], *argv[1:]], path)
			out.append(text)
			if code != 0:
				break
		_check()
	finally:
		_job.update(running=False, exit_code=code, output="\n".join(t for t in out if t))
		_busy.release()


def apply(_name, token):
	"""Run what the preview with TOKEN showed, then check again."""
	if _job.get("running"):
		raise tool_notice.Refused("This command is already running.")
	if not _busy.acquire(timeout=10):
		raise tool_notice.Refused("A check is going on: try again.")
	try:
		result, argvs = _plan(fresh=True)
		if _token(argvs) != token:
			raise tool_notice.Refused("The command changed since the preview: preview again.")
		command = backup_index.command_text(result)
		_job.clear()
		_job.update(running=True, exit_code=None, output="", command=command)
		threading.Thread(target=_run, args=(argvs,), daemon=True).start()
	except BaseException:
		_job.pop("running", None)
		_busy.release()
		raise
	return dict(message="Started: %s" % command)

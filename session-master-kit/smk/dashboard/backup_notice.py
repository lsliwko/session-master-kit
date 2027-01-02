"""Context window warnings and Apply for backup, indexing and compression of .smk folders."""
import hashlib
import os
import shutil
import threading
import time

from smk.dashboard import compression_notice, shared, tool_notice
from smk.upkeep import backup_index

NAME = "smk-exclude"
TTL = 600	# seconds a result is kept; a new or removed folder ends it at once
RECENT = 10	# seconds a result serves the preview, which the page asks again and again while a command runs

_busy = threading.Lock()	# one check or one run at a time
_last = {}	# "at", "key", "result"
_job = {}	# the last run: running, exit_code, output, command
_compression_last, _compression_job = {}, {}


def _silenced():
	ignore = tool_notice._ignored()
	return ignore is None or NAME in ignore


def _inactive(name):
	if name == NAME:
		return _silenced()
	block = shared.M.CONFIG.get("compression")
	ignore = tool_notice._ignored()
	return (compression_notice.PLATFORM not in ("win32", "linux") or (isinstance(block, dict) and block.get("enabled") is False)
	        or ignore is None or name in ignore)


def _notice(name):
	return backup_index if name == NAME else compression_notice


def _state(name):
	return (_last, _job) if name == NAME else (_compression_last, _compression_job)


def wait(seconds):
	"""Wait until no check or run goes on; False when it still does after SECONDS."""
	if not _busy.acquire(timeout=seconds):
		return False
	_busy.release()
	return True


def forget():
	"""Drop the kept result and the last run."""
	wait(60)
	for state in (_last, _job, _compression_last, _compression_job):
		state.clear()


def _check(name, notify=False):
	"""Check now and keep the result."""
	last, _ = _state(name)
	notice = _notice(name)
	key = tuple(notice.folders())
	result = notice.check()
	last.update(at=time.monotonic(), key=key, result=result)
	if notify and name == NAME:
		backup_index.tell_master(result, shared.M.post)
	return result


def _background(name, key):
	try:
		_check(name, notify=True)
	except Exception as ex:	# a warning must never break the server; the next TTL tries again
		last, _ = _state(name)
		last.update(at=time.monotonic(), key=key, result=None)
		print("%s check: %s" % (name, ex))
	finally:
		_busy.release()


def _result(name):
	if _inactive(name):
		return None
	last, _ = _state(name)
	key = tuple(_notice(name).folders())
	if (not last or last["key"] != key or time.monotonic() - last["at"] > TTL) and _busy.acquire(blocking=False):
		try:
			threading.Thread(target=_background, args=(name, key), name=name, daemon=True).start()
		except BaseException:
			_busy.release()
			raise
	return last.get("result") if name == NAME or last.get("key") == key else None


def warning():
	"""The warning of the last check, None without one. Starts a check beside the page when the result is old."""
	try:
		result = _result(NAME)
		if not result or not (backup_index.system_open(result) or result["editors"]):
			return None
		return dict(tool=NAME, text=backup_index.WHY, lines=backup_index.lines(result), command=backup_index.command_text(result),
		            apply=bool(backup_index.commands(result)), editors=backup_index.editor_lines(result["missing"]))
	except Exception:	# a warning must never break the panel
		return None


def compression_hint():
	"""The compression warning, in the existing tool hint fields."""
	try:
		result = _result(compression_notice.NAME) or {}
		lines = [line for line, _argv in result.values() if line]
		if lines:
			return dict(tool=compression_notice.NAME, text="\n".join((*lines, compression_notice.WHY)), command="",
			            apply=bool(compression_notice.commands(result)), url="")
	except Exception:	# a warning must never break the panel
		return None


def skip_request():
	"""The text of the request to the master, looked up now; "" when there is nothing to ask."""
	return "" if _silenced() else backup_index.skip_request()


def _token(argvs):
	return hashlib.sha256(repr(argvs).encode()).hexdigest()


def _plan(name, fresh=False):
	"""(result, argument lists) of a check that is a few seconds old at most; FRESH: of one made now."""
	if _inactive(name):
		raise tool_notice.Refused("There is no warning about .smk folders.")
	last, _ = _state(name)
	notice = _notice(name)
	result = last.get("result")
	if fresh or result is None or time.monotonic() - last["at"] > RECENT or last["key"] != tuple(notice.folders()):
		result = _check(name)
	argvs = notice.commands(result)
	if not argvs:
		raise tool_notice.Refused("There is nothing to run. Refresh the panel.")
	return result, argvs


def _view(name, command, token):
	_, job = _state(name)
	return dict(tool=name, command=command, text=_notice(name).WHY, token=token, last=dict(job) or None)


def preview(name):
	"""What Apply would run, the token that Apply wants back and the last run."""
	_, job = _state(name)
	if job.get("running") and not _inactive(name):
		return _view(name, job["command"], "")
	if not _busy.acquire(timeout=10):
		raise tool_notice.Refused("A check is going on: try again.")
	try:
		result, argvs = _plan(name)
	except tool_notice.Refused:
		if _inactive(name) or not job:
			raise
		return _view(name, job["command"], "")
	finally:
		_busy.release()
	return _view(name, _notice(name).command_text(result), _token(argvs))


def _run(name, argvs):
	_, job = _state(name)
	notice = _notice(name)
	code, out = None, []
	try:
		path = os.environ.get("PATH", os.defpath)
		for argv in argvs:
			if _inactive(name) or not notice.current(argv):
				code = 1
				out.append("Stopped: a folder of the command is no longer an eligible .smk folder of a project.")
				break
			code, text = tool_notice._run([shutil.which(argv[0], path=path) or argv[0], *argv[1:]], path)
			out.append(text)
			if code != 0:
				break
		result = _check(name, notify=True)
		if name == compression_notice.NAME and code == 0:
			paths = [notice.target(argv) for argv in argvs]
			unconfirmed = [path for path in paths if result.get(path) != ("", [])]
			if unconfirmed:
				code = 1
				out.append("Compression could not be confirmed for: " + ", ".join(unconfirmed))
	finally:
		if code != 0:
			out.append("Choose Ignore to hide this warning.")
		job.update(running=False, exit_code=code, output="\n".join(t for t in out if t))
		_busy.release()


def apply(name, token):
	"""Run what the preview with TOKEN showed, then check again."""
	_, job = _state(name)
	if job.get("running"):
		raise tool_notice.Refused("This command is already running.")
	if not _busy.acquire(timeout=10):
		raise tool_notice.Refused("A check is going on: try again.")
	try:
		result, argvs = _plan(name, fresh=True)
		if _token(argvs) != token:
			raise tool_notice.Refused("The command changed since the preview: preview again.")
		command = _notice(name).command_text(result)
		job.clear()
		job.update(running=True, exit_code=None, output="", command=command)
		threading.Thread(target=_run, args=(name, argvs), daemon=True).start()
	except BaseException:
		job.pop("running", None)
		_busy.release()
		raise
	return dict(message="Started: %s" % command)

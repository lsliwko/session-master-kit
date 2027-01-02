"""`master.py finish JOB --patch FILE [--result TEXT]`: after the install of a finished job's patch, run the project's steps (`finish_steps` of
the home's settings), agent-done and, with --result, t-done. It stops at the first problem and never repeats a run that was cut off."""
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from smk.agents import registry, status_files, workdirs
from smk.base import platform_compat as PC, suspension
from smk.base.errors import KitError
from smk.cli import options
from smk.copies import patches
from smk.project import record
from smk.session import git_gate, home, running

LOG_MOST = 50 << 20	# bytes of output of one run; a step that goes beyond is stopped
MARK = os.path.join(home.STATE, "finish.mark")	# there from the start of a run to its own end: job and last step


def _entry(job):
	"""The one registry entry of JOB."""
	mine = [e for e in running.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
	if len(mine) != 1 or not mine[0].get("run_id"):
		raise KitError("no single registered agent %s with a run id" % job)
	return mine[0]


def _check_installed(root, patch):
	"""Refuse unless every change of the patch data PATCH is in the folder ROOT, at the lines and with the file modes that it names."""
	why = patches.installed(root, patch)
	if why:
		raise KitError("the patch is not in %s exactly as written: %s" % (root, PC.terminal_text(why)))


def _steps(config, key):
	"""The finish steps of project KEY in the settings CONFIG of the home."""
	steps = (config if key == "home" else (config.get("projects") or {}).get(key) or {}).get("finish_steps", [])
	for step in steps if isinstance(steps, list) else [None]:
		if not (isinstance(step, dict) and set(step) <= {"name", "command", "seconds"} and step.get("name") and isinstance(step["name"], str)
		        and step.get("command") and isinstance(step["command"], list) and all(isinstance(word, str) for word in step["command"])
		        and type(step.get("seconds", 1)) is int and step.get("seconds", 1) > 0):
			raise KitError("finish_steps of project %s: a list of steps, each with a name, a command (a list of words) and, if wanted, seconds" % key)
	return steps


def _state(job, patch):
	"""What has to stay the same during a run: (run id, tasks, project folder, steps), the last two from the settings file as it is now.
	Refused unless the report ends as done and the patch data PATCH is installed."""
	entry = _entry(job)
	tasks = list(entry.get("tasks") or ())
	key = registry.project_for_tasks(tasks, status_files.entry_key(entry))
	now = record.make(home.KIT_DIR)
	root = os.path.realpath(now.registry.folder(key) if now.registry else now.path)
	report = Path(status_files.status_abspath(entry) or os.devnull).read_bytes().decode("utf-8", "replace")
	lines = report.replace("\r\n", "\n").split("\n")
	while lines and (not lines[-1] or lines[-1].startswith("TOKENS:")):	# added by the kit
		lines.pop()
	if lines[-2:-1] != ["STATUS: DONE"] or not lines[-1].startswith("QUESTIONS:"):
		raise KitError("the last two lines of the report of %s have to be exactly STATUS: DONE and QUESTIONS: ..." % job)
	_check_installed(root, patch)
	return entry["run_id"], tasks, root, _steps(now.config, key)


class _Interrupted(KitError):
	"""An admitted command did not finish before the emergency deadline."""


def _run(log, name, command, root, seconds):
	"""Run COMMAND in ROOT with its output at the end of the open file LOG and report it. Its process group ends with it."""
	suspension.require_start()
	began, start, why = time.monotonic(), log.seek(0, 2), None
	drain = None

	def check():
		"""Called while the command runs and after its end."""
		nonlocal drain
		if drain is None and suspension.active():
			drain = time.monotonic() + 60
		if drain is not None and time.monotonic() >= drain and proc.returncode is None:
			raise KitError("half done: look here first: " + MARK)
		if os.fstat(log.fileno()).st_size > LOG_MOST:
			raise KitError("more than %d MB of output" % (LOG_MOST >> 20))
	try:
		with PC.owned_process(command, cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT) as proc:
			code = PC.wait_worker(proc, began + seconds, check)
			PC.end_leftover_group(proc.pid)
		check()
		why = "exit %d" % code if code else None
	except (OSError, KitError, subprocess.TimeoutExpired) as ex:
		why = str(ex)
	log.seek(max(start, log.seek(0, 2) - 65536))
	print("%-4s %s (%.1f s)" % ("FAIL" if why else "ok", name, time.monotonic() - began))
	for line in PC.terminal_text(log.read(65536).decode("utf-8", "replace")).splitlines()[-15 if why else -3:]:
		print("     | " + line)
	if why:
		error = _Interrupted if drain is not None or suspension.active() else KitError
		raise error("%s: %s; log %s" % (name, why, log.name))


def _finish(job, patch, result, log):
	"""One run, from the first step to the last closing command."""
	first = _state(job, patch)
	run_id, tasks, root, steps = first
	if result and not tasks:
		raise KitError("--result, but %s has no task" % job)
	named, master = ",".join(map(str, tasks)), [sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py")]

	def run(name, command, folder, seconds=300):
		"""Compare with the start of the run, note the step in the mark, run it."""
		if _state(job, patch) != first:
			raise KitError("the run of %s, its tasks, its project folder or the steps in the settings changed" % job)
		suspension.require_start()
		with open(MARK, "w", encoding="utf-8") as mark:
			mark.write("%s, last step: %s" % (job, name))
			mark.flush()
			os.fsync(mark.fileno())
		_run(log, name, command, folder, seconds)
	for step in steps:
		run(step["name"], step["command"], root, step.get("seconds", 600))
	run("agent-done", master + ["agent-done", job, "--run-id", run_id], home.REPO)
	if _entry(job).get("outcome") != "DONE":
		raise KitError("agent-done did not record %s as finished" % job)
	if result:
		run("t-done", master + ["t-done", named, "--run-id", run_id, "--", result], home.REPO)
	print("DONE. " + ("Closed: the agent, task " + named if result else "Closed: the agent. No --result, so still open: task " + named if tasks else "Closed: the agent"))


def run(args):
	"""The command; False when the arguments fit no form."""
	found, words = options._read(args, ("--patch", "--result"))
	if len(words) != 1 or "--patch" not in found or any(not v.strip() or v.startswith("-") for v in found.values()):
		return False
	if PC.is_windows():
		raise KitError("finish: not on Windows")
	workdirs.check_job_name(words[0])
	with git_gate.master_only("finish"):	# the closing commands take the claim lock themselves
		pass
	PC.on_stop_signals(signal.default_int_handler)
	try:
		open(MARK, "x").close()
	except FileExistsError:
		said = PC.terminal_text(Path(MARK).read_text("utf-8", "replace")) if os.path.isfile(MARK) else ""
		raise KitError("finish: a run was cut off or still works (%s). Look at what it did; when nothing of it runs any more: rm %s" % (
			said or "before its first step", shlex.quote(MARK))) from None
	try:
		log = Path(home.STATE, "finish-%s.log" % words[0])
		log.unlink(missing_ok=True)
		with open(log, "x+b") as out:	# never through a link
			_finish(words[0], Path(found["--patch"]).read_bytes(), found.get("--result"), out)
		log.unlink()
	except KeyboardInterrupt:	# the mark stays
		raise KitError("finish: interrupted", code=130) from None
	except _Interrupted:
		raise	# leave the last-step mark for recovery
	except Exception as ex:
		os.unlink(MARK)
		raise KitError("finish: %s" % ex) from ex
	os.unlink(MARK)
	return True

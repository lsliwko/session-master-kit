"""Guard of the SMK server: a small process that runs the server as its child, starts it again after a crash and gives it a normal or
higher priority.

`kit_cli.py server-guard` runs `run()`; `launch()` starts it, and `adopt()` for a server that replaced itself and has none. A server
restarts itself as it does without a guard (the old one ends only when the new one is ready) and the guard then watches the new one.
A crash is an exit code other than 0 (or a signal, or any end of a server that is not the guard's child) without a stop request.
After RESTARTS crashes in a row the next one ends the guard; a server that ran for WELL_SECONDS starts the count again."""
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import time

from smk.base import platform_compat as PC
from smk.project import folders

RESTARTS = 3
WELL_SECONDS = 600.0
START_WAIT = 20.0
SERVICE_WAIT = 5.0	# the service manager has this long to start the guard; then it is started directly
POLL = 2.0	# how often a server that is not the guard's child is looked at


def _lock_path(state):
	"""The file whose lock the guard of STATE holds while it runs."""
	return os.path.join(state, "server-guard")


def _stop_path(state):
	"""The stop request of STATE: the guard does not start the server again while it is there."""
	return os.path.join(state, "server-stop-wanted")


def _served_path(state):
	"""The pid of the server the guard of STATE watches."""
	return os.path.join(state, "server-guard-server")


def _ended_path(state):
	"""The pid of the last server of STATE that ended on its own wish."""
	return os.path.join(state, "server-ended")


def _pid_in(path):
	"""The pid written in PATH, or None."""
	try:
		with open(path, encoding="utf-8") as f:
			return int(f.read())
	except (OSError, ValueError):
		return None


def served(state):
	"""The pid of the server the guard of STATE watches or watched last, or None."""
	return _pid_in(_served_path(state))


def ended(state):
	"""Called by a server that ends normally: a guard that is not its parent cannot see its exit status."""
	try:
		PC.state_files().write_file(_ended_path(state), "%d\n" % os.getpid())
	except OSError as ex:
		print("server guard: the end is not recorded: %s" % ex, file=sys.stderr, flush=True)


def alive(state):
	"""True while a guard of STATE runs."""
	return PC.state_files().lock_info(_lock_path(state) + ".lock") is not None


def between_starts(state):
	"""True when a guard of STATE runs and was not told to stop: its server is running or about to."""
	return alive(state) and not os.path.exists(_stop_path(state))


def want_stop(state):
	"""Tell the guard of STATE that the server is stopped on purpose."""
	PC.state_files().write_file(_stop_path(state), "%d\n" % os.getpid())


def _niceness():
	"""The nice value of this process, 0 where the OS has none."""
	return os.getpriority(os.PRIO_PROCESS, 0) if hasattr(os, "getpriority") else 0


def _service_argv(label, argv, log):
	"""The command that has the service manager of the OS run ARGV (at nice 0, output into LOG); None without one."""
	if PC.PLATFORM == "darwin":
		return ["/bin/launchctl", "submit", "-l", label, "-o", log, "-e", log, "--", *argv]
	if PC.PLATFORM.startswith("linux"):
		return ["systemd-run", "--user", "--quiet", "--collect", "--unit=" + label, "--property=KillMode=process",
		        "--property=StandardOutput=append:" + log, "--property=StandardError=append:" + log, "--", *argv]
	return None


def _feed(path, data):
	"""Write DATA into the FIFO PATH once a reader opened it; False when none did within SERVICE_WAIT."""
	end = time.monotonic() + SERVICE_WAIT
	while True:
		try:
			fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
			break
		except OSError:
			if time.monotonic() >= end:
				return False
			time.sleep(0.05)
	try:
		os.set_blocking(fd, True)
		while data:
			data = data[os.write(fd, data):]
	finally:
		os.close(fd)
	return True


def _start_service(cli, spec, tmp, log):
	"""Start the guard through the service manager; True when it took over SPEC. The environment goes through a FIFO, never to disk."""
	label = "smk-server-%s-%d" % (PC.folder_key(spec["project"]), os.getpid())
	fifo = os.path.join(tmp, "spec")
	argv = _service_argv(label, [sys.executable, "-I", cli, "server-guard", fifo, spec["argv"][2]], log)
	if not argv:
		return False
	try:
		os.mkfifo(fifo, 0o600)
		if subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=10).returncode:
			return False
		if _feed(fifo, json.dumps(dict(spec, label=label)).encode("utf-8")):
			return True
	except (OSError, subprocess.TimeoutExpired):
		pass
	_remove_job(label)
	return False


def _remove_job(label):
	"""Remove the launchd job LABEL (launchd would start an ended submitted job again); systemd collects its unit itself."""
	if PC.PLATFORM == "darwin":
		try:
			subprocess.run(["/bin/launchctl", "remove", label], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
		except (OSError, subprocess.TimeoutExpired):
			pass


def _start(cli, spec, tmp, log):
	"""Start the guard with SPEC; return (its process or None when the service manager runs it, a note on its priority or "")."""
	niced, note = _niceness() > 0, ""
	if niced and _start_service(cli, spec, tmp, log):
		return None, note
	if niced:
		note = "priority stays nice %d: no service manager started the server" % _niceness()
	with open(log, "ab") as out:
		proc = subprocess.Popen([sys.executable, "-I", cli, "server-guard", "-", spec["argv"][2]], stdin=subprocess.PIPE, stdout=out,
		                        stderr=out, env=spec["env"], **PC.detach_kwargs_visible())
	try:
		proc.stdin.write(json.dumps(spec).encode("utf-8"))
		proc.stdin.close()
	except OSError:
		pass	# it ended already: the caller reports it
	return proc, note


def launch(cli, argv, state, project, port, env, log):
	"""Start a guard that starts the server ARGV; return (the server's ownership record, a note on its priority or "").

	The caller holds the ownership transition lock. OSError when no server became ready: the folder of the answer is then removed,
	and a guard that finds it gone ends its server and itself."""
	from smk.base import suspension
	suspension.require_start(project)
	tmp = folders.temp_folder(project, "server-guard", dir=state)
	try:
		ready = os.path.join(tmp, "ready")
		proc, note = _start(cli, dict(argv=argv, state=state, project=project, port=port, env=env, ready=ready), tmp, log)
		end = time.monotonic() + START_WAIT
		while time.monotonic() < end:
			ended = proc is not None and proc.poll() is not None
			try:
				with open(ready, encoding="utf-8") as f:
					got = json.load(f)
			except (OSError, ValueError):
				if ended:
					raise OSError("the server guard exited with status %d" % proc.returncode)
				time.sleep(0.05)
				continue
			if "error" in got:
				raise OSError(got["error"])
			return got, note
		raise OSError("the server guard did not become ready")
	finally:
		shutil.rmtree(tmp, ignore_errors=True)


def adopt(cli, argv, state, project, env, log):
	"""Called by a starting server: without a guard (it replaces a server of an earlier version) it starts one that watches it."""
	if alive(state):
		return
	try:
		tmp = folders.temp_folder(project, "server-guard", dir=state)
		try:
			_start(cli, dict(argv=argv, state=state, project=project, port=None, env=env, adopt=os.getpid()), tmp, log)
		finally:
			shutil.rmtree(tmp, ignore_errors=True)
	except OSError as ex:	# the server comes up without one
		print("server guard: not started: %s" % ex, file=sys.stderr, flush=True)


def _read_spec(source):
	"""The start order: from stdin ("-") or from the FIFO SOURCE; None when it cannot be read."""
	try:
		if source == "-":
			return json.loads(sys.stdin.buffer.read())
		fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK)
		try:
			data = b""
			end = time.monotonic() + SERVICE_WAIT
			while time.monotonic() < end:
				if not select.select([fd], [], [], 0.1)[0]:
					continue
				part = os.read(fd, 65536)
				if part:
					data += part
					continue
				if data:
					return json.loads(data)
				time.sleep(0.05)	# no writer yet
		finally:
			os.close(fd)
	except (OSError, ValueError):
		pass
	return None


def _answer(spec, value):
	"""Hand VALUE to the starter once; the starter may be gone, and an adopting order has none."""
	if "ready" not in spec:
		return
	try:
		PC.state_files().write_file(spec["ready"], json.dumps(value), fsync=False)
	except OSError:
		pass


def run(source, report, ownership):
	"""The guard process (OWNERSHIP: smk.dashboard.ownership, passed in by the entry script): take the order from SOURCE, run the server until it ends on purpose or crashed too often (then REPORT(spec,
	text)). Return the exit code."""
	spec = _read_spec(source)
	if spec is None:
		match = source != "-" and PC.PLATFORM == "darwin" and os.environ.get("XPC_SERVICE_NAME", "")
		if match and match.startswith("smk-server-"):	# launchd started an ended job again
			_remove_job(match)
		return 2
	os.environ.clear()
	os.environ.update(spec["env"])
	PC.replacement_ready_file()
	state = spec["state"]
	gave_up = []
	try:
		with PC.state_files().locked(_lock_path(state), SERVICE_WAIT):
			code = _guard(spec, lambda _spec, text: gave_up.append(text), ownership)
		for text in gave_up:	# outside the lock: a start by hand does not wait for the report
			report(spec, text)
		return code
	except OSError as ex:
		print("server guard: %s" % ex, file=sys.stderr, flush=True)
		_answer(spec, {"error": "server guard: %s" % ex})
		return 1
	finally:
		if spec.get("label"):
			sys.stdout.flush()
			sys.stderr.flush()
			_remove_job(spec["label"])	# last: it ends this process


def _spawn(spec, port, ownership):
	"""Start the server as this process's child and publish its record; the transition lock is held by this process or its starter."""
	argv = list(spec["argv"])
	if port:
		argv = argv[:3] + ["--port", str(port)]
	rec = ownership.launch(argv, spec["state"], spec["project"], port, automatic=True, timeout=15, env=dict(spec["env"]), stdin=subprocess.DEVNULL,
	                       stdout=sys.stdout, stderr=sys.stderr, **PC.detach_kwargs_visible())
	return rec, PC.LAST_REPLACEMENT


def _gone(pid):
	"""True when the process PID ended."""
	return PC.pid_alive(pid) is False or PC.pid_zombie(pid) is True


def _live(spec, ownership, wanted):
	"""The record of a running background server of this kit whose pid WANTED accepts, or None (never a `--foreground` one)."""
	for port, path in ownership.records(*ownership.folders(os.path.dirname(spec["argv"][2]))):
		rec = ownership.read(path)
		if (rec and rec.get("detached") and wanted(rec.get("pid")) and not rec.get("stopping")
		    and ownership.state_of(rec, port, spec["project"], spec["argv"][2]) == "alive"):
			return dict(rec, port=port)


class _Adopted:
	"""A running server that is no child of the guard, with the parts of Popen the guard uses. Of its exit status only a normal end is known."""

	def __init__(self, spec, rec, ownership):
		"""Take over the recorded server that the guard watches."""
		self.pid, self.port, self._rec, self._ownership, self._spec = rec["pid"], rec["port"], rec, ownership, spec

	def wait(self):
		"""Wait for its end; 0 when it recorded a normal end, else None."""
		from smk.base import suspension
		polls, ends = 0, PC.EndWatch()
		while not _gone(self.pid):
			if suspension.active(self._spec["project"]) and not suspension.staging(self._spec["project"]):
				return None	# leave a still-draining writer to its own shutdown protocol
			polls += 1
			if not polls % 5 and self._ownership.state_of(self._rec, self.port, self._spec["project"], self._spec["argv"][2]) == "dead":
				break	# another process has the pid now
			ends.wait([self.pid], POLL)
		return 0 if _pid_in(_ended_path(self._spec["state"])) == self.pid else None

	def terminate(self):
		"""Stop it if it is still the recorded server."""
		if self._ownership.state_of(self._rec, self.port, self._spec["project"], self._spec["argv"][2]) == "alive":
			PC.terminate(self.pid)


def _first(spec, ownership):
	"""The server the guard begins with -> (process, port), or (None, None) when there is none to watch. It answers the starter."""
	if spec.get("adopt"):
		end = time.monotonic() + START_WAIT	# its record appears when its parent accepted it
		while time.monotonic() < end:
			rec = _live(spec, ownership, lambda pid: pid == spec["adopt"])
			if rec:
				return _Adopted(spec, rec, ownership), rec["port"]
			if _gone(spec["adopt"]):
				break
			time.sleep(POLL)
		return None, None
	try:
		rec, proc = _spawn(spec, spec["port"], ownership)
	except OSError as ex:
		_answer(spec, {"error": str(ex)})
		return None, None
	if not os.path.isdir(os.path.dirname(spec["ready"])):	# the starter gave up: no server stays behind
		proc.terminate()
		proc.wait()
		return None, None
	_answer(spec, rec)
	return proc, rec["port"]


def _guard(spec, report, ownership):
	"""Watch the server: end with it, watch its replacement, restart it after a crash, or give up."""
	from smk.base import suspension
	suspension.require_start(spec["project"])
	state, project, argv = spec["state"], spec["project"], spec["argv"]
	kit = os.path.dirname(argv[2])
	try:
		os.remove(_stop_path(state))
	except OSError:
		pass
	child = []

	def stop(signum, _frame):
		"""A signal to the guard stops the server too."""
		want_stop(state)
		for proc in child:
			proc.terminate()

	signal.signal(signal.SIGTERM, stop)
	signal.signal(signal.SIGINT, stop)
	proc, port = _first(spec, ownership)
	if not proc:
		return 0 if spec.get("adopt") else 1
	crashes, began = 0, time.monotonic()
	while True:
		if proc:
			child[:] = [proc]
			try:
				PC.state_files().write_file(_served_path(state), "%d\n" % proc.pid)
			except OSError as ex:
				print("server guard: %s" % ex, file=sys.stderr, flush=True)
			if os.path.exists(_stop_path(state)):	# wanted while it started: a signal could not reach it yet
				proc.terminate()
		if proc and not isinstance(proc, _Adopted):
			while proc.poll() is None:
				if suspension.active(project) and not suspension.staging(project):
					return 0	# no restart while the server finishes admitted writes
				try:
					proc.wait(timeout=.5)	# reap a crashed server promptly between emergency checks
				except subprocess.TimeoutExpired:
					pass
		code = proc.wait() if proc else 1
		# A stop writes its request before it ends the server. No lock here: a start that waits for this guard's lock holds it.
		stopped = os.path.exists(_stop_path(state)) or suspension.active(project) and not suspension.staging(project)
		if suspension.active(project) and not suspension.staging(project):
			return 0
		# The replacement is recorded before the old server ends.
		rec = _live(spec, ownership, lambda pid: pid != (proc and proc.pid))
		if stopped:
			if rec:
				_Adopted(spec, rec, ownership).terminate()
			return 0
		if rec:
			proc, port, began = _Adopted(spec, rec, ownership), rec["port"], time.monotonic()
			continue
		if code == 0:
			return 0
		crashes = 1 if proc and time.monotonic() - began >= WELL_SECONDS else crashes + 1
		status = "" if code is None else " with status %d" % code
		print("server guard: the server ended%s (crash %d in a row)" % (status, crashes), file=sys.stderr, flush=True)
		if crashes > RESTARTS:
			report(spec, "the SMK server crashed %d times in a row%s and was not started again"
			       % (crashes, "" if code is None else " (last exit status %d)" % code))
			return 1
		proc = None
		child.clear()
		try:
			with ownership.transition(kit):
				if suspension.active(project) or suspension.present(os.path.join(state, "dashboard.stopped")) or os.path.exists(_stop_path(state)) or not os.path.isfile(argv[2]) or ownership.find(kit, project, starting=True):
					return 0
				rec, proc = _spawn(spec, port, ownership)
				port, began = rec["port"], time.monotonic()
		except OSError as ex:
			print("server guard: the server did not start again: %s" % ex, file=sys.stderr, flush=True)

"""Command-line helper of the kit checkout: dashboard and update (Python 3.12+, standard library only).

  python3 -I session-master-kit/kit_cli.py dashboard  [--dir PROJECT] [--port N] [--stop [--all]] [--foreground]
  python3 -I session-master-kit/kit_cli.py update     [--dir PROJECT] [--sha256 HEX] [--no-pull] [--dry-run] [--no-self-test]
  python3 -I session-master-kit/kit_cli.py exclude-check [--dir PROJECT]

exclude-check: whether the .smk folders are out of the system backup, the file index and the editors (exit 1 when something is open).
PROJECT is the project the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory). dashboard runs the kit installed in PROJECT/session-master-kit/. update works from the kit checkout that contains this file: it
downloads the newest kit archive (https://github.com/lsliwko/session-master-kit/archive/refs/heads/main.zip, or the URL in
$SESSION_MASTER_UPDATE_URL; no git needed), unpacks it into a temporary folder and runs its `master.py install PROJECT`, which keeps
the project's own configuration, plugins and briefs. --no-pull installs from this checkout as it is, without downloading.
Use --sha256 or $SESSION_MASTER_UPDATE_SHA256 to pin a trusted download. A downloaded --dry-run checks the archive only.
--no-self-test is passed on to `install`.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile

try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL
_KIT = globals().get("_KIT", _KL.KIT_DIR)
_KL.install()	# the standalone entry runs with the kit folder off sys.path
from smk.base import platform_compat  # noqa: E402
PC = sys.modules.setdefault("smk_platform_compat", platform_compat)

from smk.dashboard import ownership  # noqa: E402
from smk.session import server_client, server_guard  # noqa: E402

KIT_DIR = _KIT
CHECKOUT = os.path.dirname(KIT_DIR)


def project_dir(arg):
	"""Return the absolute project folder: arg, else $SESSION_MASTER_PROJECT_DIR, else the current directory."""
	return os.path.abspath(os.path.expanduser(arg or os.environ.get("SESSION_MASTER_PROJECT_DIR") or os.getcwd()))


def installed_master(project):
	"""Return the path of PROJECT/session-master-kit/master.py; exit with a hint when the kit is not installed there."""
	p = os.path.join(project, "session-master-kit", "master.py")
	if not os.path.isfile(p):
		sys.exit("no kit installed in %s (expected session-master-kit/master.py); run `kit_cli.py update --dir %s` first" % (project, project))
	return p


def split_opts(args, names, flags=()):
	"""Return (options, rest): options maps each name in names to its value, each flag in flags to True; the rest is every other argument."""
	opts, rest, i = {}, [], 0
	while i < len(args):
		a = args[i]
		if a in names:
			if i + 1 >= len(args):
				sys.exit("missing value after %s" % a)
			opts[a] = args[i + 1]
			i += 2
		elif a in flags:
			opts[a] = True
			i += 1
		else:
			rest.append(a)
			i += 1
	return opts, rest


def _port_open(port):
	"""Return True when something accepts connections on 127.0.0.1:port."""
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
		s.settimeout(0.5)
		return s.connect_ex(("127.0.0.1", port)) == 0


def _running_dashboard(kit, project, states):
	"""Discover dashboards with records in STATES for read-only installation notices."""
	return ownership.find(kit, project, states=states)


def _disarm_guard(rec, pidfile, project):
	"""Ask the guard to stop when the server of REC is the one it watches, or no other server of the kit lives; True when it asked."""
	folder, script = os.path.dirname(pidfile), os.path.join(project, "session-master-kit", "dashboard.py")
	if not rec or not server_guard.between_starts(folder):
		return False
	if rec.get("pid") != server_guard.served(folder) and any(
			path != pidfile and ownership.state_of(ownership.read(path), number, project, script) != "dead"
			for number, path in ownership.records(*ownership.folders(os.path.dirname(script)))):
		return False
	server_guard.want_stop(folder)
	return True


def _stop_dashboard(port, pidfile, project):
	"""Stop only the recorded incarnation, under the dashboard transition lock."""
	rec = ownership.read(pidfile)
	script = os.path.join(project, "session-master-kit", "dashboard.py")
	state = ownership.state_of(rec, port, project, script)
	if state == "dead":
		ownership.clear(pidfile, rec)
		if _disarm_guard(rec, pidfile, project):	# crashed, and its guard is about to start it again
			print("server guard stopped")
			return 0
		print("no dashboard of this project recorded for port %d" % port)
		return 1
	if state != "alive" or not ownership.serving(port, project, rec):
		print("dashboard ownership unconfirmed for port %d; nothing stopped" % port)
		return 1
	_disarm_guard(rec, pidfile, project)
	rec["stopping"] = True
	ownership.publish(pidfile, rec)

	def owned(pid):
		"""Recheck fresh process evidence and the record even during escalation."""
		return pid == rec["pid"] and ownership.read(pidfile) == rec and ownership.state_of(rec, port, project, script) == "alive"

	if not PC.stop_process_wait(rec["pid"], still_owned=owned) or not ownership.clear(pidfile, rec):
		print("dashboard exit unconfirmed for port %d%s" % (port, "" if PC.pid_zombie(rec["pid"]) is not None
		                                                      else " (process state unreadable: no /proc and no ps)"))
		return 1
	print("dashboard on port %d stopped (pid %d)" % (port, rec["pid"]))
	return 0


_CHILD_ENV = (
	"import importlib.util, json, os, sys\n"
	"kit, project = sys.argv[1], sys.argv[2]\n"
	"sys.dont_write_bytecode = True\n"
	"spec = importlib.util.spec_from_file_location('smk_kit_cli_registry', os.path.join(kit, 'providers', '__init__.py'))\n"
	"mod = importlib.util.module_from_spec(spec)\n"
	"spec.loader.exec_module(mod)\n"
	"env = mod.child_env(project)\n"
	"sys.stdout.write(json.dumps(mod.service_env(env) if hasattr(mod, 'service_env') else env))\n")


def _child_env(kit_dir, project):
	"""Return the environment for a process of the kit in KIT_DIR: the registry's child_env(PROJECT) without per-session variables
	(service_env), else only the neutral project variable.
	The registry of the other kit folder runs in a process of its own: a process holds one copy of the package smk."""
	try:
		out = subprocess.run([sys.executable, "-I", "-c", _CHILD_ENV, kit_dir, project], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
		                     stdin=subprocess.DEVNULL, timeout=30, check=True).stdout
		env = json.loads(out.decode("utf-8"))
		if isinstance(env, dict):
			return env
	except Exception:
		pass
	return dict(os.environ, SESSION_MASTER_PROJECT_DIR=project)


def stopped_marker(state):
	"""Path of the marker that `dashboard --stop` leaves in the kit state folder STATE: the dashboard was stopped on purpose."""
	return os.path.join(state, "dashboard.stopped")


def _project_state(kit_dir, project, env):
	"""The state folder of PROJECT as its kit reports it, or None."""
	try:
		out = subprocess.run([sys.executable, "-I", os.path.join(kit_dir, "dashboard.py"), "--startup-check", "--report"], env=env, cwd=project,
		                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60).stdout
		return str(json.loads(out.strip().splitlines()[-1])["state"])
	except (OSError, subprocess.TimeoutExpired, ValueError, IndexError, KeyError, TypeError):
		return None


def _recorded_only(found, kit_dir, project, env):
	"""-> (the dashboards of FOUND that a plain --stop ends, the ports of the others). With several running ones only the one that
	the server record names."""
	script = os.path.join(kit_dir, "dashboard.py")
	live = [(p, f) for p, f in found if ownership.state_of(ownership.read(f), p, project, script) != "dead"]
	if len(live) < 2:
		return found, []
	state = _project_state(kit_dir, project, env)
	rec = server_client.read_record(state) if state else None
	port = rec["port"] if rec and os.path.realpath(str(rec.get("project"))) == os.path.realpath(project) else None
	return [r for r in live if r[0] == port], [p for p, _ in live if p != port]


from smk.base import suspension


def _require_start(project):
	"""Report an operator stop as a normal command refusal."""
	try:
		suspension.require_start(project)
	except OSError as ex:
		sys.exit(str(ex))


def cmd_dashboard(args):
	"""Start the dashboard detached (or stop it with --stop, or run it in this terminal with --foreground) and print its URL."""
	opts, rest = split_opts(args, ("--dir", "--port"), ("--stop", "--all", "--foreground", "--takeover", "--own", "--automatic"))
	if rest:
		sys.exit("usage: dashboard [--dir PROJECT] [--port N] [--stop [--all]] [--foreground]")
	project = project_dir(opts.get("--dir"))
	master = installed_master(project)
	try:
		port = int(opts["--port"]) if opts.get("--port") else None	# None: the first free port from 8765
	except ValueError:
		sys.exit("--port needs a number")
	kit = os.path.dirname(master)
	dash = os.path.join(kit, "dashboard.py")
	env = _child_env(kit, project)
	if port is not None and not 1 <= port <= 65535:
		sys.exit("--port must be between 1 and 65535")
	argv = [sys.executable, "-I", dash] + (["--port", str(port)] if port is not None else [])
	if not opts.get("--stop"):
		_require_start(project)
		if suspension.STAGE in os.environ:
			env[suspension.STAGE] = os.environ[suspension.STAGE]
	if opts.get("--foreground") and not opts.get("--stop"):
		return subprocess.call(argv + (["--automatic"] if opts.get("--automatic") else []), env=env)
	try:
		with ownership.transition(kit) as state:
			if opts.get("--stop"):
				if not opts.get("--takeover"):
					PC.state_files().write_file(stopped_marker(state), time.strftime("%Y-%m-%d %H:%M:%S\n"))
				found = [r for r in ownership.records(*ownership.folders(kit)) if port in (None, r[0])] or ([(port, ownership.marker(state, port))] if port else [])
				if not found:
					if server_guard.alive(state):	# between a crash and the next start, when no server is recorded
						server_guard.want_stop(state)
						print("server guard stopped")
						return 0
					print("no dashboard of this project recorded")
					return 1
				others = []
				if port is None and not opts.get("--all"):
					found, others = _recorded_only(found, kit, project, env)
				code = max([_stop_dashboard(p, f, project) for p, f in found], default=1)
				if others:
					print("%s of this project on port %s not stopped; --stop --all stops every one, --port N one"
					      % ("other dashboards" if found else "no dashboard is in the server record: dashboards",
					         ", ".join(map(str, others))))
				if not code and not opts.get("--takeover"):	# a stop by hand: the master services leave it stopped
					PC.state_files().write_file(stopped_marker(state), time.strftime("%Y-%m-%d %H:%M:%S\n"))
				return code
			ownership.admit(state, opts.get("--automatic"), project)
			running = ownership.find(kit, project, port, starting=True)
			if not running and port is None and not opts.get("--own"):	# --own: the project's server, the one writer of its ledger
				running = ownership.find_shared(project, _KL.providers(KIT_DIR))
			if not running and not server_guard.between_starts(state):
				if port is not None and _port_open(port):
					print("port %d is already in use" % port)
					return 1
				logpath = os.path.join(state, "dashboard-%s.log" % (port or "auto"))
				rec, note = server_guard.launch(globals().get("_SCRIPT", os.path.join(_KIT, "kit_cli.py")), argv, state, project, port, env, logpath)
				print("dashboard started (pid %d): http://127.0.0.1:%d/v2/dashboard" % (rec["pid"], rec["port"]))
				if note:
					print(note)
				return 0
		# A guard that is between two starts of its server: wait for it instead of starting a second one.
		until = time.monotonic() + server_guard.START_WAIT
		while not running and time.monotonic() < until:
			time.sleep(0.2)
			running = ownership.find(kit, project)
		if running and port not in (None, running[0]):
			print("dashboard: the server of this project runs on port %d under its guard; stop it first (--stop) to move it" % running[0])
			return 1
		if running:
			print("dashboard already running (pid %d): http://127.0.0.1:%d/v2/dashboard" % (running[1], running[0]))
			return 0
		print("dashboard: the server guard runs but its server does not answer")
		return 1
	except (OSError, subprocess.TimeoutExpired) as ex:
		print("dashboard: %s" % ex)
		return 1


def cmd_server_guard(args):
	"""Internal: the process that runs the SMK server and starts it again after a crash (smk.session.server_guard)."""
	if len(args) != 2:
		sys.exit("usage: server-guard SPEC SERVER (started by `server`)")
	return server_guard.run(args[0], _guard_gave_up, ownership)


def _guard_gave_up(spec, what):
	"""Write the reason into a start log and post it to the master."""
	project, kit = spec["project"], os.path.dirname(spec["argv"][2])
	log = _StartLog(project, "server guard")
	try:
		r = subprocess.run([sys.executable, "-I", spec["argv"][2], "--startup-check", "--report"], cwd=project, stdin=subprocess.DEVNULL,
		                   capture_output=True, text=True, timeout=60)
		log.state = json.loads(r.stdout.strip().splitlines()[-1]).get("state")
	except (OSError, subprocess.TimeoutExpired, ValueError, IndexError, AttributeError):
		pass
	todo = "see the dashboard log in %s, then start it with smk-server.sh" % spec["state"]
	path = log.finish(False, what, todo)
	try:	# the server is down: the command must not be forwarded to it (that would start another one)
		subprocess.run([sys.executable, "-I", os.path.join(kit, "master.py"), "post", "--from", "smk-server", "%s. Start log: %s" % (what, path)],
		               cwd=project, env=dict(spec["env"], SESSION_MASTER_SERVER="off"), stdin=subprocess.DEVNULL, timeout=60)
	except (OSError, subprocess.TimeoutExpired) as ex:
		print("server guard: not posted to the master: %s" % ex, file=sys.stderr)


START_LOGS, START_LOG_CAP = 20, 256 << 10


def _port_holder_text(port):
	"""Who listens on 127.0.0.1:PORT (pid and name), from the system's own tools; '' when free or unknown."""
	if not port or not _port_open(port):
		return ""
	argv = (["netstat", "-ano", "-p", "tcp"] if PC.is_windows() else ["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN"])
	try:
		out = subprocess.run(argv, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
	except (OSError, subprocess.TimeoutExpired):
		return "in use (holder unknown)"
	rows = [ln for ln in out.splitlines() if (":%d " % port) in ln or (":%d\t" % port) in ln or ln.endswith(":%d" % port)] if PC.is_windows() else out.splitlines()[1:]
	return "in use by " + ("; ".join(" ".join(r.split()[-2:]) if PC.is_windows() else " ".join(r.split()[:2]) for r in rows[:3]) or "unknown")


class _StartLog:
	"""One start attempt of the SMK server: steps with durations, written to <state>/server-start/ (last START_LOGS kept)."""

	def __init__(self, project, reason):
		"""Start the log with the time, the kit, the Python version and the reason."""
		self.t0, self.lines, self.result = time.monotonic(), [], None
		self.project, self.state = project, None
		self.add("time %s, kit %s, python %s (%s)" % (time.strftime("%Y-%m-%d %H:%M:%S %z"), _kit_version_text(), sys.version.split()[0], sys.executable))
		self.add("project %s; command %s; reason %s" % (project, " ".join(sys.argv), reason or "by hand"))

	def add(self, text):
		"""Append TEXT with the milliseconds since the start."""
		self.lines.append("[%6.0f ms] %s" % ((time.monotonic() - self.t0) * 1000, text))

	def finish(self, ok, what, todo=""):
		"""Write the log file with its RESULT line first; return the path."""
		self.result = "RESULT %s: %s%s" % ("ok" if ok else "failed", what, (" -- " + todo) if todo else "")
		folder = os.path.join(self.state or os.environ.get("SESSION_MASTER_DIR") or os.path.join(os.path.expanduser("~"), ".cache",
		                      "claude-master", os.path.basename(self.project.rstrip(os.sep))), "server-start")
		path = os.path.join(folder, "%s-%d.log" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid()))
		text = (self.result + "\n" + "\n".join(self.lines) + "\n")[:START_LOG_CAP]
		try:
			os.makedirs(folder, exist_ok=True)
			with open(path, "w", encoding="utf-8") as f:
				f.write(text)
			for old in sorted(n for n in os.listdir(folder) if n.endswith(".log"))[:-START_LOGS]:
				os.remove(os.path.join(folder, old))
		except OSError as ex:
			path = "(not written: %s)" % ex
		return path


def cmd_server(args):
	"""Start the SMK server of a project (dashboard + API) or say that it runs; --stop stops the recorded one (--all: every one of the project); --status only reports (exit 0 running,
	1 not running) and never starts one; every start attempt writes a start log."""
	opts, rest = split_opts(args, ("--dir", "--port", "--reason"), ("--stop", "--all", "--start", "--quiet", "--status"))
	if rest or (opts.get("--status") and (opts.get("--stop") or opts.get("--start"))):
		sys.exit("usage: server [--dir PROJECT] [--port N] [--stop [--all] | --status]")
	project = project_dir(opts.get("--dir"))
	if opts.get("--status"):
		try:
			kit = os.path.dirname(installed_master(project))
		except SystemExit as ex:
			print("SMK server not running: no installed kit in %s (%s)" % (project, ex))
			return 1
		port = opts.get("--port")
		running = ownership.find(kit, project, *([int(port)] if port and port.isdigit() else []))
		if running and PC.pid_alive(running[1]):
			print("SMK server running at http://127.0.0.1:%d/v2/dashboard (pid %d)" % (running[0], running[1]))
			return 0
		print("SMK server not running for %s" % project)
		return 1
	if opts.get("--stop"):
		return cmd_dashboard(["--dir", project, "--stop"] + (["--port", opts["--port"]] if opts.get("--port") else []) + (["--all"] if opts.get("--all") else []))
	_require_start(project)
	log, quiet = _StartLog(project, opts.get("--reason")), bool(opts.get("--quiet"))

	def fail(what, todo):
		"""Finish the log as failed and print the reason and the next step."""
		path = log.finish(False, what, todo)
		print("SMK server did not start: %s. %s. Start log: %s" % (what, todo, path), file=sys.stderr)
		if not quiet:
			print("\n".join(log.lines), file=sys.stderr)
		return 1

	if sys.version_info < (3, 12):
		log.add("python %s is older than 3.12" % sys.version.split()[0])
		return fail("Python %s is too old" % sys.version.split()[0], "install Python 3.12 or newer and run the kit with it")
	try:
		master = installed_master(project)
	except SystemExit as ex:
		log.add("no kit in the project: %s" % ex)
		return fail("no installed kit in %s" % project, "install the kit into the project")
	kit = os.path.dirname(master)
	env = _child_env(kit, project)
	t = time.monotonic()
	try:
		r = subprocess.run([sys.executable, "-I", os.path.join(kit, "dashboard.py"), "--startup-check", "--report"], env=env, cwd=project,
		                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
	except (OSError, subprocess.TimeoutExpired) as ex:
		log.add("startup check could not run: %s" % ex)
		return fail("the startup check did not run", "see the start log")
	log.add("startup check: exit %d in %.0f ms" % (r.returncode, (time.monotonic() - t) * 1000))
	report = None
	for line in reversed(r.stdout.splitlines()):
		try:
			report = json.loads(line)
			break
		except ValueError:
			continue
	if isinstance(report, dict):
		log.state = report.get("state")
		for k in ("state", "state_writable", "free_mb", "ledger", "ledger_bad_line", "ledger_error", "database", "database_schema",
		          "database_check", "master"):
			if k in report:
				log.add("%s: %s" % (k, report[k]))
	if r.returncode or not isinstance(report, dict):
		log.add("output of the startup check:\n" + (r.stdout[-4000:] + r.stderr[-8000:]).rstrip())
		last = (r.stderr.strip().splitlines() or ["exit %d" % r.returncode])[-1]
		return fail("startup check failed (%s)" % last[:200], "fix the reported error (configuration, kit files or Python), then start again")
	if not report.get("state_writable"):
		return fail("the state folder %s is not writable" % report.get("state"), "give this user write access to it")
	if isinstance(report.get("free_mb"), int) and report["free_mb"] < 50:
		return fail("only %d MB free in the state folder" % report["free_mb"], "free disk space")
	if report.get("ledger_bad_line"):
		return fail("damaged ledger line %s" % report["ledger_bad_line"].split(":", 1)[0], "restore the ledger file from git or fix that line")
	if opts.get("--reason") and suspension.present(stopped_marker(_KL.kit_state(kit))):
		if opts["--reason"].startswith("client "):
			return fail("dashboard stopped on purpose", "check the ledger before restarting the dashboard")
		sys.exit("dashboard stopped on purpose")
	if str(report.get("database_check", "ok")) not in ("ok",):
		log.add("damaged database: moved aside on the next write and rebuilt from the ledger")
	running = ownership.find(kit, project)
	if running:
		log.add("already running: pid %d port %d" % (running[1], running[0]))
		if report.get("state"):	# its record and hook config may be gone or overwritten
			log.add("server record: %s" % (server_client.republish(report["state"], running[0]),))
		log.finish(True, "already running at http://127.0.0.1:%d (pid %d)" % (running[0], running[1]))
		print("SMK server running at http://127.0.0.1:%d/v2/dashboard (pid %d)" % (running[0], running[1]))
		return 0
	port = opts.get("--port")
	if not port:
		try:
			with open(os.path.join(report["state"], "dashboard-port"), encoding="utf-8") as f:
				port = f.read().strip()
		except OSError:
			port = None
	holder = _port_holder_text(int(port)) if port and port.isdigit() else ""
	log.add("port %s%s" % (port or "auto (from 8765)", (": " + holder) if holder else ": free"))
	if holder and not opts.get("--port"):
		port = None	# the remembered port is taken: the server picks the next free one
	import contextlib, io
	buf = io.StringIO()
	t = time.monotonic()
	with contextlib.redirect_stdout(buf):
		code = cmd_dashboard(["--dir", project, "--own"] + (["--automatic"] if opts.get("--reason") else []) + (["--port", port] if port else []))
	log.add("start: exit %d in %.0f ms: %s" % (code, (time.monotonic() - t) * 1000, buf.getvalue().strip()))

	def may_run():
		"""False when no server of the project lives and no other start is under way: waiting cannot help."""
		try:
			with ownership.transition(kit, wait=0):
				return any(ownership.state_of(ownership.read(path), number, project, os.path.join(kit, "dashboard.py")) != "dead"
				           for number, path in ownership.records(*ownership.folders(kit)))
		except OSError:	# another start holds the lock
			return True

	def wait_running(seconds):
		"""The running server of the project within SECONDS (its ownership probe can miss a busy, just started server); else None."""
		until = time.monotonic() + seconds
		while True:
			found = ownership.find(kit, project)
			if found and PC.pid_alive(found[1]):
				return found
			if time.monotonic() >= until or not may_run():
				return None
			time.sleep(0.2)

	if code:	# starts at the same time: one server wins, the others report it
		running = wait_running(10.0)
		if running:
			log.add("another start won: pid %d port %d" % (running[1], running[0]))
			log.finish(True, "already running at http://127.0.0.1:%d (pid %d)" % (running[0], running[1]))
			print("SMK server running at http://127.0.0.1:%d/v2/dashboard (pid %d)" % (running[0], running[1]))
			return 0
	if code:
		tail, state_kit = "", _KL.kit_state(kit)
		for name in sorted((n for n in os.listdir(state_kit) if n.startswith("dashboard-") and n.endswith(".log")), key=lambda n: os.path.getmtime(os.path.join(state_kit, n)))[-1:]:
			with open(os.path.join(state_kit, name), encoding="utf-8", errors="replace") as f:
				tail = f.read()[-6000:]
		log.add("last output of the server:\n" + tail.rstrip())
		return fail(buf.getvalue().strip() or "the server exited at start", "see the last output in the start log")
	time.sleep(0.2)
	running = wait_running(10.0)
	if not running:
		return fail("the server died right after the start", "see the last output in the start log")
	log.finish(True, "started at http://127.0.0.1:%d (pid %d)" % (running[0], running[1]))
	print("SMK server started at http://127.0.0.1:%d/v2/dashboard (pid %d)" % (running[0], running[1]))
	return 0


UPDATE_URL = "https://github.com/lsliwko/session-master-kit/archive/refs/heads/main.zip"
MAX_DOWNLOAD = 32 << 20
MAX_EXPANDED = 128 << 20
MAX_MEMBER = 16 << 20
MAX_MEMBERS = 4096


class _UpdateError(ValueError):
	"""A fixed preflight diagnostic safe to print without disclosing the download location."""


def _check_directory(path):
	"""Bound the central directory before ZipFile allocates one object per member."""
	with open(path, "rb") as src:
		size = src.seek(0, os.SEEK_END)
		src.seek(max(0, size - 65557))
		tail = src.read(65557)
	at = tail.rfind(b"PK\x05\x06")
	if at < 0 or at + 22 > len(tail):
		raise _UpdateError("invalid ZIP directory")
	disk, start, entries, count, length, offset, comment = struct.unpack_from("<4H2IH", tail, at + 4)
	if (disk or start or entries != count or count > MAX_MEMBERS or length > 2 << 20
	        or at + 22 + comment != len(tail) or offset + length + 22 + comment != size):
		raise _UpdateError("unsupported or oversized ZIP directory")
	return count


def _members(archive, count):
	"""Validate portable member names, types, expansion and a unique installer before extraction."""
	members, names, installers = [], set(), []
	total = 0
	if len(archive.infolist()) != count:
		raise _UpdateError("inconsistent ZIP directory")
	for item in archive.infolist():
		name = item.filename
		parts = (name[:-1] if item.is_dir() else name).split("/")
		key = "/".join(parts).casefold()
		if (name != item.orig_filename or len(name) > 1024 or len(parts) > 40 or key in names
		        or any(not part or part.endswith((" ", ".")) or re.search(r'[\\:\x00-\x1f<>"|?*]', part)
		               or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0]) for part in parts)):
			raise _UpdateError("unsafe or duplicate ZIP path")
		names.add(key)
		mode = stat.S_IFMT(item.external_attr >> 16)
		if (mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG) or item.flag_bits & 1
		        or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
			raise _UpdateError("unsupported ZIP member")
		total += item.file_size
		if item.file_size > MAX_MEMBER or total > MAX_EXPANDED or (item.is_dir() and item.file_size):
			raise _UpdateError("expanded archive too large")
		if not item.is_dir():
			members.append((item, parts))
			if parts[-2:] == ["session-master-kit", "master.py"]:
				installers.append(parts[:-1])
	if len(installers) != 1:
		raise _UpdateError("expected exactly one kit installer")
	return members, installers[0]


def download_kit(url, dest, sha256=None):
	"""Download the zip archive at URL (http(s) or file://), unpack it into DEST and return the kit folder (the one with master.py) in it.
	Raises OSError, zipfile.BadZipFile or ValueError; nothing outside DEST is written."""
	if sha256 is not None and not re.fullmatch("[0-9a-fA-F]{64}", sha256):
		raise _UpdateError("expected 64 hexadecimal SHA-256 digits")
	if urllib.parse.urlsplit(url).scheme not in ("file", "https", "http"):
		raise _UpdateError("unsupported download scheme")
	zpath = os.path.join(dest, "kit.zip")
	digest = hashlib.sha256()
	deadline = time.monotonic() + 60
	received = 0
	with PC.urlopen_https(url, 60) as r, open(zpath, "xb") as f:
		while True:
			chunk = r.read(min(65536, MAX_DOWNLOAD - received + 1))
			received += len(chunk)
			if received > MAX_DOWNLOAD or time.monotonic() > deadline:
				raise _UpdateError("download exceeds size or time limit")
			if not chunk:
				break
			digest.update(chunk)
			f.write(chunk)
	if sha256 is not None and digest.hexdigest() != sha256.lower():
		raise _UpdateError("SHA-256 mismatch")
	count = _check_directory(zpath)
	root = os.path.join(dest, "unpacked")
	with zipfile.ZipFile(zpath) as z:
		members, kit = _members(z, count)
		os.mkdir(root)
		remaining = MAX_EXPANDED
		for item, parts in members:
			path = os.path.join(root, *parts)
			os.makedirs(os.path.dirname(path), exist_ok=True)
			written = 0
			with z.open(item) as src, open(path, "xb") as dst:
				while True:
					chunk = src.read(min(65536, remaining + 1, item.file_size - written + 1))
					if not chunk:
						break
					remaining -= len(chunk)
					written += len(chunk)
					if remaining < 0 or written > item.file_size:
						raise _UpdateError("expanded archive too large")
					dst.write(chunk)
				if written != item.file_size:
					raise _UpdateError("incomplete ZIP member")
	return os.path.join(root, *kit)


INSTALL_FLAGS = ("--dry-run", "--no-self-test")	# options of `update` that go to `master.py install` unchanged


def cmd_update(args):
	"""Update PROJECT's kit from the newest GitHub archive (unless --no-pull: from this checkout), then `master.py install PROJECT`."""
	opts, rest = split_opts(args, ("--dir", "--sha256"), ("--no-pull",) + INSTALL_FLAGS)
	if rest or ("--sha256" in opts and opts.get("--no-pull")):
		usage = "usage: update [--dir PROJECT] [--sha256 HEX] [--no-pull] [--dry-run] [--no-self-test]"
		if "--rollback" in rest:
			usage += "\n  --rollback was removed. Failed installs still restore automatically."
		sys.exit(usage)
	project = project_dir(opts.get("--dir"))
	if os.path.realpath(project) == os.path.realpath(CHECKOUT):
		sys.exit("%s is the kit checkout itself; give the installed project with --dir PROJECT" % project)
	kit = KIT_DIR
	tmp = None
	if not opts.get("--no-pull"):
		url = os.environ.get("SESSION_MASTER_UPDATE_URL") or UPDATE_URL
		tmp = _KL.providers(KIT_DIR).temp_folder(project, "update")
		try:
			kit = download_kit(url, tmp, opts.get("--sha256", os.environ.get("SESSION_MASTER_UPDATE_SHA256")))
		except Exception as e:
			shutil.rmtree(tmp, ignore_errors=True)
			reason = str(e) if isinstance(e, _UpdateError) else "check the archive and network"
			print("download failed (%s); nothing installed. Check the source or use --no-pull." % reason)
			return 1
		print("downloaded and checked kit archive")
	argv = [sys.executable, "-I", os.path.join(kit, "master.py"), "install", project] + [f for f in INSTALL_FLAGS if opts.get(f)]
	try:
		if tmp and opts.get("--dry-run"):
			print("dry run: archive preflight complete, installer skipped")
			return 0
		return subprocess.call(argv)
	finally:
		if tmp:
			shutil.rmtree(tmp, ignore_errors=True)


def _kit_version_text():
	"""The kit version (from the VERSION file, through the version function of master.py); loaded only when help is printed."""
	try:
		return _KL.load("smk_master_for_version", os.path.join(_KIT, "master.py")).kit_version()
	except Exception:
		return "unknown"


def cmd_exclude_check(args):
	"""exclude-check [--dir PROJECT]: run the check of the kit installed in PROJECT and return its exit code."""
	opts, rest = split_opts(args, ("--dir",))
	if rest:
		sys.exit("unknown argument: %s" % rest[0])
	project = project_dir(opts.get("--dir"))
	return subprocess.call([sys.executable, "-I", installed_master(project), "exclude-check"], cwd=project)


def main(argv=None):
	"""Dispatch the sub-command named by the first argument and return its exit code."""
	a = list(sys.argv[1:] if argv is None else argv)
	cmds = {"dashboard": cmd_dashboard, "server": cmd_server, "server-guard": cmd_server_guard, "update": cmd_update,
	        "exclude-check": cmd_exclude_check}
	if not a or a[0] in ("-h", "--help") or a[0] not in cmds:
		print("Session Master Kit " + _kit_version_text())
		print(__doc__)
		return 0 if (not a or a[0] in ("-h", "--help")) else 2
	if len(a) > 1 and a[1] in ("-h", "--help"):
		print((cmds[a[0]].__doc__ or "").split("\n")[0])
		print(__doc__)
		return 0
	return cmds[a[0]](a[1:])


if __name__ == "__main__":
	sys.exit(main())

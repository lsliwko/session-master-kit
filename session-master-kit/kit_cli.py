#!/usr/bin/env python3
"""Command-line helper behind the root-folder scripts tasks-add, tasks-list, dashboard and update (.sh and .bat; Python 3.8+, standard library only).

  python3 -I session-master-kit/kit_cli.py tasks-add  [--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]
  python3 -I session-master-kit/kit_cli.py tasks-list [--dir PROJECT] [--project LABEL] [--all] [--full | --flat] [--paused] [--only-provider PROVIDER]
  python3 -I session-master-kit/kit_cli.py dashboard  [--dir PROJECT] [--port N] [--stop] [--foreground]
  python3 -I session-master-kit/kit_cli.py update     [--dir PROJECT] [--no-pull] [--dry-run] [--no-self-test] [--rollback]

PROJECT is the project the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory). tasks-add, tasks-list and
dashboard run the kit installed in PROJECT/session-master-kit/. update works from the kit checkout that contains this file: it
downloads the newest kit archive (https://github.com/lsliwko/session-master-kit/archive/refs/heads/main.zip, or the URL in
$SESSION_MASTER_UPDATE_URL; no git needed), unpacks it into a temporary folder and runs its `master.py install PROJECT`, which keeps
the project's own configuration, plugins and briefs. --no-pull installs from this checkout as it is, without downloading.
--no-self-test and --rollback are passed on to `install` (--rollback downloads nothing).
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
CHECKOUT = os.path.dirname(KIT_DIR)


def project_dir(arg):
	"""Return the absolute project folder: arg, else $SESSION_MASTER_PROJECT_DIR, else the current directory."""
	return os.path.abspath(os.path.expanduser(arg or os.environ.get("SESSION_MASTER_PROJECT_DIR") or os.getcwd()))


def installed_master(project):
	"""Return the path of PROJECT/session-master-kit/master.py; exit with a hint when the kit is not installed there."""
	p = os.path.join(project, "session-master-kit", "master.py")
	if not os.path.isfile(p):
		sys.exit("no kit installed in %s (expected session-master-kit/master.py); run update.sh/update.bat --dir %s first" % (project, project))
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


def cmd_tasks_add(args):
	"""Add a task to the project's task ledger with `master.py t-add`; --project sets the task's project label. Without a label the
	task is stored as "(master decides)" and a post asks the master session to set the project. Return the exit code."""
	opts, rest = split_opts(args, ("--dir", "--project", "--title", "--source", "--after"))
	if not opts.get("--title"):
		sys.exit("usage: tasks-add [--dir PROJECT] [--project LABEL] --title TITLE [--source S] [--after DEPENDENCIES] [TEXT ...]")
	master = installed_master(project_dir(opts.get("--dir")))
	argv = [sys.executable, "-I", master, "t-add", "--title", opts["--title"]]
	if opts.get("--source"):
		argv += ["--source", opts["--source"]]
	if "--after" in opts:
		argv += ["--after", opts["--after"]]
	argv.append(" ".join(rest) if rest else opts["--title"])
	env = dict(os.environ)
	if opts.get("--project"):
		env["MASTER_TASK_PROJECT"] = opts["--project"]
	if env.get("MASTER_TASK_PROJECT"):
		return subprocess.call(argv, env=env)
	kit = os.path.dirname(master)
	providers = _KL.providers(KIT_DIR)
	if providers.configured_project_name(providers.load_config(os.path.dirname(kit), kit)):
		return subprocess.call(argv, env=env)
	env["MASTER_TASK_PROJECT"] = "(master decides)"	# ledger.PROJECT_UNDECIDED
	code = subprocess.call(argv, env=env)
	if code == 0:
		subprocess.call([sys.executable, "-I", master, "post", "--from", "tasks-add", f"New task without a project: {opts['--title']}. "
		                 "Set it now: find it with `master.py t-list --unassigned`, then `master.py t-project N NAME`"], env=env)
	return code


def cmd_tasks_list(args):
	"""Print the current (open) tasks of the project with `master.py t-list`; --all adds the closed ones. Return the exit code."""
	opts, rest = split_opts(args, ("--dir", "--project", "--only-provider"), ("--all", "--full", "--flat", "--paused"))
	if rest:
		sys.exit("usage: tasks-list [--dir PROJECT] [--project LABEL] [--all] [--full | --flat] [--paused] [--only-provider PROVIDER]")
	argv = [sys.executable, "-I", installed_master(project_dir(opts.pop("--dir", None))), "t-list"]
	for name, value in opts.items():
		argv += [name] if value is True else [name, value]
	return subprocess.call(argv)


def _port_open(port):
	"""Return True when something accepts connections on 127.0.0.1:port."""
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
		s.settimeout(0.5)
		return s.connect_ex(("127.0.0.1", port)) == 0


def _page_ok(port, project=None):
	"""Return True when 127.0.0.1:port answers like a dashboard (a plain web page does not count); with PROJECT only a dashboard of that project."""
	try:
		if project:
			with urllib.request.urlopen("http://127.0.0.1:%d/api/v2/meta" % port, timeout=3) as r:
				return json.loads(r.read().decode("utf-8"))["data"]["project_key"] == PC.folder_key(project)
		with urllib.request.urlopen("http://127.0.0.1:%d/api/server-id" % port, timeout=3) as r:
			return r.status == 200 and bool(json.loads(r.read().decode("utf-8")).get("server_id"))
	except Exception:
		return False


def _own_dashboards(state):
	"""Return [(port, pidfile)] for the pid files `dashboard-PORT.pid` in STATE, sorted by port."""
	found = []
	try:
		names = os.listdir(state)
	except OSError:
		return found
	for name in names:
		m = re.match(r"dashboard-(\d+)\.pid$", name)
		if m:
			found.append((int(m.group(1)), os.path.join(state, name)))
	return sorted(found)


def _running_dashboard(state, project):
	"""Return (port, pid) of a dashboard of PROJECT that still runs (live pid that is dashboard.py and serves PROJECT on its port), else None."""
	for port, pidfile in _own_dashboards(state):
		try:
			with open(pidfile, encoding="utf-8") as f:
				pid = int(f.read().strip())
		except (OSError, ValueError):
			continue
		if PC.pid_alive(pid) is not False and "dashboard.py" in (PC.command_line_of(pid) or "") and _page_ok(port, project):
			return port, pid
	return None


def _stop_dashboard(port, pidfile, project):
	"""Stop the dashboard of PROJECT recorded in PIDFILE for PORT after checking that the pid still is a dashboard and the port serves PROJECT; print one line, return the exit code."""
	try:
		with open(pidfile, encoding="utf-8") as f:
			pid = int(f.read().strip())
		if _port_open(port) and not _page_ok(port, project):	# the port belongs to another program or project: the pid file is stale
			os.remove(pidfile)
			print("port %d is not served by a dashboard of this project; stale pid file removed, nothing stopped" % port)
			return 1
		dash = os.path.join(project, "session-master-kit", "dashboard.py")
		cmd = PC.command_line_of(pid) if pid > 0 and PC.pid_alive(pid) else None
		if not cmd or not any(PC.names_path(cmd, path) for path in (dash, os.path.realpath(dash))):
			os.remove(pidfile)
			print("no dashboard of this project confirmed for pid %d; stale pid file removed, nothing stopped" % pid)
			return 1
		PC.terminate(pid)
		os.remove(pidfile)
		print("dashboard on port %d stopped (pid %d)" % (port, pid))
		return 0
	except (OSError, ValueError):
		print("no dashboard of this project recorded for port %d" % port)
		return 1


_CHILD_ENV = (
	"import importlib.util, json, os, sys\n"
	"kit, project = sys.argv[1], sys.argv[2]\n"
	"sys.dont_write_bytecode = True\n"
	"spec = importlib.util.spec_from_file_location('smk_kit_cli_registry', os.path.join(kit, 'providers', '__init__.py'))\n"
	"mod = importlib.util.module_from_spec(spec)\n"
	"spec.loader.exec_module(mod)\n"
	"sys.stdout.write(json.dumps(mod.child_env(project)))\n")


def _child_env(kit_dir, project):
	"""Return the environment for a process of the kit in KIT_DIR: the registry's child_env(PROJECT), else only the neutral project variable.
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


def cmd_dashboard(args):
	"""Start the dashboard detached (or stop it with --stop, or run it in this terminal with --foreground) and print its URL."""
	opts, rest = split_opts(args, ("--dir", "--port"), ("--stop", "--foreground"))
	if rest:
		sys.exit("usage: dashboard [--dir PROJECT] [--port N] [--stop] [--foreground]")
	project = project_dir(opts.get("--dir"))
	master = installed_master(project)
	try:
		port = int(opts["--port"]) if opts.get("--port") else None	# None: the first free port from 8765
	except ValueError:
		sys.exit("--port needs a number")
	dash = os.path.join(os.path.dirname(master), "dashboard.py")
	state = os.path.join(os.path.dirname(master), ".state")
	env = _child_env(os.path.dirname(master), project)
	if opts.get("--stop"):
		if port is not None:
			return _stop_dashboard(port, os.path.join(state, "dashboard-%d.pid" % port), project)
		found = _own_dashboards(state)
		if not found:
			print("no dashboard of this project recorded")
			return 1
		return max(_stop_dashboard(p, f, project) for p, f in found)
	if opts.get("--foreground"):
		if port is None:
			return subprocess.call([sys.executable, "-I", dash], env=env)
		print("dashboard: http://127.0.0.1:%d/v2/dashboard" % port)
		return subprocess.call([sys.executable, "-I", dash, "--port", str(port)], env=env)
	if port is None:
		running = _running_dashboard(state, project)
		if running:
			print("dashboard already running (pid %d): http://127.0.0.1:%d/v2/dashboard" % (running[1], running[0]))
			return 0
	elif _port_open(port):
		own = _page_ok(port, project)
		print("port %d is already in use%s: http://127.0.0.1:%d/v2/dashboard" % (port, " by a dashboard of this project" if own else " by another project or program", port))
		return 0 if own else 1
	os.makedirs(state, exist_ok=True)
	logpath = os.path.join(state, "dashboard-%s.log" % (port or "auto"))
	kw = PC.detach_kwargs_visible()
	argv = [sys.executable, "-I", dash] + (["--port", str(port)] if port is not None else [])
	with open(logpath, "ab") as log:	# the child inherits the handle; the parent closes its copy
		proc = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kw)
	if port is not None:
		with open(os.path.join(state, "dashboard-%d.pid" % port), "w", encoding="utf-8") as f:
			f.write(str(proc.pid))
	deadline = time.time() + 15
	while time.time() < deadline:
		if proc.poll() is not None:
			print("dashboard exited with code %s; see %s" % (proc.returncode, logpath))
			return 1
		for found, pidfile in ([(port, None)] if port is not None else _own_dashboards(state)):
			try:
				mine = pidfile is None or open(pidfile, encoding="utf-8").read().strip() == str(proc.pid)
			except OSError:
				mine = False
			if mine and _port_open(found):
				print("dashboard started (pid %d): http://127.0.0.1:%d/v2/dashboard" % (proc.pid, found))
				return 0
		time.sleep(0.2)
	print("dashboard did not answer within 15 s; see %s" % logpath)
	return 1


UPDATE_URL = "https://github.com/lsliwko/session-master-kit/archive/refs/heads/main.zip"


def download_kit(url, dest):
	"""Download the zip archive at URL (http(s) or file://), unpack it into DEST and return the kit folder (the one with master.py) in it.
	Raises OSError, zipfile.BadZipFile or ValueError; nothing outside DEST is written."""
	zpath = os.path.join(dest, "kit.zip")
	with PC.urlopen_https(url, 60) as r, open(zpath, "wb") as f:
		while True:
			chunk = r.read(1 << 16)
			if not chunk:
				break
			f.write(chunk)
	root = os.path.realpath(os.path.join(dest, "unpacked"))
	with zipfile.ZipFile(zpath) as z:
		for n in z.namelist():
			if not os.path.realpath(os.path.join(root, n)).startswith(root + os.sep):
				raise ValueError("unsafe path in the archive: %s" % n)
		z.extractall(root)
	for dirpath, _dirs, files in os.walk(root):
		if os.path.basename(dirpath) == "session-master-kit" and "master.py" in files:
			return dirpath
	raise ValueError("the archive holds no session-master-kit/master.py")


INSTALL_FLAGS = ("--dry-run", "--no-self-test", "--rollback")	# options of `update` that go to `master.py install` unchanged


def cmd_update(args):
	"""Update PROJECT's kit from the newest GitHub archive (unless --no-pull: from this checkout), then `master.py install PROJECT`."""
	opts, rest = split_opts(args, ("--dir",), ("--no-pull",) + INSTALL_FLAGS)
	if rest:
		sys.exit("usage: update [--dir PROJECT] [--no-pull] [--dry-run] [--no-self-test] [--rollback]")
	project = project_dir(opts.get("--dir"))
	if os.path.realpath(project) == os.path.realpath(CHECKOUT):
		sys.exit("%s is the kit checkout itself; give the installed project with --dir PROJECT" % project)
	kit = KIT_DIR
	tmp = None
	if not opts.get("--no-pull") and not opts.get("--rollback"):
		url = os.environ.get("SESSION_MASTER_UPDATE_URL") or UPDATE_URL
		tmp = _KL.providers(KIT_DIR).temp_folder(project, "update")
		try:
			kit = download_kit(url, tmp)
		except Exception as e:
			shutil.rmtree(tmp, ignore_errors=True)
			print("download of %s failed (%s); nothing installed. Check the network, or use --no-pull." % (url, e))
			return 1
		print("downloaded %s" % url)
	argv = [sys.executable, "-I", os.path.join(kit, "master.py"), "install", project] + [f for f in INSTALL_FLAGS if opts.get(f)]
	try:
		return subprocess.call(argv)
	finally:
		if tmp:
			shutil.rmtree(tmp, ignore_errors=True)


def _kit_version_text():
	"""The kit version (from the VERSION file, through the version function of master.py); loaded only when help is printed."""
	try:
		return _KL.load("smk_master_for_version", os.path.join(os.path.dirname(os.path.abspath(__file__)), "master.py")).kit_version()
	except Exception:
		return "unknown"


def main(argv=None):
	"""Dispatch the sub-command named by the first argument and return its exit code."""
	a = list(sys.argv[1:] if argv is None else argv)
	cmds = {"tasks-add": cmd_tasks_add, "tasks-list": cmd_tasks_list, "dashboard": cmd_dashboard, "update": cmd_update}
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

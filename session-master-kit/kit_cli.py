#!/usr/bin/env python3
"""Command-line helper behind the root-folder scripts add-task, dashboard and update (.sh and .bat; Python 3.8+, standard library only).

  python3 -I session-master-kit/kit_cli.py add-task  [--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]
  python3 -I session-master-kit/kit_cli.py dashboard [--dir PROJECT] [--port N] [--stop] [--foreground]
  python3 -I session-master-kit/kit_cli.py update    [--dir PROJECT] [--no-pull] [--dry-run]

PROJECT is the project the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory). add-task and
dashboard run the kit installed in PROJECT/session-master-kit/. update works from the kit checkout that contains this file: it
downloads the newest kit archive (https://github.com/lsliwko/session-master-kit/archive/refs/heads/main.zip, or the URL in
$SESSION_MASTER_UPDATE_URL; no git needed), unpacks it into a temporary folder and runs its `master.py install PROJECT`, which keeps
the project's own configuration, plugins and briefs. --no-pull installs from this checkout as it is, without downloading.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()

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


def cmd_add_task(args):
	"""Add a task to the project's task ledger with `master.py t-add`; --project sets the task's project label. Return the exit code."""
	opts, rest = split_opts(args, ("--dir", "--project", "--title", "--source"))
	if not opts.get("--title"):
		sys.exit("usage: add-task [--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]")
	master = installed_master(project_dir(opts.get("--dir")))
	argv = [sys.executable, "-I", master, "t-add", "--title", opts["--title"]]
	if opts.get("--source"):
		argv += ["--source", opts["--source"]]
	argv.append(" ".join(rest) if rest else opts["--title"])
	env = dict(os.environ)
	if opts.get("--project"):
		env["MASTER_TASK_PROJECT"] = opts["--project"]
	return subprocess.call(argv, env=env)


def _port_open(port):
	"""Return True when something accepts connections on 127.0.0.1:port."""
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
		s.settimeout(0.5)
		return s.connect_ex(("127.0.0.1", port)) == 0


def _page_ok(port):
	"""Return True when 127.0.0.1:port answers /api/server-id like a dashboard (a plain web page does not count)."""
	try:
		with urllib.request.urlopen("http://127.0.0.1:%d/api/server-id" % port, timeout=3) as r:
			return r.status == 200 and bool(json.loads(r.read().decode("utf-8")).get("server_id"))
	except Exception:
		return False


def _child_env(kit_dir, project):
	"""Return the environment for a process of the kit in KIT_DIR: the registry's child_env(PROJECT), else only the neutral project variable."""
	try:
		import importlib.util
		spec = importlib.util.spec_from_file_location("smk_kit_cli_registry", os.path.join(kit_dir, "providers", "__init__.py"))
		mod = importlib.util.module_from_spec(spec)
		prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
		try:
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
		return mod.child_env(project)
	except Exception:
		return dict(os.environ, SESSION_MASTER_PROJECT_DIR=project)


def cmd_dashboard(args):
	"""Start the dashboard detached (or stop it with --stop, or run it in this terminal with --foreground) and print its URL."""
	opts, rest = split_opts(args, ("--dir", "--port"), ("--stop", "--foreground"))
	if rest:
		sys.exit("usage: dashboard [--dir PROJECT] [--port N] [--stop] [--foreground]")
	project = project_dir(opts.get("--dir"))
	master = installed_master(project)
	try:
		port = int(opts.get("--port") or 8765)
	except ValueError:
		sys.exit("--port needs a number")
	dash = os.path.join(os.path.dirname(master), "dashboard.py")
	state = os.path.join(os.path.dirname(master), ".state")
	pidfile = os.path.join(state, "dashboard-%d.pid" % port)
	url = "http://127.0.0.1:%d/v2/dashboard" % port
	env = _child_env(os.path.dirname(master), project)
	if opts.get("--stop"):
		try:
			with open(pidfile, encoding="utf-8") as f:
				pid = int(f.read().strip())
			if _port_open(port) and not _page_ok(port):	# the port belongs to another program: the pid file is stale
				os.remove(pidfile)
				print("port %d is not served by a dashboard; stale pid file removed, nothing stopped" % port)
				return 1
			PC.terminate(pid)
			os.remove(pidfile)
			print("dashboard on port %d stopped (pid %d)" % (port, pid))
			return 0
		except (OSError, ValueError):
			print("no dashboard of this project recorded for port %d" % port)
			return 1
	if opts.get("--foreground"):
		print("dashboard: " + url)
		return subprocess.call([sys.executable, "-I", dash, "--port", str(port)], env=env)
	if _port_open(port):
		print("port %d is already in use%s: %s" % (port, " by a dashboard" if _page_ok(port) else " by another program", url))
		return 0 if _page_ok(port) else 1
	os.makedirs(state, exist_ok=True)
	logpath = os.path.join(state, "dashboard-%d.log" % port)
	kw = PC.detach_kwargs_visible()
	with open(logpath, "ab") as log:	# the child inherits the handle; the parent closes its copy
		proc = subprocess.Popen([sys.executable, "-I", dash, "--port", str(port)], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kw)
	with open(pidfile, "w", encoding="utf-8") as f:
		f.write(str(proc.pid))
	deadline = time.time() + 15
	while time.time() < deadline:
		if proc.poll() is not None:
			print("dashboard exited with code %s; see %s" % (proc.returncode, logpath))
			return 1
		if _port_open(port):
			print("dashboard started (pid %d): %s" % (proc.pid, url))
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


def cmd_update(args):
	"""Update PROJECT's kit from the newest GitHub archive (unless --no-pull: from this checkout), then `master.py install PROJECT`."""
	opts, rest = split_opts(args, ("--dir",), ("--no-pull", "--dry-run"))
	if rest:
		sys.exit("usage: update [--dir PROJECT] [--no-pull] [--dry-run]")
	project = project_dir(opts.get("--dir"))
	if os.path.realpath(project) == os.path.realpath(CHECKOUT):
		sys.exit("%s is the kit checkout itself; give the installed project with --dir PROJECT" % project)
	kit = KIT_DIR
	tmp = None
	if not opts.get("--no-pull"):
		url = os.environ.get("SESSION_MASTER_UPDATE_URL") or UPDATE_URL
		tmp = tempfile.mkdtemp(prefix="smk-update-")
		try:
			kit = download_kit(url, tmp)
		except Exception as e:
			shutil.rmtree(tmp, ignore_errors=True)
			print("download of %s failed (%s); nothing installed. Check the network, or use --no-pull." % (url, e))
			return 1
		print("downloaded %s" % url)
	argv = [sys.executable, "-I", os.path.join(kit, "master.py"), "install", project]
	if opts.get("--dry-run"):
		argv.append("--dry-run")
	try:
		return subprocess.call(argv)
	finally:
		if tmp:
			shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
	"""Dispatch the sub-command named by the first argument and return its exit code."""
	a = list(sys.argv[1:] if argv is None else argv)
	cmds = {"add-task": cmd_add_task, "dashboard": cmd_dashboard, "update": cmd_update}
	if not a or a[0] in ("-h", "--help") or a[0] not in cmds:
		print(__doc__)
		return 0 if (not a or a[0] in ("-h", "--help")) else 2
	if len(a) > 1 and a[1] in ("-h", "--help"):
		print((cmds[a[0]].__doc__ or "").split("\n")[0])
		print(__doc__)
		return 0
	return cmds[a[0]](a[1:])


if __name__ == "__main__":
	sys.exit(main())

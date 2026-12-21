#!/usr/bin/env python3
"""Command-line helper behind the root-folder scripts tasks-add, tasks-list, dashboard and update (.sh and .bat; Python 3.8+, standard library only).

  python3 -I session-master-kit/kit_cli.py tasks-add  [--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]
  python3 -I session-master-kit/kit_cli.py tasks-list [--dir PROJECT] [--project LABEL] [--all] [--full | --flat] [--paused] [--only-provider PROVIDER]
  python3 -I session-master-kit/kit_cli.py dashboard  [--dir PROJECT] [--port N] [--stop] [--foreground]
  python3 -I session-master-kit/kit_cli.py update     [--dir PROJECT] [--sha256 HEX] [--no-pull] [--dry-run] [--no-self-test]

PROJECT is the project the kit is installed in (default: $SESSION_MASTER_PROJECT_DIR, else the current directory). tasks-add, tasks-list and
dashboard run the kit installed in PROJECT/session-master-kit/. update works from the kit checkout that contains this file: it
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

from smk.dashboard import ownership  # noqa: E402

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


def _running_dashboard(state, project):
	"""Discover dashboards for read-only installation notices."""
	return ownership.find(state, project)


def _stop_dashboard(port, pidfile, project):
	"""Stop only the recorded incarnation, under the dashboard transition lock."""
	rec = ownership.read(pidfile)
	script = os.path.join(project, "session-master-kit", "dashboard.py")
	state = ownership.state_of(rec, port, project, script)
	if state == "dead":
		ownership.clear(pidfile, rec)
		print("no dashboard of this project recorded for port %d" % port)
		return 1
	if state != "alive" or not ownership.serving(port, project, rec):
		print("dashboard ownership unconfirmed for port %d; nothing stopped" % port)
		return 1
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


def cmd_dashboard(args):
	"""Start the dashboard detached (or stop it with --stop, or run it in this terminal with --foreground) and print its URL."""
	opts, rest = split_opts(args, ("--dir", "--port"), ("--stop", "--foreground", "--takeover"))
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
	if port is not None and not 1 <= port <= 65535:
		sys.exit("--port must be between 1 and 65535")
	argv = [sys.executable, "-I", dash] + (["--port", str(port)] if port is not None else [])
	if opts.get("--foreground") and not opts.get("--stop"):
		return subprocess.call(argv, env=env)
	try:
		with ownership.transition(state):
			if opts.get("--stop"):
				found = ownership.records(state) if port is None else [(port, ownership.marker(state, port))]
				if not found:
					print("no dashboard of this project recorded")
					return 1
				code = max(_stop_dashboard(p, f, project) for p, f in found)
				if not code and not opts.get("--takeover"):	# a stop by hand: the master services leave it stopped
					PC.state_files().write_file(stopped_marker(state), time.strftime("%Y-%m-%d %H:%M:%S\n"))
				return code
			running = ownership.find(state, project, port, starting=True)
			if not running and port is None:
				running = ownership.find_shared(project, _KL.providers(KIT_DIR))
			if running:
				print("dashboard already running (pid %d): http://127.0.0.1:%d/v2/dashboard" % (running[1], running[0]))
				return 0
			if port is not None and _port_open(port):
				print("port %d is already in use" % port)
				return 1
			logpath = os.path.join(state, "dashboard-%s.log" % (port or "auto"))
			with open(logpath, "ab") as log:
				rec = ownership.launch(argv, state, project, port, timeout=15, env=env, stdin=subprocess.DEVNULL,
				                       stdout=log, stderr=log, **PC.detach_kwargs_visible())
			try:
				os.remove(stopped_marker(state))
			except OSError:
				pass
			print("dashboard started (pid %d): http://127.0.0.1:%d/v2/dashboard" % (rec["pid"], rec["port"]))
			return 0
	except (OSError, subprocess.TimeoutExpired) as ex:
		print("dashboard: %s" % ex)
		return 1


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

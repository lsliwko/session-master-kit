"""One-time move of the side files that older kits kept in a project, and removal of what killed processes left there.

Older means before 15.1.0. Install and the daily maintenance call clean(). Locks go when no process of an old kit uses them any more (smk.base.side_files), backups
and running files move to the side folders outside the project. Python standard library only."""
import glob
import os
import shutil
import time
from pathlib import Path

from smk.base import platform_compat as PC
from smk.base import side_files
from smk.project import folders
from smk.session.home import INSTALL_MARKER
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

_MADE_AGAIN = ("pycache", "python", ".gitignore", "dashboard.lock", INSTALL_MARKER)


def clean(root, kit, ledger, quality, views, providers, state=None):
	"""Clean the project ROOT with the kit folder KIT and the state folder STATE: LEDGER, the model QUALITY file, the VIEWS (questions, tasks)
	and the hook files of PROVIDERS -> the old paths that are gone."""
	root, kit, ledger, quality = Path(root), Path(kit), Path(ledger), Path(quality)
	views = [Path(v) for v in views]
	settings = [root / p.hook_file(host) for p in providers for host in p.HOOK_TEMPLATE_HOSTS]
	notes = ledger.parent / "master-improvement-ledger.jsonl"
	locks = [(ledger, ".flock", (".views.json",)), (quality, ".flock", ()), (notes, ".self-test.lock", ())] + [(p, ".lock", ()) for p in settings]
	written = [*views, ledger, quality, *settings] + [root / p.SKILL_PATH for p in providers if p.SKILL_PATH]
	running = []	# where the server, the task loop and the index watcher write
	if state:
		running = [state, _KL.kit_state(str(kit)), *glob.glob(os.path.join(glob.escape(str(state)), "plugins", "*"))]
		running += [os.path.join(state, *parts) for parts in (("server-requests",), ("server-waiting",), ("server-waiting", "done"))]
	gone = side_files.clean_project(views, locks, [p.parent for p in written] + [kit, root / folders.TEMP / folders.TEMP_FILES, *running], settings)
	exports = str(ledger) + ".decision-exports.json"
	if os.path.isfile(exports):
		side_files.adopt(ledger, ".decision-exports.json")
		if not os.path.lexists(exports):
			gone.append(exports)
	return gone + side_files.clean_noted(root) + move_kit_state(kit, state)


def _dashboard_runs(folder):
	"""True while a process of a dashboard record in FOLDER lives."""
	for path in glob.glob(os.path.join(glob.escape(folder), "dashboard-*.pid")):
		try:
			with open(path, encoding="utf-8") as f:
				if PC.pid_alive(int(f.read())) is not False:
					return True
		except (OSError, ValueError):
			continue
	return False


_STATE_FILES = ("master.json", "master.json.flock", "master-inbox.jsonl", "procs.json", folders.OWNER_FILE)


def _holds_state(folder, state):
	"""True when FOLDER is, or holds, the state folder of a project: STATE, the one that the environment names, or one that its files show."""
	place = os.path.join(os.path.realpath(folder), "")
	return (any(d and os.path.join(os.path.realpath(d), "").startswith(place) for d in (state, folders.env_state_dir()))
	        or any(os.path.lexists(os.path.join(folder, n)) for n in _STATE_FILES))


def move_kit_state(kit, state=None):
	"""Move the running files of KIT from KIT/.state (kits before 15.1.0) to kit_loader.kit_state() -> the old paths. Compiled code and the
	recorded interpreter are made again; a name that exists there already is kept with the time added; an open file waits, and so do the
	record and the lock of a running dashboard, which uses them until it restarts. A KIT/.state that is the state folder of the project (STATE) stays."""
	old, new, gone = os.path.join(kit, ".state"), _KL.kit_state(kit), []
	if os.path.islink(old) or not os.path.isdir(old) or _holds_state(old, state):
		return gone
	keep = ("dashboard.lock", "dashboard-") if _dashboard_runs(old) else ()
	os.makedirs(new, exist_ok=True)
	for name in sorted(os.listdir(old)):
		path, target = os.path.join(old, name), os.path.join(new, name)
		try:
			# an unfinished install: the next one takes it over. Windows cannot remove a file under its lock, so an empty one stays too
			if name == INSTALL_MARKER and (os.path.getsize(path) or PC.is_windows()):
				continue
			if name.startswith(keep) and not name.endswith(".log"):
				continue
			if name in _MADE_AGAIN:
				shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
			else:
				if os.path.lexists(target):
					target += ".old-" + time.strftime("%Y%m%d-%H%M%S")
				shutil.move(path, target)
			gone.append(path)
		except OSError:
			continue
	try:
		os.rmdir(old)
	except OSError:
		pass
	return gone

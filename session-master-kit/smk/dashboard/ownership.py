"""Dashboard transitions shared by the server and the checkout command."""
import contextlib
import json
import os
import re
import urllib.request

from smk.base import platform_compat as PC
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL
from smk.session import identity


def folders(kit):
	"""The folders with the dashboard records of the kit folder KIT: kit_loader.kit_state(KIT) and KIT/.state, where a dashboard that a kit
	before 15.1.0 started keeps its record and lock until it restarts."""
	return _KL.kit_state(kit), os.path.join(kit, ".state")


@contextlib.contextmanager
def transition(kit, **wait):
	"""One lock covers automatic port selection, explicit starts, stops and restarts -> the folder for new records. While KIT/.state holds
	records its lock is taken too."""
	state, old = folders(kit)
	with PC.state_files().locked(os.path.join(state, "dashboard"), **wait):
		with PC.state_files().locked(os.path.join(old, "dashboard"), **wait) if records(old) else contextlib.nullcontext():
			yield state


def marker(state, port):
	"""Keep the numeric PID file for existing readers."""
	return os.path.join(state, "dashboard-%d.pid" % port)


def read(path):
	"""A legacy PID is a hint. Only a matching sidecar can authorize a stop."""
	try:
		with open(path, encoding="utf-8") as f:
			pid = int(f.read())
	except FileNotFoundError:
		return None
	except ValueError:
		return {}
	rec = PC.state_files().read_json(path + ".json", {}, dict)
	return rec if rec.get("pid") == pid else {"pid": pid}


def publish(path, rec):
	"""Publish from the transition lock holder only."""
	PC.state_files().write_file(path + ".json", json.dumps(rec))
	PC.state_files().write_file(path, str(rec["pid"]))


def clear(path, rec):
	"""A delayed shutdown must leave the next listener's files alone."""
	if not rec or read(path) != rec:
		return False
	os.remove(path)
	if rec.get("generation"):
		os.remove(path + ".json")
	return True


def state_of(rec, port, project, script):
	"""Require a process bound to this exact dashboard and port."""
	if rec is None:
		return "dead"
	if rec.get("port", port) != port or (rec.get("generation") and rec.get("port") != port):
		return "unknown"
	return identity.service_state(rec, "dashboard", project, script)


def serving(port, project, rec, member=None):
	"""Match the listener to this project and, for current records, to this server instance."""
	try:
		opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
		with opener.open("http://127.0.0.1:%d/api/v2/meta" % port, timeout=3) as response:
			meta = json.loads(response.read().decode("utf-8"))["data"]
		if not isinstance(meta, dict):
			return False
		if member and (not rec.get("generation") or not isinstance(meta.get("machine_projects"), dict)
		               or member not in meta["machine_projects"]):
			return False
		return meta["project_key"] == PC.folder_key(project) and (
			not rec.get("generation") or rec.get("server_id") and meta.get("server_id") == rec["server_id"])
	except (OSError, ValueError, KeyError, TypeError):
		return False


def records(*states):
	"""Enumerate only service markers in the folders STATES, excluding locks and temporary files."""
	return sorted((int(m[1]), os.path.join(state, m[0])) for state in states if os.path.isdir(state) for name in os.listdir(state)
	              for m in [re.fullmatch(r"dashboard-(\d{1,5})\.pid", name)] if m and 1 <= int(m[1]) <= 65535)


def find(kit, project, port=None, starting=False, member=None, states=()):
	"""The running dashboard of the kit folder KIT; its records lie in STATES (default folders(KIT)).

	A read-only probe may skip uncertainty. Under the transition lock it prevents a second launch."""
	script = os.path.join(kit, "dashboard.py")
	uncertain = None
	for number, path in records(*(states or folders(kit))):
		if port is not None and number != port:
			continue
		rec = read(path)
		status = state_of(rec, number, project, script)
		if status == "dead":
			if starting:
				clear(path, rec)
			continue
		pid = rec.get("pid") if rec else None
		legacy = (not rec.get("generation") and type(pid) is int and pid > 1 and PC.pid_alive(pid) is True
		          and "dashboard.py" in (PC.command_line_of(pid) or ""))
		if (status == "alive" or legacy) and not rec.get("stopping") and serving(number, project, rec, member):
			return number, pid
		uncertain = number
	if starting and uncertain:
		raise OSError("dashboard ownership or exit unconfirmed for port %d" % uncertain)


def find_shared(project, providers):
	"""Find a verified dashboard that lists this installation. Never claim or clean another server's markers."""
	if providers.env_state_dir() and not os.environ.get("SESSION_MASTER_STATE_ROOT"):
		return None
	path = os.path.join(providers.state_root(), providers.MACHINE_FOLDER, "projects.json")
	rows = PC.state_files().read_json(path, {}, dict)
	key = providers.project_id(project)
	if key not in rows:
		return None
	for other, row in rows.items():
		if other == key or not isinstance(row, dict):
			continue
		root, state = row.get("project"), row.get("state")
		if not all(isinstance(p, str) and "\0" not in p and os.path.isabs(p) for p in (root, state)):
			continue
		if providers.project_id(root) != other or providers.state_owner(state) != root:
			continue
		try:
			found = find(os.path.join(root, "session-master-kit"), root, member="machine:" + key)
		except OSError:
			continue
		if found:
			return found


def admit(state, automatic, project=None):
	"""Under the transition lock only a fresh hand start can release a dashboard stop."""
	from smk.base import suspension
	suspension.require_start(project)
	hold = os.path.join(state, "dashboard.stopped")
	if suspension.present(hold):
		if automatic or suspension.staging(project):
			raise OSError("dashboard stopped on purpose")
		os.remove(hold)


def launch(argv, state, project, port, version=None, timeout=10, previous=None, automatic=False, **kwargs):
	"""The parent accepts one private readiness receipt, then commits ownership before releasing the lock."""
	admit(state, automatic or previous is not None or version is not None, project)
	generation = os.urandom(16).hex()

	def accept(proc, data):
		"""Reject a stale, wrong-port or wrong-version child even when the listener is open."""
		try:
			rec = json.loads(data)
		except ValueError as ex:
			raise OSError("invalid dashboard readiness record") from ex
		bound = rec.get("port") if isinstance(rec, dict) else None
		if (type(bound) is not int or not 1 <= bound <= 65535 or (port and bound != port)
		    or rec.get("generation") != generation or rec.get("pid") != proc.pid or not rec.get("server_id")
		    or not rec.get("detached") or (version and rec.get("version") != version)
		    or state_of(rec, bound, project, argv[2]) != "alive" or proc.poll() is not None):
			raise OSError("dashboard readiness or process identity mismatch")
		path = marker(state, bound)
		if read(path) != previous:
			raise OSError("dashboard ownership changed during launch")
		publish(path, rec)
		return rec

	return PC.start_replacement(argv + ["--generation", generation], state, version, timeout, accept=accept, **kwargs)

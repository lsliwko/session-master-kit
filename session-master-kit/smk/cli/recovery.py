"""Private emergency evidence and read-only recovery checks. A report never grants process ownership."""
import contextlib
import hashlib
import json
import os
import shutil
import stat
import time
from pathlib import Path

from smk.base import flat, suspension
from smk.base import platform_compat as PC
from smk.cli import emergency_jobs as jobs, service_control as control
from smk.dashboard import ownership
from smk.install import kit_files, master_hooks
from smk.jobqueue import store
from smk.ledger import access
from smk.session import home, locking, master_lock, running, server_client, server_guard

ROOT = suspension.ROOT
BASE = ROOT / ".smk"
REPORT = BASE / "emergency" / "report.json"
QUEUE = Path(store.location()).resolve()
STATE = Path(home.STATE).resolve()
MARK = suspension.marker()
STAGE = suspension.stages()


def now():
	"""UTC timestamp of a marker or report."""
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def private(folder):
	"""Reject redirected directories instead of writing through links."""
	if folder.resolve() != folder or folder.is_symlink():
		raise OSError("redirected emergency directory " + str(folder))
	folder.mkdir(mode=0o700, exist_ok=True)


def regular(p):
	"""Never follow a link or write to another file through a hard link."""
	if suspension.present(p):
		st = p.lstat()
		if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or p.resolve() != p:
			raise OSError("unsafe emergency file " + str(p))


def encoded(record):
	"""Versioned UTF-8 with one final newline."""
	return (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def latch(original=None):
	"""Set first, even when another process is resuming. Never replace newer evidence."""
	private(BASE)
	regular(MARK)
	try:
		fd = os.open(MARK, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
	except FileExistsError:
		if original is None:
			try:
				os.utime(MARK, follow_symlinks=False)
			except FileNotFoundError:	# transferred after the exclusive create
				latch()
		return
	with os.fdopen(fd, "wb") as f:
		f.write(original if original is not None else encoded(dict(v=1, id=os.urandom(16).hex(), at=now(), by="operator", why="emergency stop")))
		f.flush()
		os.fsync(f.fileno())


def repair_marker():
	"""Only a confirmed stop may replace a truncated automatic marker. Never accept a newer version."""
	regular(MARK)
	try:
		suspension.reason(MARK)
	except json.JSONDecodeError:
		raw = MARK.read_bytes()
		prefix = b'{"v":1,"id":"'
		if not (prefix.startswith(raw) or raw.startswith(prefix)):
			raise
		PC.state_files().write_file(str(MARK), b"", mode=0o600)


@contextlib.contextmanager
def transition(read=False):
	"""No contents in the lock file. A read never creates it."""
	path = BASE / "emergency.lock"
	if not read:
		private(BASE)
	regular(path)
	if read and not suspension.present(path):
		yield
		return
	with os.fdopen(os.open(path, os.O_RDONLY if read else os.O_RDWR | os.O_CREAT, 0o600), "rb" if read else "r+b") as f:
		locking.lock_ex(f, wait=60, record=False)
		yield


def read_report():
	"""Ignore no malformed or newer evidence."""
	regular(REPORT)
	if not REPORT.exists():
		return None
	data = json.loads(REPORT.read_bytes())
	if (data.get("v") != 1 or set(data) != set("v id at home state queue phase items snapshot".split())
	        or [data[k] for k in ("home", "state", "queue")] != list(map(str, (ROOT, STATE, QUEUE)))
	        or data["phase"] not in ("draining", "incomplete", "stopped", "resuming", "resumed")
	        or not isinstance(data["items"], list) or not isinstance(data["snapshot"], list)):
		raise ValueError("invalid or foreign emergency report")
	for item in data["items"]:
		if (set(item) != set("kind name machine run pid lstart state detail".split())
		        or item["kind"] not in ("service", "agent", "job", "helper", "session", "external", "operation")
		        or item["state"] not in ("observed", "pending", "ended", "half-done", "unknown", "external")
		        or not isinstance(item["name"], str) or not isinstance(item["detail"], str)
		        or any(item[k] is not None and not isinstance(item[k], str) for k in ("machine", "run", "lstart"))
		        or item["pid"] is not None and (type(item["pid"]) is not int or item["pid"] < 0)):
			raise ValueError("invalid emergency report item")
	for entry in data["snapshot"]:
		if (set(entry) != set("path copy before after mode mtime_ns atime_ns".split())
		        or not Path(entry["path"]).is_absolute() or Path(entry["copy"]).parent != REPORT.parent / data["id"]):
			raise ValueError("invalid emergency snapshot entry")
	return data


def save(report, phase):
	"""Publish only whole reports."""
	private(REPORT.parent)
	regular(REPORT)
	report["phase"] = phase
	PC.state_files().write_file(str(REPORT), encoded(report), mode=0o600)


def item(kind, name, state, detail="", pid=None, lstart=None, machine=None, run=None):
	"""One observation. Use only live source records to signal."""
	return dict(kind=kind, name=str(name), machine=machine, run=run, pid=pid, lstart=lstart, state=state, detail=detail)


def ledger():
	"""Bind the ledger to this installation before looking up the configured paths."""
	return access.current(flat.submod)


def inventory():
	"""Validate the original JSON before reading the tolerant display views."""
	control.records()
	for name in ("queue", "listener", "keep-awake", "task-loop", "index-watch", "standalone-awake"):
		rec = control.row(control.source(name))
		if rec.get("pid") is not None and (type(rec["pid"]) is not int or rec["pid"] <= 1):
			raise ValueError("invalid pid for " + name)
	for p in (master_lock.LOCK, server_client.record_path(home.STATE), control.PAUSE):
		control.row(p)
	status, rows, why = PC.state_files().load_json(running.PROCS, list)
	if status not in ("missing", "ok"):
		raise ValueError("procs.json damaged %s" % why)
	for entry in rows or ():
		if not isinstance(entry, dict):
			raise ValueError("invalid process entry")
		if entry.get("kind") == "agent":
			if not entry.get("agent"):
				raise ValueError("invalid agent entry")
		elif entry.get("kind") not in (None, "proc") or type(entry.get("pid")) is not int or entry["pid"] <= 1:
			raise ValueError("invalid registered process")
	for port, path in ownership.records(*ownership.folders(home.KIT_DIR)):
		if not ownership.read(path):
			raise ValueError("invalid dashboard record %s" % port)
	return rows or []


def queue_rows():
	"""Read directly to avoid creating the machine queue or its logs during check."""
	from smk.jobqueue import queue_text
	path = QUEUE / "queue.json"
	if not suspension.present(path):
		return []
	data = queue_text.restore(queue_text.decode(path.read_bytes()))
	if not isinstance(data["jobs"], list) or any(type(j.get("id")) is not int or j.get("state") not in (*store.ACTIVE, *store.FINAL, "waiting") for j in data["jobs"]):
		raise ValueError("invalid queue")
	return data["jobs"]


def files():
	"""State and ledger sources, including sealed segments, projections, cursors and current reports."""
	path = Path(ledger().ledger_path())
	yield path
	yield STATE / "question-scripts" / "runs.json"
	yield STATE / "finish.mark"
	for folder in store.old_folders():
		yield Path(folder, "queue.json")
	yield from Path(str(path) + ".history").glob("*")
	if home.TOOLING.get("project_history"):
		from smk.ledger import project_history
		for copy in project_history._copies().values():
			yield from map(Path, copy.parts())
	yield from (Path(p) for p in (master_lock.INBOX, master_lock.INBOX + ".offset", master_lock.INBOX + ".pending", master_lock.CURSOR,
	                              master_lock.LOCK, master_lock.FENCE_FILE, running.PROCS, QUEUE / "queue.json", STATE / "services.json"))
	for name in ("queue", "listener", "keep-awake", "task-loop", "index-watch", "standalone-awake"):
		yield control.source(name)
	for _, p in ownership.records(*ownership.folders(home.KIT_DIR)):
		yield Path(p)
		yield Path(p + ".json")
	for entry in running.read_procs():
		if entry.get("kind") == "agent" and entry.get("status") and not entry.get("archived"):
			target = jobs.status_files.status_abspath(entry, strict=True)
			if target:
				yield Path(target)


def snapshot(report):
	"""Keep the first copy. Never overwrite it on a repeated stop."""
	private(REPORT.parent)
	dest = REPORT.parent / report["id"]
	if dest.parent != REPORT.parent or len(report["id"]) != 32 or any(c not in "0123456789abcdef" for c in report["id"]):
		raise ValueError("invalid snapshot id")
	private(dest)
	kept = {f["path"] for f in report["snapshot"]}
	for path in dict.fromkeys(files()):
		if not path.exists() or str(path.resolve()) in kept:
			continue
		st = path.lstat()
		if not stat.S_ISREG(st.st_mode):
			raise OSError("non-regular snapshot source " + str(path))
		copy = dest / os.urandom(16).hex()
		with path.open("rb") as src, os.fdopen(os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as dst:
			shutil.copyfileobj(src, dst)
			dst.flush()
			os.fsync(dst.fileno())
		with copy.open("rb") as f:
			digest = hashlib.file_digest(f, "sha256").hexdigest()
		report["snapshot"].append(dict(path=str(path.resolve()), copy=str(copy), before=digest, after=None,
		                               mode=stat.S_IMODE(st.st_mode), mtime_ns=st.st_mtime_ns, atime_ns=st.st_atime_ns))


def stationary(report):
	"""Every unresolved identity or operation is a blocker, including a silent machine."""
	errors = []
	for path in (MARK, STAGE):
		regular(path)
		if suspension.present(path):
			suspension.reason(path)
	if home.install_pending():
		errors.append("half done: look here first: pending install")
	if suspension.present(STATE / "finish.mark"):
		errors.append("half done: look here first: " + str(STATE / "finish.mark"))
	from smk.search import log_config
	# Inspect both default locations without creating the database folder.
	cfg = home.CONFIG.get("log_search")
	override = log_config._absolute(str(ROOT), cfg.get("db") if isinstance(cfg, dict) else None)
	dbs = [override] if override else [BASE / "db" / "logs.sqlite", STATE / "rag" / "logs.sqlite"]
	if any(PC.state_files().lock_info(str(db) + ".step.lock") is not None for db in dbs):
		errors.append("log index step still active")
	if Path(master_lock.INBOX + ".pending").exists():
		errors.append("pending inbox archive")
	# A hook may finish writing after shutdown. The server consumes its request on resume.
	if server_guard.alive(home.KIT_STATE):
		errors.append("server guard still active")
	from smk.agents import demos
	demo = control.row(demos.AFTER_WATCH_PID)
	if jobs.state(demo.get("pid"), demo.get("lstart")) != "dead" or PC.state_files().lock_info(demos.AFTER_WATCH_LOCK) is not None:
		errors.append("after-demo watcher still active")
	from smk.session import script_runs
	for run, rec in script_runs._load().items():
		if rec["status"] in script_runs.ACTIVE or any(script_runs._alive(rec.get(k)) for k in ("runner", "child")):
			errors.append("unconfirmed question script " + run)
	for e in inventory():
		if e.get("archived"):
			continue
		if e.get("kind") != "agent" and "(plugin " in str(e.get("what", "")) and jobs.state(e["pid"], e.get("lstart")) != "dead":
			errors.append("plugin helper pid %s unconfirmed, stop at its source" % e["pid"])
		if e.get("kind") == "agent" and not e.get("done") and e.get("agent_id") and not e.get("agent_run"):
			errors.append("unverified provider agent " + str(e.get("agent")))
		for role in ("worker", "launcher"):
			if jobs.state(e.get(role + "_pid"), e.get(role + "_lstart")) != "dead":
				errors.append("%s %s pid %s" % (e.get("agent"), role, e.get(role + "_pid")))
	for name in ("queue", "listener", "task-loop", "keep-awake", "standalone-awake"):
		state, rec = control.inspect(name, None)
		if state in ("alive", "unknown"):
			errors.append("%s pid %s %s" % (name, rec.get("pid"), state))
	for name, rec in control.records().items():
		if name not in ("_tick", "dashboard", "index-watch", "queue") and jobs.state(rec.get("pid"), rec.get("lstart")) != "dead":
			errors.append("%s pid %s still live or unverified" % (name, rec.get("pid")))
	from smk.pluginhost import loader
	for plugin in loader.load_plugins():
		if plugin["state"] == "failed":
			errors.append("plugin inventory incomplete for " + plugin["name"])
	for name, svc in control.all_services().items():
		if svc and name not in control.services.KIT_NAMES and svc.check()["state"] not in ("dead", "stopped", "foreign"):
			errors.append("plugin service %s still live or unverified" % name)
	for _, path in ownership.records(*ownership.folders(home.KIT_DIR)):
		rec = ownership.read(path)
		if jobs.state(rec.get("pid"), rec.get("lstart")) != "dead":
			errors.append("dashboard " + path)
	for p in (server_client.record_path(home.STATE), control.source("index-watch")):
		rec = control.row(p)
		if jobs.state(rec.get("pid"), rec.get("lstart")) != "dead":
			errors.append("unresolved " + str(p))
	for j in queue_rows():
		if j["state"] not in store.FINAL and not store.origin(j):
			errors.append("unknown origin for queue job %s" % j["id"])
		elif jobs.ours(j):
			if store.needs_exit(j):
				errors.append("queue job %s on %s has no confirmed exit" % (j["id"], j.get("machine")))
			for work in j.get("end_works") or ():
				errors.append("queue job %s on %s has unconfirmed work %s" % (j["id"], work[0], work[1]))
	if report:
		errors.extend(i["detail"] or i["name"] for i in report["items"] if i["state"] in ("pending", "half-done", "unknown"))
	return errors


def check_ledger():
	"""Read every sealed byte. Do not invoke database rebuild or projection refresh."""
	path = Path(ledger().ledger_path())
	from smk.ledger import database, project_history, revisions
	if not path.is_file():
		raise ValueError("missing ledger " + str(path))
	raw = path.read_bytes()
	if raw and not raw.endswith(b"\n"):
		raise ValueError("cut ledger tail")
	with contextlib.ExitStack() as stack:
		# No migration of old database locations in an offline inspection.
		old = revisions.database_for
		stack.callback(setattr, revisions, "database_for", old)
		revisions.database_for = None
		events = database._file_events(str(path))[0]
		revisions.replay(line for _, line in events)
		if home.TOOLING.get("project_history"):
			lines, good = project_history.check(guarded=True)
			if not good:
				raise ValueError("project copies differ. Run ledger-copies to catch up proven gaps. " + " ".join(lines))


def check_files(red, yellow):
	"""Require the installed baseline, selected hooks and readable databases."""
	record = kit_files.load(home.KIT_DIR)
	if not record or not record.get("files"):
		red.append(kit_files.mismatch(home.KIT_DIR) or "missing installation manifest")
	else:
		for name, entry in record["files"].items():
			path = Path(home.KIT_DIR, name)
			if not path.is_file() or path.is_symlink():
				red.append("kit file missing " + name)
			elif kit_files._digest(path.read_bytes(), name) != entry[2]:
				yellow.append("kit file changed " + name)
	hooks = master_hooks.hook_status(ROOT, Path(home.KIT_DIR), STATE)
	red.extend(hooks["warnings"])
	if not hooks["hosts"]:
		red.append("missing project hooks")
	for host in hooks["hosts"]:
		if host["configured"] != "yes":
			red.append("missing hooks for " + host["host"])
	for provider in home.P.providers():
		if not provider.HOOK_TEMPLATE_HOSTS:
			yellow.append(provider.NAME + " has no project hook coverage")
	roots = {ROOT, STATE, QUEUE}
	if home.PROJECTS:
		roots.update(Path(r["folder"]) for r in home.PROJECTS.rows.values() if r.get("folder"))
	for root in roots:
		if root.exists() and shutil.disk_usage(root).free < 10_000_000_000:
			red.append("less than 10 GB free at " + str(root))
	from smk.base.binding import for_master
	from smk.upkeep import maintenance
	maint = for_master(maintenance, flat.submod)
	dbs = set(map(Path, maint.databases()))
	for folder in [STATE / "ledger-store", *(root / ".smk" / "db" for root in roots)]:
		dbs.update(p for p in folder.glob("*") if p.suffix in (".db", ".sqlite", ".sqlite3"))
	for path in sorted(dbs):
		state, error = maint.check_database(str(path), dry=True, limit=60)
		if state != "ok" or path.stat().st_size == 0:
			red.append("database %s %s %s" % (path, state, error))
	percent = PC.memory_percent()
	if percent is not None and percent < 10:
		yellow.append("little free memory")
	for name, look in control.row(QUEUE / "machines.json").get("machines", {}).items():
		if not look.get("ok"):
			yellow.append("machine unreachable at last observation " + name)
	yellow.append("verify backup age and uncommitted changes separately")
	if not Path(home.KIT_STATE, kit_files.ORIGINALS).exists() or time.time() - Path(home.KIT_STATE, kit_files.ORIGINALS).stat().st_mtime > 30 * 86400:
		yellow.append("kit backup missing or older than 30 days")


def check(report):
	"""Errors in a check are themselves red. Keep independent diagnostics available."""
	red, yellow = [], []
	if not suspension.active() or not report or report["phase"] != "stopped":
		red.append("stop not confirmed, run emergency.sh stop")
	for name, fn in (("processes", lambda: red.extend(stationary(report))), ("ledger", check_ledger), ("installation", lambda: check_files(red, yellow))):
		try:
			fn()
		except Exception as ex:
			red.append("%s check failed: %s" % (name, ex))
	for line in yellow:
		print("YELLOW", line)
	for line in red:
		print("RED", line)
	if not red:
		print("GREEN. Run emergency.sh resume to restore services.")
	return not red

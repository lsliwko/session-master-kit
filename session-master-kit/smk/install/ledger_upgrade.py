"""One-time conversion of the project ledger under the install recovery marker."""
from contextlib import closing, contextmanager, ExitStack
import datetime
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat

from smk.base import platform_compat
from smk.base import side_files
from smk.base.errors import KitError
from smk.ledger import places
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

state_files = platform_compat.state_files()

_PROGRESS = frozenset("""
	id task_id ts actor state importance progress_pct progress_is_explicit est_seconds initial_est_seconds
	remaining_seconds accumulated_seconds started_at completed_at eta_epoch snooze_until updated_at
	updated_by note owner_run origin revision
""".split())
_CORRECTION = frozenset("history_id task_id ts project_id fence run_id rule before_state after_state".split())


def _object(pairs):
	"""A second value for a key could silently replace a decision or measurement."""
	result = {}
	for key, value in pairs:
		if key in result:
			raise ValueError(f"duplicate key {key}")
		result[key] = value
	return result


def _rows(path):
	"""Yield validated JSON objects from a JSON Lines file, skipping blank lines."""
	if path.exists():
		with path.open("rb") as stream:
			for number, raw in enumerate(stream, 1):
				if not raw.strip():
					continue
				try:
					row = json.loads(raw, object_pairs_hook=_object)
					if not isinstance(row, dict):
						raise ValueError("expected an object")
				except ValueError as ex:
					raise KitError(f"Cannot convert {path}:{number}: {ex}") from ex
				yield row


def _stamp(value):
	"""Convert numeric timestamps to UTC ISO format and normalize missing values."""
	if isinstance(value, (int, float)):
		return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).isoformat()
	return str(value or "unknown")


def _groups(events):
	"""Recognise a legacy split only by its explicit group, distinct tasks and measured shares."""
	i = 0
	while i < len(events):
		event = events[i]
		size = int(event.get("split") or 1) if event["event"] == "tokens" else 1
		group = events[i:i+size]
		if size > 1:
			fields = ("kind", "event", "split", "run_id", "agent", "total", "total_seconds", "session", "correction")
			same = all(all(row.get(k) == event.get(k) for k in fields) for row in group)
			if not same or len({row["id"] for row in group}) != size:
				# Archiving could separate old shares across files. Never guess a missing invocation.
				group = [event]
			else:
				for metric, total in (("tokens", "total"), ("seconds", "total_seconds")):
					if total in event and sum(row[metric] for row in group) != event[total]:
						raise KitError(f"Conflicting split {metric} at task {event['id']}")
		elif size != 1:
			raise KitError(f"Invalid split at task {event['id']}")
		yield group
		i += len(group)


def _review_adjustments(db):
	"""Recover work time for databases that still counted time spent in review."""
	review, previous, estimates = {}, {}, {}
	for row in db.execute("SELECT * FROM task_progress_history ORDER BY task_id, ts, id"):
		data = dict(row)
		tid, ts, state = data["task_id"], data["ts"], data["state"]
		est, remaining = data.get("est_seconds"), data.get("remaining_seconds")
		if state == "idle" and data.get("note") in ("Reopened", "Resumed"):
			review.pop(tid, None)
			estimates.pop(tid, None)
		elif tid in previous and previous[tid][1] == "review":
			review[tid] = review.get(tid, 0) + max(0, ts - previous[tid][0])
			# Whole-minute remaining work could include review seconds in the first estimate.
			if (previous[tid][2] is None and est and remaining and est % 60 and remaining % 60 == 0
			        and est - remaining >= round(review[tid])):
				estimates[tid] = (est, est - round(review[tid]))
		previous[tid] = (ts, state, est)
	return review, estimates


class Conversion:
	"""Stage complete values, never notify plugins or execute commands during import."""

	def __init__(self, stream):
		"""Initialize an empty revision state and its output stream."""
		from smk.ledger import revisions
		self.state = revisions.State()
		self.stream = stream

	def emit(self, row):
		"""Apply a revision to the conversion state and write its encoded record."""
		from smk.ledger import revisions
		self.state.apply(row)
		self.stream.write(revisions.encode(row))

	def put(self, op, ts, put, by="upgrade", project="home"):
		"""Create and emit a revision with normalized metadata."""
		from smk.ledger import revisions
		self.emit(dict(v=2, n=self.state.n + 1, by=by or "upgrade", project=project, ts=_stamp(ts), op=op, put=put))

	def events(self, events):
		"""Convert grouped legacy events into revisions, rejecting duplicate IDs and invalid receipts."""
		from smk.ledger import records
		answers, created = {}, set()
		for group in _groups(events):
			e = group[0]
			kind, op, number = e["kind"], e["event"], e["id"]
			if op == "watermark":
				self.put(op, e["ts"], {"next/" + kind.upper(): int(e.get("max_id") or number) + 1},
				         e["session"], e["project_id"])
				continue
			if kind in ("t", "q") and op in ("add", "ask"):
				key = (kind, int(number))
				if key in created:
					raise KitError(f"Duplicate {kind.upper()}{number} in ledger or archive")
				created.add(key)
			if kind == "q":
				ref = e.get("answer_id")
				if op == "answer" and ref and not e.get("imported"):
					if ref in answers:
						raise KitError(f"Duplicate answer ID for Q{number}")
					answers[ref] = number
				if op == "handled" and (not ref or answers.get(ref) != number):
					raise KitError(f"Unmatched handling receipt for Q{number}")
			self.emit(records.command(self.state, [dict(row) for row in group], staged=True, legacy=True))

	def settings(self, state):
		"""Migrate task priorities and model preferences into ledger revisions."""
		for file in ("task-priorities.json", "task-overrides.json"):
			path = state / file
			if not path.is_file():
				continue
			settings = json.loads(path.read_bytes(), object_pairs_hook=_object)
			for number, value in sorted(settings.items()):
				key = "T%d" % int(number)
				task = self.state.values.get(key)
				if not task:
					raise KitError(f"Unknown {key} in {file}")
				if file == "task-priorities.json":
					fields, ts = {"importance": value}, None
				else:
					fields = dict(pref_provider=value.get("provider", ""), pref_model=value.get("model", ""))
					ts = value.get("updated_at")
				self.put("preferences", ts, {key: dict(task, **fields)}, project=task.get("project_id", "home"))

	def progress(self, db):
		"""Read the current tables and committed WAL pages in the same reserved transaction."""
		db.row_factory = sqlite3.Row
		tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
		corrections, started = {}, set()
		old_clock = db.execute("PRAGMA user_version").fetchone()[0] < 1
		review, estimates = _review_adjustments(db) if old_clock and "task_progress_history" in tables else ({}, {})
		if "task_progress_corrections" in tables:
			corrections = {r["history_id"]: {k: r[k] for k in r.keys() if k in _CORRECTION}
			               for r in db.execute("SELECT * FROM task_progress_corrections")}
		for table, order in (("task_progress_history", "id"), ("task_progress", "task_id")):
			if table not in tables:
				continue
			for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
				fields = {k: row[k] for k in row.keys() if k in _PROGRESS}
				fields.setdefault("progress_is_explicit", int((fields.get("progress_pct") or 0) > 0))
				key = "T%d" % fields.pop("task_id")
				task = self.state.values.get(key)
				if not task:
					raise KitError(f"Unknown {key} in {table}")
				project = task.get("project_id", "home")
				if fields["state"] != "idle" or (fields.get("progress_pct") or 0) > 0:
					started.add(key)
				if table == "task_progress_history":
					ts, by = fields.pop("ts"), fields.pop("actor")
					revision = fields.pop("id")
					put = {key + "/progress": dict(fields, revision=revision, updated_at=ts, updated_by=by)}
					if revision in corrections:
						correction = corrections.pop(revision)
						if "T%d" % correction["task_id"] != key:
							raise KitError(f"Conflicting progress correction {revision}")
						put[f"{key}/correction/{revision}"] = correction
					self.put("progress", ts, put, by, project)
				else:
					tid = row["task_id"]
					if old_clock and fields["state"] == "review":
						fields.update(started_at=None, eta_epoch=None)
					if tid in review and fields.get("accumulated_seconds") is not None:
						fields["accumulated_seconds"] = max(0, fields["accumulated_seconds"] - review[tid])
					if tid in estimates:
						old, fixed = estimates[tid]
						if fields.get("est_seconds") == fields.get("initial_est_seconds", old) == old:
							fields["est_seconds"] = fields["initial_est_seconds"] = fixed
					# A saved progress row takes precedence over a fallback priority.
					importance = fields.pop("importance", None)
					put = {key + "/progress": dict(fields, ever_started=key in started)}
					if importance:
						put[key] = dict(task, importance=importance)
					self.put("progress-state", fields["updated_at"], put, fields["updated_by"], project)
		if corrections:
			raise KitError("Unmatched progress correction")

	def runs(self, path):
		"""Merge only by run ID. Legacy verdicts explicitly applied to the preceding job."""
		last = {}
		for i, row in enumerate(_rows(path), 1):
			project, agent = row.get("project_id", "home"), row["agent"]
			name = project, agent
			verdict = row.get("event") == "verdict"
			key = "R:" + row["run_id"] if row.get("run_id") else (
				last.get(name) if verdict else f"R:unlinked-{i}")
			before = self.state.values.get(key, {})
			if verdict and not before:
				raise KitError(f"Unmatched verdict at {path}:{i}")
			last[name] = key
			data = row["feedback"] if verdict else row
			run = dict(before)
			# Legacy task charges appended " handoff <agent ID or timestamp>" to the run's name.
			if not verdict and "time" not in run and row.get("run_id") and agent:
				name_prefix = agent + " handoff "
				if run.get("agent", "").startswith(name_prefix) and run["agent"][len(name_prefix):].strip():
					run["agent"] = agent
			# Authorised durable fields only. Local execution evidence stays in the private store.
			for field in ("agent", "project_id", "run_id", "tasks", "provider", "model", "model_id",
			              "kind", "effort", "result", "rework", "note", "time"):
				if field in data:
					if field in ("agent", "project_id", "tasks") and run.get(field) and run[field] != data[field]:
						raise KitError(f"Conflicting {field} for {key}")
					run["agent_kind" if field == "kind" else field] = data[field]
			run.setdefault("project_id", project)
			run.setdefault("agent", agent)
			put = {key: run}
			usage_key = key + "/usage"
			usage = dict(self.state.values.get(usage_key, {"charged": False}))
			for metric in ("tokens", "seconds"):
				if data.get(metric) is not None:
					if usage.get(metric) is not None and usage[metric] != data[metric]:
						raise KitError(f"Conflicting {metric} for {key}")
					if usage.get("charged", True) and usage.get(metric) is None:
						usage["unallocated"] = [*usage.get("unallocated", ()), metric]
					usage[metric] = data[metric]
					put[usage_key] = usage
			self.put("verdict" if verdict else "run", row["time"], put, agent, project)

	def assessments(self, path):
		"""Import model quality assessments as task-scoped revisions."""
		for i, row in enumerate(_rows(path), 1):
			key = "T" + str(row["task_id"]).lstrip("Tt")
			task = self.state.values.get(key, {})
			self.put("assessment", row["ts"], {f"{key}/assessment/{i}": row}, project=task.get("project_id", "home"))


def _facts(events):
	"""Independent conservation checks against the source, including unknown measurements."""
	items, next_ids, charges = set(), {"T": 1, "Q": 1, "M": 1}, {}
	answers, receipts, closed = {}, {}, []
	for event in events:
		kind, op = event["kind"], event["event"]
		prefix = {"t": "T", "q": "Q", "agent_message": "M"}.get(kind)
		if not prefix:
			continue
		number = int(event["id"])
		next_ids[prefix] = max(next_ids[prefix], int(event.get("max_id") or number) + 1)
		if op in ("add", "ask", "send"):
			items.add(f"{prefix}{number}")
		if kind == "q" and op == "answer":
			answers.setdefault(number, []).append(tuple(event.get(k) for k in
				("answer_id", "text", "decision", "closure", "pictures")))
		if kind == "q" and op == "handled":
			receipts[event["answer_id"]] = (number, event.get("by"))
		if kind == "t" and op == "done":
			closed.append((number, event.get("text"), event.get("outcome")))
		if kind == "t" and op == "tokens":
			for metric in ("tokens", "seconds"):
				if event.get(metric) is not None:
					key = (number, metric)
					charges[key] = charges.get(key, 0) + event[metric]
	return items, next_ids, charges, answers, receipts, sorted(closed, key=lambda r: r[0])


def _check_schema(db):
	"""Only discard known tables whose rows the converter can represent without loss."""
	tables = {
		"task_progress": ("task_id", {"task_id", "state", "updated_at", "updated_by"}, _PROGRESS - {"id", "ts", "actor"}),
		"task_progress_history": ("id", {"id", "task_id", "state", "ts", "actor"},
		                          _PROGRESS - {"revision", "updated_at", "updated_by"}),
		"task_progress_corrections": ("history_id", {"history_id", "task_id", "rule"}, _CORRECTION),
	}
	if (db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1)
	        or db.execute("PRAGMA application_id").fetchone()[0] != 0
	        or db.execute("PRAGMA quick_check").fetchall() != [("ok",)]):
		raise KitError("unsupported or damaged progress database")
	found = set()
	for kind, name in db.execute("SELECT type, name FROM sqlite_master WHERE type != 'index'"):
		if kind == "table" and name == "sqlite_sequence":
			continue
		if kind != "table" or name not in tables:
			raise KitError(f"unexpected {kind} {name}")
		found.add(name)
		key, required, allowed = tables[name]
		columns = {r[1]: r[6] for r in db.execute(f"PRAGMA table_xinfo({name})")}
		if not required <= columns.keys() <= allowed or any(columns.values()):
			raise KitError(f"unsupported columns in {name}")
		# Duplicate corrections would collapse into one entry in Conversion.progress.
		invalid = " OR ".join(f"{field} IS NULL" for field in required)
		if db.execute(f"SELECT 1 FROM {name} WHERE {invalid} OR typeof({key}) != 'integer' OR {key} < 1 "
		              "OR typeof(task_id) != 'integer' OR task_id < 1 LIMIT 1").fetchone():
			raise KitError(f"incomplete progress row or invalid ID in {name}")
		if db.execute(f"SELECT 1 FROM {name} GROUP BY {key} HAVING count(*) > 1 LIMIT 1").fetchone():
			raise KitError(f"duplicate IDs in {name}")
	if not {"task_progress", "task_progress_history"} <= found:
		raise KitError("missing progress tables")
	current = {r[0] for r in db.execute("SELECT task_id FROM task_progress")}
	if not current or current != {r[0] for r in db.execute("SELECT DISTINCT task_id FROM task_progress_history")}:
		raise KitError("incomplete progress history or current state")


def _disk_revisions(path):
	"""Read every sealed record, even when a snapshot would skip its segment."""
	from smk.ledger import revisions
	parts, data = revisions._parts(path)
	if not data and path.stat().st_size:
		raise KitError("overlapping active ledger and sealed history")
	# glob can silently omit inaccessible directories.
	folder = Path(str(path) + ".history")
	try:
		files = sorted(p for p in folder.iterdir() if p.suffix == ".jsonl")
	except FileNotFoundError:
		files = []
	if files != parts or folder.is_symlink() or path.is_symlink():
		raise KitError("ambiguous ledger history")
	for part in [*parts, None]:
		if part and part.is_symlink():
			raise KitError(f"linked ledger segment {part}")
		last = None
		for line in (revisions._verified(part) if part else data).splitlines():
			row = json.loads(line, object_pairs_hook=_object)
			last = row["n"]
			yield row
		if part and last != int(part.name.split("-")[1]):
			raise KitError(f"incomplete ledger segment {part}")


class _ProgressCheck(Conversion):
	"""Repeat the original conversion at its exact position in the installed ledger."""

	def emit(self, row):
		"""Compare complete revisions, including metadata, priority changes and corrections."""
		actual = next(self.stream, None)
		if json.dumps(actual, sort_keys=True, allow_nan=False) != json.dumps(row, sort_keys=True, allow_nan=False):
			raise KitError(f"progress differs at ledger revision {row['n']}")
		if row["op"] == "progress":
			self.imported.update((k, v["revision"]) for k, v in row["put"].items() if k.endswith("/progress"))
		self.state.apply(actual)

	def verify(self, db, path):
		"""Allow subsequent work while requiring the entire original import to be present."""
		from smk.ledger import revisions
		for row in self.stream:
			if any(k.endswith("/progress") or "/correction/" in k for k in row["put"]):
				self.stream = chain((row,), self.stream)
				break
			self.state.apply(row)
		self.imported = set()
		self.progress(db)
		for row in self.stream:
			if row["op"] == "progress-state":
				raise KitError("unexpected additional progress import")
			for key, value in row["put"].items():
				if "/correction/" in key and key in self.state.values:
					raise KitError(f"conflicting correction {key}")
				if row["op"] == "progress" and key.endswith("/progress") and (key, value.get("revision")) in self.imported:
					raise KitError(f"duplicate imported revision for {key}")
			self.state.apply(row)
		if vars(self.state) != vars(revisions.load(path)):
			raise KitError("ledger snapshot disagrees with progress history")


class Upgrade:
	"""Keep original output files until the installer clears its recovery marker."""

	def __init__(self, target, dest, config, state):
		"""Resolve ledger, view, plugin and recovery paths from the installation configuration."""
		self.root, self.state = Path(target), Path(state)
		self.config = config
		self.dest = Path(dest)
		self.recovery = Path(_KL.kit_state(dest)) / "ledger-upgrade"
		tooling = config.get("tooling", {})
		self.questions = self.root / Path(tooling.get("questions_file", "docs/open-questions.md")).expanduser()
		self.tasks = self.root / Path(tooling.get("tasks_file", "docs/open-tasks.md")).expanduser()
		self.path = Path(places.configured_ledger(self.root, tooling, self.questions))
		self.hashes = Path(side_files.path(self.path, ".views.json"))
		quality = config.get("model_quality")
		location = quality.get("file") if isinstance(quality, dict) else None
		self.quality = self.root / (location or "docs/model-quality.jsonl")
		self.outputs = (self.path, self.questions, self.tasks, self.hashes)
		self.plugin = Path(dest) / "plugins" / "task_progress.py"
		self.plugin_update = None
		self.db = None
		self.db_path = self.state / "plugins" / "task_progress" / "task_progress.db"
		self.original_db = None

	def _progress_plugins(self):
		"""Resolve configured progress plugin paths in loader order."""
		config = self.config.get("plugins") or {}
		if "task_progress" in (config.get("disabled") or ()) or (
		        isinstance(config.get("enabled"), list) and "task_progress" not in config["enabled"]):
			return None
		dirs = config.get("dirs") or [str(self.plugin.parent)]
		candidates = [self.root / Path(d).expanduser() / self.plugin.name for d in dirs]
		candidates += [self.root / Path(p).expanduser() for p in config.get("files") or () if Path(p).name == self.plugin.name]
		return candidates

	def _progress_update(self):
		"""Refresh the enabled progress writer at the standard project-local path, including local edits."""
		candidates = self._progress_plugins() or ()
		path = next((p for p in candidates if p.is_file()), None)
		if not path:
			return None
		data = path.read_bytes()
		if path != self.plugin or path.resolve() != self.root.resolve() / path.relative_to(self.root):
			if b"task_progress.db" in data:
				raise KitError(f"Local progress writer still uses SQLite. Resolve the conflict before upgrading: {path}")
			return None
		source = Path(__file__).resolve().parents[3] / "examples" / "plugins" / self.plugin.name
		replacement = source.read_bytes() if source.is_file() else None
		if not replacement or b"def ledger_changes(" not in replacement:
			raise KitError(f"The new task progress plugin is missing from {source}. Install from the complete kit.")
		return (data, replacement) if data != replacement else None

	def archives(self):
		"""List legacy ledger archives in filename order."""
		return sorted((self.path.parent / "archive").glob("ledger-*.jsonl"))

	def needed(self):
		"""Determine whether the progress plugin or legacy ledger data needs upgrading."""
		self.plugin_update = self._progress_update()
		return self.plugin_update is not None or self._data_needed()

	def _data_needed(self):
		"""Detect legacy ledger data and supporting records that require migration."""
		if any(Path(str(self.path) + ".history").glob("*.jsonl")):
			return False
		first = next(_rows(self.path), None)
		if first is not None:
			if "v" in first:
				from smk.base import versions
				versions.check_version(first, "v", (2, 3))
				return False
			return True
		sources = [self.quality, self.state / "token-ledger.jsonl"]
		if not self.path.exists():
			sources += [self.questions, self.tasks]
		if not self.archives() and not any(path.exists() for path in sources):
			return False
		if self.config.get("tooling", {}).get("project_history"):
			from smk.providers import files
			with self._scope(P=files):	# no ledger is loaded here, and the lists of added projects are read
				problem = places.lost_ledger()
			if problem:
				raise KitError(problem)
		return True

	@contextmanager
	def _scope(self, **more):
		"""The settings of the target for the ledger modules, without the variables of the calling session, which name files of its own project."""
		from smk.ledger import host
		from smk.project import Project
		project = Project(str(self.root), str(self.recovery.parents[1]), self.config, str(self.state))
		try:
			registry = project.registry
		except ValueError as ex:
			raise KitError(str(ex)) from ex
		names = ("MASTER_LEDGER_FILE", *places.LIST_VARIABLES.values())
		saved = {name: os.environ.pop(name) for name in names if name in os.environ}
		try:
			with host.read_scope(CONFIG=self.config, PROJECTS=registry, PROJECT_RECORD=project, REPO=str(self.root),
			                     TOOLING=self.config.get("tooling", {}), PROJECT=str(self.root), STATE=str(self.state), **more):
				yield
		finally:
			os.environ.update(saved)

	def lock(self, stack):
		"""Respect the registry, ledger, preference, assessment and progress writers' locks."""
		stack.enter_context(state_files.locked(str(self.state / "master.json"), suffix=".flock"))
		stack.enter_context(side_files.lock(self.path, suffix=".flock", old=(".views.json",)))
		for name in ("task-priorities.json", "task-overrides.json"):
			stack.enter_context(state_files.locked(str(self.state / name)))
		stack.enter_context(side_files.lock(self.quality, suffix=".flock"))
		db = self.db_path
		if db.is_file():
			try:
				self.original_db = self._db_identity(allow_wal=True)
			except (OSError, KitError, RuntimeError):
				self.original_db = None  # Migration can read sources that must never be removed.
			self.db = stack.enter_context(closing(sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True)))
			self.db.execute("BEGIN IMMEDIATE")

	def _check_owner(self):
		"""A database used by a local plugin or another project is not ours to remove."""
		from smk.project import folders
		try:
			owner = json.loads((self.state / folders.OWNER_FILE).read_bytes(), object_pairs_hook=_object)["path"]
		except FileNotFoundError:
			owner = self.root
		if not owner or not folders._same_project(owner, self.root):
			raise KitError("different state owner")
		candidates = self._progress_plugins()
		if candidates is None:
			raise KitError("disabled progress plugin")
		for path in set(candidates) | {self.plugin}:
			try:
				info = path.lstat()
			except FileNotFoundError:
				continue
			source = Path(__file__).resolve().parents[3] / "examples" / "plugins" / self.plugin.name
			if path != self.plugin or not stat.S_ISREG(info.st_mode) or path.parent.is_symlink():
				raise KitError(f"custom progress plugin {path}")
			data = path.read_bytes()
			if b"task_progress.db" in data or b"def ledger_changes(" not in data or data != source.read_bytes():
				raise KitError(f"custom progress plugin {path}")

	def _db_identity(self, *, allow_wal=False):
		"""Check the exact file again after SQLite releases it, before removing it."""
		path = self.db_path
		info = path.lstat()
		if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or self.state.is_symlink()
		        or path.resolve(strict=True) != self.state.resolve(strict=True) / path.relative_to(self.state)):
			raise KitError("linked or nonstandard database path")
		sidecars = {}
		for suffix in ("-wal", "-shm", "-journal"):
			try:
				entry = Path(str(path) + suffix).lstat()
			except FileNotFoundError:
				continue
			if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
				raise ValueError(f"linked or nonstandard SQLite {suffix} file")
			sidecars[suffix] = entry.st_size
		if sidecars and (not allow_wal or sidecars.keys() != {"-wal", "-shm"}
		                 or sidecars["-shm"] < 32768 or 0 < sidecars["-wal"] < 32):
			raise KitError("unexpected SQLite sidecars")
		return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns), bool(sidecars)

	def cleanup_progress(self):
		"""Best-effort cleanup only after a successful install, including a v2 reinstall."""
		path = self.db_path
		try:
			try:
				original = self._db_identity(allow_wal=True) if self.db is None else self.original_db
			except FileNotFoundError:
				return
			with ExitStack() as stack:
				if self.db is None:
					stack.enter_context(state_files.locked(str(self.state / "master.json"), wait=0, suffix=".flock"))
					stack.enter_context(side_files.lock(self.path, 0, ".flock", (".views.json",)))
				else:
					# The migration still holds both file locks. Recheck with exclusive SQLite access.
					self.db.close()
				self._check_owner()
				if original is None:
					raise KitError("unsafe database before migration")
				before, wal = original
				uri = path.absolute().as_uri() + "?mode=rw"
				if wal and self.db is None:
					# Use normal locking first so SQLite can checkpoint and release both sidecars
					# on last close, just as the migration connection does on an upgrade.
					if original != self._db_identity(allow_wal=True):
						raise KitError("database changed before WAL recovery")
					with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
						db.execute("BEGIN IMMEDIATE")
						if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
							raise KitError("unexpected WAL files on a non-WAL database")
				# Remaining sidecars can indicate another open connection. A checkpoint
				# can change file contents, but must never replace the database itself.
				current, _ = self._db_identity()
				if before[:2] != current[:2] or (not wal and before != current):
					raise KitError("database changed or was unsafe to remove before migration")
				with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
					db.execute("PRAGMA locking_mode=EXCLUSIVE")
					db.execute("BEGIN EXCLUSIVE")
					_check_schema(db)
					_ProgressCheck(_disk_revisions(self.path)).verify(db, self.path)
				if self._db_identity()[0] != current:
					raise KitError("database changed during verification")
				path.unlink()
		except Exception as ex:
			print(f"Kept progress database {path}: {ex}")
		else:
			print(f"Removed verified legacy progress database {path}")

	def _changed(self, path, originals, written):
		"""True when PATH was written after the upgrade: it holds neither its content of before nor what the upgrade wrote."""
		if not path.exists():
			return False
		found = hashlib.sha256(path.read_bytes()).hexdigest()
		return found not in (originals.get(str(path)), written.get(str(path)))

	def restore(self):
		"""Restore original output files from checksum-verified recovery copies. When the ledger was written after an interrupted upgrade,
		every file stays as it is and the recovery copies are kept aside; other changed files are kept as backups."""
		manifest = self.recovery / "ready"
		if manifest.exists():
			originals = json.loads(manifest.read_bytes())
			written = originals.pop("written", None)	# not from an installer before 15.1.0
			if written is not None and self._changed(self.path, originals, written):
				aside = f"{self.recovery}.kept-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}"
				self.recovery.rename(aside)
				print(f"{self.path} was written after an interrupted upgrade and stays as it is. The files saved before that upgrade are kept in {aside}")
				return
			paths = self.outputs + ((self.plugin,) if str(self.plugin) in originals else ())
			former = str(self.path) + ".views.json"	# the hashes of an installer before 15.1.0
			lists = [Path(p) for p in originals if Path(p) not in paths and p != former]	# of the other projects
			for i, path in enumerate([*paths, *lists]):
				name = str(path)
				if path == self.hashes and name not in originals:
					name = former
				if name not in originals:
					raise KitError(f"Ledger recovery path changed: {path}")
				checksum = originals[name]
				if written is not None and path != self.hashes and self._changed(path, originals, written):
					print(f"{path} was changed after an interrupted upgrade: kept as {side_files.keep(str(path), 'old')}")
				data = (self.recovery / str(i)).read_bytes() if checksum else None
				if data is not None and hashlib.sha256(data).hexdigest() != checksum:
					raise KitError(f"Damaged ledger recovery copy for {path}")
				try:
					if data is None:
						path.unlink(missing_ok=True)
					elif path not in lists or not path.exists() and path.parent.is_dir() or path.read_bytes() != data:	# no parent: a project that is away
						state_files.write_file(str(path), data)
				except OSError as ex:
					if path not in lists:
						raise
					print(f"WARNING: {path} was not restored ({ex}); the next write of the list renews it", flush=True)
			manifest.unlink()
		self.discard()

	def discard(self):
		"""Remove the upgrade recovery directory."""
		shutil.rmtree(self.recovery, ignore_errors=True)

	def _save(self, changes, lists=()):
		"""Back up output files and the LISTS of the other projects and record their checksums in the recovery manifest, with those of the
		CHANGES {path: data} to be written."""
		if self.plugin_update:
			changes = {**changes, self.plugin: self.plugin_update[1]}
		originals = {}
		paths = self.outputs + ((self.plugin,) if self.plugin_update else ())
		for i, path in enumerate([*paths, *lists]):
			if path.exists():
				data = path.read_bytes()
				state_files.write_file(str(self.recovery / str(i)), data)
				originals[str(path)] = hashlib.sha256(data).hexdigest()
			else:
				originals[str(path)] = None
		originals["written"] = {str(path): hashlib.sha256(data).hexdigest() for path, data in changes.items()}
		state_files.write_file(str(self.recovery / "ready"), json.dumps(originals))

	def _source(self):
		"""Read legacy events and archive markers, falling back to Markdown when necessary."""
		from smk.ledger import imports
		events, archived = [], {}
		for path in [*self.archives(), self.path]:
			for e in _rows(path):
				if not {"kind", "event", "id"} <= e.keys() or "put" in e:
					raise KitError(f"Unrecognised ledger entry in {path}")
				if path != self.path and e["kind"] in ("q", "t") and e["event"] != "watermark":
					ref = "archive/" + e["kind"].upper() + str(e["id"])
					archived[ref] = dict(ts=_stamp(e.get("ts")), project_id=e.get("project_id", "home"))
				events.append(e)
		if not events and not self.path.exists():
			events = imports.markdown_events(self.questions, self.tasks)
		for e in events:
			e.setdefault("project_id", "home")
			e.setdefault("session", "unknown")
			e.setdefault("ts", _stamp(e.get("date") or e.get("added") or e.get("asked")))
		return events, archived

	def _build(self, events, archived):
		"""Stage converted revisions, verify replay and migrated facts, and return ledger data and active facts."""
		from smk.ledger import records, revisions
		self.recovery.mkdir(parents=True, exist_ok=True)
		path = self.recovery / "staged"
		with path.open("wb") as stream:
			convert = Conversion(stream)
			convert.events(events)
			if archived:
				convert.put("archive", None, archived)
			convert.settings(self.state)
			if self.db is not None:
				convert.progress(self.db)
			convert.runs(self.state / "token-ledger.jsonl")
			convert.assessments(self.quality)
		staged = revisions.load(path)
		if vars(staged) != vars(convert.state):
			raise KitError("Staged ledger does not replay to the converted state")
		facts = records.facts(staged)
		expected, found = _facts(events), _facts(facts)
		for label, before, after in zip(("items", "next IDs", "usage", "answers", "receipts", "completions"), expected, found):
			if before != after:
				raise KitError(f"Ledger conversion changed {label}")
		if staged.next_ids != expected[1]:
			raise KitError("Ledger conversion changed issued IDs")
		return path.read_bytes(), records.active(staged)

	def _views(self, events, facts):
		"""Render task and question views with hashes after verifying task dependencies. When every project has its own lists, the views
		hold the home's entries, and the last result has the arguments of views._write_added for the others."""
		from smk.ledger import replay, views
		hashes, changes, kinds, added = {}, {}, {}, []
		for kind, path, header, tail in (("q", self.questions, views.Q_HEAD, "Answered"),
		                                 ("t", self.tasks, views.T_HEAD, "Done")):
			author = {} if kind == "q" else None
			waits = {}
			opn, closed = replay.ledger_replay(kind, facts, author=author, waits=waits)
			if kind == "t":
				before = {}
				replay.ledger_replay(kind, events, waits=before)
				if {k: v[0] for k, v in before.items()} != {k: v[0] for k, v in waits.items()}:
					raise KitError("Ledger conversion changed task dependencies")
			record = views._own_lists(kind)
			if record:
				keys = list(record.registry.rows) if record.registry else ["home"]
				parts = views._split(kind, opn, closed, author, facts, keys)
				opn, closed, author = parts["home"]
				path = Path(places._moved_list(kind) or path)
				added += [(record, key, kind, parts[key]) for key in keys[1:]]
			text = views._view_head(str(path), header) + "\n## Open\n\n" + "\n".join(opn)
			text += f"\n## {tail}\n\n" + "\n".join(closed)
			if author:
				text += "\n## From author\n\n" + "\n".join(author.values())
			changes[path] = text.encode("utf-8")
			hashes[str(path)] = hashlib.sha256(changes[path]).hexdigest()
			kinds[path] = kind
		return changes, hashes, kinds, added

	def apply(self):
		"""Switch the progress plugin and ledger within the installer's recovery window."""
		if self.plugin_update and self._progress_update() != self.plugin_update:
			raise KitError(f"Progress plugin changed during install: {self.plugin}")
		if self._data_needed():
			self._convert()
		if self.plugin_update:
			if not (self.recovery / "ready").exists():
				self._save({})
			print(f"WARNING: Replacing {self.plugin} will overwrite local edits. No backup will remain after success.", flush=True)
			state_files.write_file(str(self.plugin), self.plugin_update[1])
			print(f"WARNING: Replaced {self.plugin}. Check whether you need to reapply customizations.")

	def _convert(self):
		"""Convert legacy data and replace ledger outputs within the recovery window."""
		from smk.ledger import views
		from smk.project import folders
		procs = state_files.read_json(str(self.state / "procs.json"), [], list)
		for proc in procs:
			if isinstance(proc, dict) and isinstance(proc.get("status"), str) and proc["status"]:
				proc["status"] = str(self.root / proc["status"])
		with self._scope(read_procs=lambda: procs):
			events, archived = self._source()
			data, facts = self._build(events, archived)
			# Empty Markdown templates still require a ledger before the first command.
			if not data:
				if not self.path.exists() and (self.questions.exists() or self.tasks.exists()):
					self._save({self.path: b""})
					state_files.write_file(str(self.path), b"")
				return
			changes, new, kinds, added = self._views(events, facts)
			known = next((p for p in (self.hashes, Path(str(self.path) + ".views.json")) if p.is_file()), None)
			hashes = json.loads(known.read_bytes()) if known else {}
			for path, kind in kinds.items():
				if views._moved_home(kind) and views._foreign(kind, str(path), "home", hashes.get(str(path))):
					del changes[path], new[str(path)]
			lists = [path for path in changes if path not in self.outputs]
			for record, key, kind, _ in added:
				try:
					path = Path(folders.list_file(key, kind, record))
					if not views._foreign(kind, str(path), key, hashes.get(str(path))):
						lists.append(path)
				except (OSError, ValueError):
					pass	# _write_added reports it
			self._save({**changes, self.path: data}, lists)
			for path in changes:
				if path.exists():
					old = path.read_bytes()
					known = hashes.get(str(path))
					own = views._own_lists(kinds[path])
					changed = known != hashlib.sha256(old).hexdigest() and (old != changes[path] if own else known)
					if not self.path.exists() or changed:
						if not own:
							side_files.keep(str(path), "hand-edit" if self.path.exists() else "pre-ledger", old)
						elif not Path(views._backup_path(kinds[path], str(path), "home")).exists():
							state_files.write_file(views._backup_path(kinds[path], str(path), "home"), old)
			for args in added:
				views._write_added(*args, hashes)
			imported = [] if self.path.exists() else [os.path.abspath(path) for path in (self.questions, self.tasks) if path.exists()]
			former = {**hashes, **dict.fromkeys(imported)}
			hashes = {path: value for path, value in hashes.items() if Path(path) in lists}
			changes[self.hashes] = (json.dumps({**hashes, **new}, indent=1) + "\n").encode("utf-8")
			for path, value in changes.items():
				state_files.write_file(str(path), value)
			state_files.write_file(str(self.path), data)
			views._name_former(former)
		print(f"Converted {len(events)} ledger events and supporting records in {self.path}")

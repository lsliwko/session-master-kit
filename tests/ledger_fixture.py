"""Synthetic project revisions for command and dashboard fixtures."""
import os
from pathlib import Path
import sys
from unittest.mock import patch

import kit


def modules():
	"""Load the ledger package without booting a session."""
	sys.modules.setdefault("smk_kit_loader", kit.kit_loader(kit.kit_path("kit_loader"))).install()
	from smk.ledger import records, revisions
	return records, revisions


def legacy(state, **fields):
	"""Build the deliberately sparse pre-versioning fixtures."""
	return dict(v=2, n=state.n + 1, **fields)


def legacy_tasks(rows):
	"""Build the pre-versioning task history before omitting selected transitions."""
	state = modules()[1].State()
	for row in rows:
		state.apply(row)
		yield dict(row, v=2, put={k: state.values[k] for k in row["put"] if not k.endswith("/body")})


def append(path, *commands):
	"""Publish each command separately. A list represents one compound command."""
	records, revisions = modules()
	state = revisions.load(path, fresh=True)	# private: the shared restore of load() must not be changed
	for command in commands:
		events = command if isinstance(command, list) else [command]
		seed = dict(project_id="home", ts="2026-01-01T00:00:00Z", session="fixture", added="2026-01-01", source="fixture")
		events = [{**seed, **e} if (e["kind"], e["event"]) == ("t", "add") else e for e in events]
		if state.stored:
			events = [{**{k: seed[k] for k in ("project_id", "session", "ts")}, "date": seed["added"], **e}
			          if (e["kind"], e["event"]) != ("t", "add") else e for e in events]
		row = records.command(state, events, staged=not state.stored)
		revisions.publish(path, row)
		state.apply(row)


def values(path):
	"""Return current keyed records, including run measurements and progress."""
	return modules()[1].load(path).values


def add_runs(path, rows):
	"""Seed completed invocations with measurements independent of any explicit task charges."""
	for i, row in enumerate(rows, modules()[1].load(path).n + 1):
		run = dict(row)
		run.setdefault("project_id", "home")
		run.setdefault("time", "2026-01-01T00:00:00Z")
		run["agent_kind"] = run.pop("kind", "?")
		key = "R:" + (run.get("run_id") or f"unlinked-{i}")
		usage = {k: run.pop(k) for k in ("tokens", "seconds") if k in run}
		put(path, {key: run, key + "/usage": dict(usage, charged=False)}, "finish")


def runs(path):
	"""Return the run records from the supplied ledger."""
	records, revisions = modules()
	return [row for _, row in records.run_rows(revisions.load(path))]


def facts(path):
	"""Read the facts consumed by the command views."""
	records, revisions = modules()
	return records.facts(revisions.load(path))


def legacy_progress(path, values, op):
	"""Recreate a pre-versioning history for a progress row with no revision."""
	_, revisions = modules()
	rows = list(legacy_tasks(revisions.history(path)))
	Path(path).write_bytes(b"".join(revisions.encode(row) for row in rows))
	kit.drop_ledger_database(ledger=path)
	return put(path, values, op)


def put(path, values, op="progress"):
	"""Seed full records for cases that require a specific stored value."""
	_, revisions = modules()
	state = revisions.load(path)
	if state.stored:
		for key, value in values.items():
			if key.endswith("/progress"):
				values[key] = dict(dict(state="idle", updated_by="test", updated_at=0, revision=state.n + 1, progress_is_explicit=False,
				                        accumulated_seconds=0, ever_started=False, note=""), **value)
	build = revisions.entry if state.stored else legacy
	return revisions.publish(path, build(state, by="master", project="home", ts="2026-01-01T00:00:00Z", op=op, put=values))


class Progress:
	"""Use the real progress writer and isolated locks with the plugin under test."""

	def __init__(self, case, root, plugin, tasks=()):
		"""Bind an isolated ledger to the progress plugin and seed the specified tasks."""
		self.path = Path(root) / "ledger.jsonl"
		self.plugin = plugin
		self.records, self.revisions = modules()
		from smk.ledger import host, progress
		self.progress = progress
		env = patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path))
		env.start()
		case.addCleanup(env.stop)
		scope = host.read_scope(LOCK_WAIT=None, session_pid=os.getpid, master_blocks=lambda *a, **kw: None,
		                        current_fence_token=lambda: None, kit_version=lambda: "test")
		scope.__enter__()
		case.addCleanup(scope.__exit__, None, None, None)
		for tid in tasks:
			append(self.path, dict(kind="t", event="add", id=tid, title="task"))

	def seed(self, rows):
		"""Add tasks as needed, then set progress at the requested clock times."""
		for tid, state, now, importance in rows:
			if f"T{tid}" not in self.progress.load().values:
				append(self.path, dict(kind="t", event="add", id=tid, title="task"))
			self.update(tid, state=state, now=now, importance=importance)

	def update(self, tid, **fields):
		"""Save progress field updates for one task and return its result."""
		return self.plugin._save_updates([(tid, fields)])[0]

	def row(self, tid):
		"""Fetch the task's current progress row."""
		return self.progress.row(self.progress.load().values, tid)

	def change(self, tid, event, **fields):
		"""Stage a task event with its plugin changes and publish the resulting revision."""
		state = self.progress.load()
		changes = [dict(dict(kind="t", id=tid, event=event, session="fixture", project_id="home",
		                     date="2026-01-01", ts="2026-01-01T00:00:00Z"), **fields)]
		row = self.records.command(state, changes, staged=True)
		self.plugin.ledger_changes(state, changes, row["put"])
		if state.stored:
			row = self.revisions.entry(state, **{k: v for k, v in row.items() if k not in ("n", "v")})
		self.revisions.publish(self.path, row)

	def corrections(self):
		"""Return task IDs and correction records from ledger history."""
		return [(int(key.split("/")[0][1:]), value) for row in self.revisions.history(self.path)
		        for key, value in row["put"].items() if "/correction/" in key]

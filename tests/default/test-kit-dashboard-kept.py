#!/usr/bin/env python3
"""What the dashboard keeps between two reads stays right: the places of status files, the ledger facts, the ledger file figures
and the task titles, after appends, new and moved files, a rewrite, a cut and a second writer.
Usage: python3 test-kit-dashboard-kept.py KIT_PROJECT_ROOT"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger_fixture import legacy
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import master  # noqa: E402
master._submod("ledger")
from smk.agents import status_files  # noqa: E402
from smk.base import once, reuse  # noqa: E402
from smk.ledger import places, records, revisions, store  # noqa: E402
from smk.session import home  # noqa: E402


class Scratch(unittest.TestCase):
	def setUp(self):
		scratch = tempfile.TemporaryDirectory()
		self.addCleanup(scratch.cleanup)
		self.root = Path(scratch.name).resolve()

	def scope(self, patched):
		patched.start()
		self.addCleanup(patched.stop)


class StatusPlaces(Scratch):
	def setUp(self):
		super().setUp()
		rows = {key: {"folder": str(self.root / key)} for key in ("home", "other")}
		for key in rows:
			(self.root / key / "status").mkdir(parents=True)
		self.owners = {}
		self.scope(patch.object(home, "PROJECTS", type("Projects", (), {"rows": rows, "folder": lambda _, k: rows[k]["folder"], "__bool__": lambda _: True})()))
		self.scope(patch.object(home, "REPO", str(self.root / "home")))
		self.scope(patch.object(status_files, "status_dirs", lambda: [(k, str(self.root / k / "status")) for k in rows]))
		self.scope(patch.object(status_files, "status_dir", lambda key="home": str(self.root / key / "status")))
		self.scope(patch.object(status_files, "_status_rel", lambda: "status"))
		self.scope(patch.object(status_files, "_owners", lambda: dict(self.owners)))

	def place(self, **entry):
		"""The file of the entry, as a dashboard read finds it."""
		with once.reads(files=True), reuse.on():
			return status_files.status_abspath(dict({"status": "status/a.md", "project_id": "home", "done": True}, **entry))

	def write(self, *parts):
		path = self.root.joinpath(*parts)
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text("STATUS: DONE\n")
		return str(path)

	def test_kept_while_the_folders_are_the_same(self):
		found = self.write("home", "status", "a.md")
		self.assertEqual(self.place(), found)
		with patch.object(status_files, "_resolve_place", side_effect=AssertionError("looked up again")):
			self.assertEqual(self.place(), found)

	def test_new_and_archived_files(self):
		self.place(tasks=[1])
		found = self.write("home", "status", "a.md")
		self.assertEqual(self.place(tasks=[1]), found)
		archived = self.root / "home" / "status" / "archive" / "2026-01" / "a.md"
		archived.parent.mkdir(parents=True)
		os.replace(found, archived)
		self.assertEqual(self.place(tasks=[1]), str(archived))
		later = archived.parent.parent / "2026-02" / "a.md"
		later.parent.mkdir()
		os.replace(archived, later)
		self.assertEqual(self.place(tasks=[1]), str(later))

	def test_task_given_to_another_project(self):
		home_path, other_path = (str(self.root / k / "status" / "a.md") for k in ("home", "other"))
		self.assertEqual(self.place(tasks=[1]), home_path)	# found nowhere: the path at the home
		self.owners[("t", "1")] = "other"
		self.assertEqual(self.place(tasks=[1]), other_path)


class Ledger(Scratch):
	def setUp(self):
		super().setUp()
		self.path = self.root / "ledger.jsonl"
		self.path.write_bytes(b"")
		for patched in (patch.object(places, "ledger_path", return_value=str(self.path)), patch.object(store, "_EVENTS", {}), patch.object(store, "_INFO", {})):
			self.scope(patched)

	def publish(self, put):
		revisions.publish(str(self.path), legacy(revisions.load(str(self.path)), op="test", by="test", project="home", ts="2026-01-01T00:00:00+00:00", put=put))

	def task(self, n, title="a"):
		self.publish({"T%d" % n: {"title": title, "order": [n, 0]}})

	def run_record(self):
		self.publish({"R:1": {"agent": "a"}})

	def rewrite(self, old, new):
		self.path.write_bytes(self.path.read_bytes().replace(old, new))
		tkit.drop_ledger_database(self.path)

	def fresh(self):
		return records.active(revisions.load(str(self.path), fresh=True))

	def test_facts_stay_for_a_write_without_one(self):
		self.task(1)
		first = store.shared_facts()
		self.run_record()
		second = store.shared_facts()
		self.assertIsNot(second[0], first[0])
		self.assertIs(second[1], first[1])
		self.assertIs(second[2], first[2])
		self.task(2)
		third = store.shared_facts()[1]
		self.assertEqual(third, self.fresh())
		self.assertEqual(len(third), len(first[1]) + 1)
		self.rewrite(b'"a"', b'"changed"')
		self.assertEqual(store.shared_facts()[1], self.fresh())
		self.assertIn("changed", json.dumps(store.shared_facts()[1]))

	def figures(self):
		metrics = {}
		store.ledger_events(False, metrics=metrics)
		return metrics["lines"], metrics["active_bytes"]

	def whole(self):
		return revisions.load(str(self.path)).n, self.path.stat().st_size

	def test_appends_need_no_full_restore_for_the_figures(self):
		self.task(1)
		self.assertEqual(self.figures(), self.whole())
		self.task(2)
		real = revisions.load

		def load(path, *, metrics=None, fresh=False):
			self.assertIsNone(metrics, "full restore after an append")
			return real(path, fresh=fresh)
		with patch.object(revisions, "load", load):
			self.assertEqual(self.figures(), self.whole())

	def test_figures_after_a_rewrite_and_a_cut(self):
		for n in range(1, 5):
			self.task(n)
		self.figures()
		self.rewrite(b'"a"', b'"longer"')
		self.assertEqual(self.figures(), self.whole())
		self.path.write_bytes(b"".join(self.path.read_bytes().splitlines(keepends=True)[:2]))
		tkit.drop_ledger_database(self.path)
		self.assertEqual(self.figures(), self.whole())


class Titles(unittest.TestCase):
	def setUp(self):
		spec = importlib.util.spec_from_file_location("kept_task_progress", ROOT / "examples" / "plugins" / "task_progress.py")
		self.plugin = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.plugin)
		self.blocks = ["### T1 | one\n- Status: open"]
		self.events = [{"kind": "t", "id": 1, "event": "add"}]
		self.parsed = []

		def field(block, name):
			self.parsed.append(name)
			return next((line.split(": ", 1)[1] for line in block.splitlines() if line.startswith("- %s: " % name)), None)
		self.main = SimpleNamespace(t_load=lambda dependencies=None: ("", list(self.blocks), []), ledger_events=lambda warn: list(self.events),
		                            t_num=lambda block: int(block.split()[1][1:]), q_field=field)

	def titles(self):
		return self.plugin._load_ledger_titles(".", self.main)

	def test_parsed_once_until_a_change(self):
		first = self.titles()
		first[1]["title"] = "changed by the caller"
		del self.parsed[:]
		self.assertEqual(self.titles()[1]["title"], "one")
		self.assertEqual(self.parsed, [])
		self.blocks[0] = "### T1 | one\n- Status: doing"
		self.assertEqual(self.titles()[1]["ledger_status"], "doing")
		self.events.append({"kind": "t", "id": 1, "event": "status", "project_id": "other"})
		self.assertEqual((self.titles()[1]["project_id"], self.titles()[1]["revision"]), ("other", 2))


if __name__ == "__main__":
	unittest.main()

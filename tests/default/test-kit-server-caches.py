#!/usr/bin/env python3
"""Caches of the SMK server: what each one reuses, and every change that ends the reuse (a second process, a replaced file)."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(__file__).resolve().parents[2]
KIT = str(ROOT / "session-master-kit")
sys.path.insert(0, KIT)
from smk.base import once
from smk.dashboard import snapshot_live, task_tokens
from smk.ledger import database, revisions as R, store, views
from smk.upkeep import archiver
from smk.usage import provider_quota as PQ

APPEND = """import sys
sys.path.insert(0, sys.argv[1])
from smk.ledger import revisions as R
if sys.argv[3]:
	R.database_for = lambda path: sys.argv[3]
R.append(sys.argv[2], by="other", project="home", ts="2026-01-02T00:00:00", op="progress", put={sys.argv[4]: {"text": "other"}})
"""


def _replace(path, data, stat):
	"""Put DATA in place of PATH as another file with the modification time of STAT."""
	new = str(path) + ".new"
	Path(new).write_bytes(data)
	os.utime(new, ns=(stat.st_atime_ns, stat.st_mtime_ns))
	os.replace(new, path)


class _Ledger(unittest.TestCase):
	"""A ledger of its own, with or without a database."""

	DB = False

	def setUp(self):
		"""An empty ledger with one event and no kept results."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.folder = Path(folder.name)
		self.path = self.folder / "ledger.jsonl"
		self.db = str(self.folder / "state" / "ledger.sqlite") if self.DB else ""
		for target, name, value in [(R, "database_for", lambda path: self.db or None), (store.places, "ledger_path", lambda: str(self.path)),
		                            (store, "_sample_path", lambda: str(self.folder / "samples.json"))]:
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		for cache in (store._INFO, store._EVENTS, R._SHARED, database._SHARED):
			cache.clear()
		task_tokens._HISTORY = (None, None)
		self.write("M1")

	def write(self, key, value=None):
		"""One event of this process."""
		R.append(self.path, by="master", project="home", ts="2026-01-01T00:00:00", op="progress", put={key: value or {"text": "one"}})

	def other(self, key):
		"""One event of a second process."""
		subprocess.run([sys.executable, "-c", APPEND, KIT, str(self.path), self.db, key], check=True)


class Once(unittest.TestCase):
	"""Results shared by the reads of one request."""

	def test_kept_only_inside_a_block_and_only_for_an_equal_state(self):
		"""Without a block every call computes; inside, one result per name and state, each caller with its own copy."""
		calls = []
		compute = lambda: calls.append(1) or {"n": [len(calls)]}
		once.once("a", 1, compute)
		once.once("a", 1, compute)
		self.assertEqual(len(calls), 2)
		result = []
		self.assertIs(once.once("a", 1, lambda: result), result)
		with once.reads():
			first = once.once("a", 1, compute)
			first["n"].append("changed")
			with once.reads():
				self.assertEqual(once.once("a", 1, compute), {"n": [3]})
			self.assertEqual(once.once("a", 1, compute), {"n": [3]})
			self.assertEqual(once.once("b", 1, compute), {"n": [4]})
			self.assertEqual(once.once("a", 2, compute), {"n": [5]})
		self.assertIsNone(once._KEPT.get())
		with once.reads():
			self.assertEqual(once.once("a", 2, compute), {"n": [6]})

	def test_the_block_ends_after_an_error(self):
		"""A failed request keeps nothing."""
		with self.assertRaises(RuntimeError):
			with once.reads():
				raise RuntimeError
		self.assertIsNone(once._KEPT.get())

	def test_snapshot_and_archive_run_inside_a_block(self):
		"""The dashboard build and archive-state share their reads."""
		for master in (type("M", (), {})(), type("M", (), {"proc_table_snapshot": staticmethod(once.reads)})()):
			with patch.object(snapshot_live.shared, "M", master, create=True):
				self.assertIsNotNone(snapshot_live._with_proc_table(once._KEPT.get))
		seen = []
		with patch.object(archiver, "M", type("M", (), {"GUARD": os.devnull})()), patch.object(archiver, "_archive_inbox",
		                  lambda *a, **k: seen.append(once._KEPT.get()) or {"archived": 0}):
			archiver.archive_state(targets=["inbox"], dry_run=True)
		self.assertEqual([kept is not None for kept in seen], [True])
		self.assertIsNone(once._KEPT.get())


class Tasks(_Ledger):
	"""One task replay per ledger state within a request."""

	def test_replay_reused_until_the_ledger_changes(self):
		"""The same state gives the kept tasks and wait data; an event of a second process gives new ones."""
		calls = []

		def replayed(kind, events, active_waits, dependencies):
			"""Note the number of events replayed and return canned lines."""
			calls.append(len(events))
			active_waits[len(events)] = "active"
			dependencies[len(events)] = "waits"
			return ["open %d" % len(events)], ["done"]

		with patch.object(views, "view_check"), patch.object(views, "_view_head", return_value="head"), \
		     patch.object(views.places, "t_path", return_value=""), patch.object(views.replay, "ledger_replay", replayed), \
		     patch.object(store.records, "facts", lambda state: [None] * state.n), patch.object(store.records, "active", lambda state, facts: facts):
			with once.reads():
				self.assertEqual(views.t_load(), ("head", ["open 1"], ["done"]))
				active, waits = {}, {}
				self.assertEqual(views.t_load(active, waits), ("head", ["open 1"], ["done"]))
				self.assertEqual((active, waits, calls), ({1: "active"}, {1: "waits"}, [1]))
				self.assertEqual(views.t_load(active)[1], ["open 1"])
				self.other("M2")
				active = {}
				self.assertEqual(views.t_load(active)[1], ["open 2"])
				self.assertEqual((active, calls), ({2: "active"}, [1, 2]))
			with patch.object(R, "load", wraps=R.load) as loads:
				views.t_load()
				self.assertEqual(loads.call_count, 1)	# outside a block: the ledger is loaded once
			views.t_load()
			self.assertEqual(calls, [1, 2, 2, 2])
			read = type("Read", (), {"events": lambda self: [None] * 7})()
			with once.reads():
				self.assertEqual(views.t_load(_read=read)[1], ["open 7"])
				self.assertEqual(views.t_load()[1], ["open 2"])


class History(_Ledger):
	"""Progress reports are read again only for another ledger state."""

	def history(self):
		"""The reports for the current state."""
		return task_tokens._recent_history(R.load(str(self.path)))

	def test_history_follows_the_ledger(self):
		"""Kept for one state, with own copies; read again after a second process wrote and after the file was replaced."""
		calls = []
		with patch.object(task_tokens, "_progress_history", lambda through: calls.append(through) or {1: [{"note": str(len(calls))}]}):
			first = self.history()
			first[1][0]["note"] = "changed"
			first[1].append({})
			self.assertEqual(self.history(), {1: [{"note": "1"}]})
			self.other("M2")
			self.assertEqual(self.history(), {1: [{"note": "2"}]})
			stat = os.stat(self.path)
			_replace(self.path, self.path.read_bytes().replace(b'"other"', b'"OTHER"'), stat)
			self.assertEqual(self.history(), {1: [{"note": "3"}]})
			self.assertEqual(calls, [1, 2, 2])


	def test_the_task_rows_use_the_kept_history(self):
		"""The dashboard asks the history of the state its progress rows come from."""
		state = R.load(str(self.path))
		progress = type("P", (), {"load": staticmethod(lambda: state), "rows": staticmethod(lambda state: [])})
		with patch.object(task_tokens.shared, "TP", object(), create=True), \
		     patch.object(task_tokens.shared, "ledger", type("L", (), {"progress": progress}), create=True), \
		     patch.object(task_tokens, "_recent_history", return_value="kept") as recent:
			self.assertEqual(task_tokens._load_task_progress_db(), ({}, "kept"))
		recent.assert_called_once_with(state)


class Figures(_Ledger):
	"""The file figures of the dashboard need a full restore only after the ledger files changed."""

	def figures(self):
		"""(events, figures) as the snapshot asks for them, and the number of full restores it took."""
		full, real = [], R.load

		def load(path, **options):
			"""Count the loads that ask for metrics, then load for real."""
			if "metrics" in options:
				full.append(1)
			return real(path, **options)

		found = {}
		with patch.object(store.revisions, "load", load):
			events = store.ledger_events(False, metrics=found)
		return events, found, len(full)

	def test_each_change_of_a_file_is_seen(self):
		"""Nothing changed: no restore. A second process, another file, time or size, a new or removed history file: one restore."""
		events, found, full = self.figures()
		self.assertEqual((found["lines"], full), (1, 1))
		again = self.figures()
		self.assertEqual((again[0], again[1]["active_bytes"], again[2]), (events, found["active_bytes"], 0))
		self.other("M2")
		events, found, full = self.figures()
		self.assertEqual((len(events), found["lines"], found["active_bytes"], full), (2, 2, self.path.stat().st_size, 1))
		data, stat = self.path.read_bytes(), self.path.stat()
		_replace(self.path, data, stat)
		self.assertEqual(self.figures()[2], 1, "another file of the same size and time")
		os.utime(self.path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 100))
		self.assertEqual(self.figures()[2], 1, "another time within the same second")
		stat = self.path.stat()
		self.path.write_bytes(data[:-1] + b" \n")	# a space more: still the same revisions
		os.utime(self.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
		events, found, full = self.figures()
		self.assertEqual((found["active_bytes"], full), (len(data) + 1, 1), "another size")
		history = Path(str(self.path) + ".history")
		history.mkdir()
		self.assertEqual(self.figures()[2], 0)
		(history / "note").write_bytes(b"x")
		self.assertEqual(self.figures()[2], 1)
		(history / "note").unlink()
		self.assertEqual(self.figures()[2], 1)
		self.assertEqual(list(store._INFO), [str(self.path)])

	def test_a_write_during_the_restore_is_seen_next_time(self):
		"""A second process writes after the full restore, before the answer is made: the next call restores again."""
		real = R.load

		def load(path, **options):
			"""Load for real, then let another writer act after a load that asks for metrics."""
			state = real(path, **options)
			if "metrics" in options:
				self.other("M2")
			return state

		with patch.object(store.revisions, "load", load):
			store.ledger_events(False, metrics={})
		events, found, full = self.figures()
		self.assertEqual((len(events), found["lines"], full), (2, 2, 1))

	def test_no_ledger_file_yet(self):
		"""A new project: no events, and the answer is kept until the file appears."""
		os.remove(self.path)
		events, found, full = self.figures()
		self.assertEqual((events, found["lines"], found["active_bytes"], full), ([], 0, None, 1))
		self.assertEqual(self.figures()[2], 0)
		self.write("M2")
		self.assertEqual(self.figures()[1]["lines"], 1)

	def test_a_seal_updates_the_figures(self):
		"""The snapshot of a seal is counted from."""
		self.figures()
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("M2")
		self.assertEqual(self.figures()[1]["since_snapshot"], 1)

	def test_a_damaged_ledger_is_never_answered_from_the_cache(self):
		"""Every call fails while the file is broken."""
		self.figures()
		self.path.write_bytes(b"{}\n")
		for _ in range(2):
			with self.assertRaises(store.KitError):
				self.figures()


class OnDatabase(_Ledger):
	"""The server keeps a database beside the ledger: the kept results follow a second process there too."""

	DB = True

	def test_a_second_process_is_seen(self):
		"""History and figures are new after an event written through the database."""
		calls, before, after = [], {}, {}
		with patch.object(task_tokens, "_progress_history", lambda through: calls.append(through) or {}):
			task_tokens._recent_history(R.load(str(self.path)))
			store.ledger_events(False, metrics=before)
			self.assertTrue(os.path.isfile(self.db))
			self.other("M2")
			task_tokens._recent_history(R.load(str(self.path)))
			events = store.ledger_events(False, metrics=after)
		self.assertEqual((calls, before["lines"], after["lines"], len(events)), ([1, 2], 1, 2, 2))


class Advance(_Ledger):
	"""A newer state of the database is made from the last one and the events saved since."""

	DB = True

	def full(self):
		"""Everything a restore of the whole database holds."""
		with closing(sqlite3.connect(self.db)) as con:
			state = database._state(con)
		return state.n, list(state.values.items()), state.versions, state.next_ids

	def load(self):
		"""(what the server process gets, whether the whole database was read for it)."""
		with patch.object(database, "_state", wraps=database._state) as whole:
			state = R.load(str(self.path))
		return (state.n, list(state.values.items()), state.versions, state.next_ids), bool(whole.call_count)

	def check(self, whole, why=""):
		"""The next load equals a full restore, and reads the whole database only when WHOLE."""
		self.assertEqual(self.load(), (self.full(), whole), why)

	def test_events_of_a_second_process_are_added(self):
		"""New and changed keys, ID numbers and an event whose time lies before the last one (clock set back)."""
		self.write("T1", {"title": "a"})
		self.write("M9")
		self.load()
		kept = R.load(str(self.path))
		before = list(kept.values.items()), dict(kept.versions), dict(kept.next_ids), kept.n
		self.other("T7")
		self.other("Q2/1")	# a new question turn does not force a full read
		self.other("T1")	# same key, a value of the same size, within the same second
		self.check(False)
		self.assertEqual((list(kept.values.items()), kept.versions, kept.next_ids, kept.n), before, "the earlier state is not changed")
		R.append(self.path, by="master", project="home", ts="2000-01-01T00:00:00", op="progress", put={"M10": {"text": "old"}})
		self.check(False, "clock back")

	def test_moved_values_stay_last(self):
		"""Old question turns stand behind all other values, as in a full restore."""
		for turn in (1, 2, 3):
			self.write("Q1/%d" % turn, {"text": str(turn)})
		self.write("Q1", {"last": 3})
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("M2")
		self.load()
		self.assertEqual(self.load()[0][1][-1][0], "Q1/1")
		self.other("M3")
		self.check(False)
		self.assertEqual(self.load()[0][1][-1][0], "Q1/1")

	def test_a_changed_old_turn_reads_everything(self):
		"""A question turn that the last state already held numbers the order anew."""
		self.write("Q1/1")
		self.load()
		self.other("Q1/1")
		self.check(True)

	def test_several_old_turns_keep_their_order(self):
		"""Turns 1 to 10 of question 10 are old: they stay last and in order; a revision that changes one of them with another key
		reads everything."""
		for turn in range(1, 13):
			self.write("Q10/%d" % turn, {"text": str(turn)})
		self.write("Q10", {"last": 12})
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("M2")
		self.load()
		self.other("M3")
		self.check(False)
		self.assertEqual([key for key, _ in self.load()[0][1][-10:]], ["Q10/%d" % turn for turn in range(1, 11)])
		R.append(self.path, by="master", project="home", ts="2026-01-03T00:00:00", op="progress",
		         put={"Q10/10": {"text": "new"}, "M4": {"text": "x"}})
		self.check(True)

	def test_a_seal_reads_everything(self):
		"""The history files changed."""
		self.load()
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("M2")
		self.check(True)

	def test_a_rebuilt_database_reads_everything(self):
		"""An earlier line of the ledger was edited and the database built again: same count and last event."""
		self.write("M2")
		self.load()
		self.path.write_bytes(self.path.read_bytes().replace(b'"one"', b'"uno"', 1))
		os.remove(self.db)
		database.ensure(str(self.path), self.db)
		self.write("M3")
		self.check(True)

	def test_another_last_event_reads_everything(self):
		"""Another database of the same build was put in place (a copy that went its own way)."""
		self.load()
		copy_ledger, copy_db = self.path.read_bytes(), Path(self.db).read_bytes()
		self.write("M2", {"text": "first"})
		self.load()
		stat = self.path.stat()
		_replace(self.path, copy_ledger, stat)
		_replace(self.db, copy_db, os.stat(self.db))
		self.write("M2", {"text": "other"})
		self.write("M3")
		self.check(True)

	def test_an_older_database_reads_everything(self):
		"""A copy from before the last event was put back."""
		self.load()
		old_ledger, old_db = self.path.read_bytes(), Path(self.db).read_bytes()
		self.write("M2")
		self.load()
		_replace(self.path, old_ledger, self.path.stat())
		_replace(self.db, old_db, os.stat(self.db))
		self.check(True)

	def test_another_mark_without_new_events_reads_everything(self):
		"""The database describes its file anew, with the same events."""
		self.load()
		with closing(sqlite3.connect(self.db)) as con, con:
			mark = json.loads(con.execute("SELECT v FROM meta WHERE k='mark'").fetchone()[0])
			con.execute("UPDATE meta SET v=? WHERE k='mark'", (json.dumps(dict(mark, other=1)),))
		self.check(True)

	def test_after_lines_only_in_the_file_everything_is_read(self):
		"""The last state held an event that the database had not saved."""
		self.load()
		with patch.object(R, "database_for", lambda path: None):
			self.write("M2")
		self.assertEqual(R.load(str(self.path)).n, 2)
		self.write("M3")
		self.check(True)

	def test_a_database_without_events(self):
		"""The first event after an empty state."""
		os.remove(self.path)
		os.remove(self.db)
		database.ensure(str(self.path), self.db)
		self.assertEqual(R.load(str(self.path)).n, 0)
		self.write("M2")
		self.check(True)


class Private(_Ledger):
	"""A writer's state is a copy made from the shared one."""

	DB = True

	def test_without_a_kept_state_a_writer_reads_its_own(self):
		"""A process that holds no state restores one for the writer: nothing to copy, nothing kept."""
		self.write("M2")
		database._SHARED.clear()
		with patch.object(database, "_state", wraps=database._state) as whole:
			own = R.load(str(self.path), fresh=True)
		self.assertEqual((whole.call_count, type(own.values), database._SHARED, list(own.values)), (1, dict, {}, ["M1", "M2"]))

	def test_no_second_read_and_changes_stay_private(self):
		"""Same keys and order; values are copied when read; the shared state never changes, and a second process is seen."""
		self.write("T1", {"title": "a", "list": [1]})
		self.write("M2")
		shared = R.load(str(self.path))
		before = [(key, repr(value)) for key, value in shared.values.items()]
		with patch.object(database, "_state", wraps=database._state) as whole:
			own = R.load(str(self.path), fresh=True)
		self.assertEqual(whole.call_count, 0)
		self.assertIsNot(own, shared)
		self.assertIs(R.load(str(self.path)), shared, "readers keep the shared state")
		self.assertEqual((own.n, list(own.values), len(own.values), own.versions, own.next_ids),
		                 (shared.n, list(shared.values), 3, shared.versions, shared.next_ids))
		self.assertIn("T1", own.values)
		self.assertEqual(own.values.shared, set(shared.values), "nothing is copied by a look at the keys")
		task = own.values["T1"]
		task["list"].append(2)
		self.assertIs(own.values["T1"], task, "copied once")
		self.assertEqual(own.values["T1"]["list"], [1, 2], "the own copy is kept")
		new = {"text": "new"}
		own.values["M2"] = new	# a key that was not read yet
		self.assertIs(own.values["M2"], new)
		mine = {"x": 1}
		own.values["M3"] = mine
		self.assertIs(own.values["M3"], mine)
		self.assertEqual(len(own.values), 4)
		del own.values["M1"]
		self.assertEqual(len(own.values), 3)
		self.assertNotIn("M1", own.values)
		self.assertNotIn("M1", own.values.shared)
		own.versions["T1"], own.next_ids["T"] = 99, 99
		self.assertEqual([(key, repr(value)) for key, value in shared.values.items()], before)
		self.assertEqual((shared.versions["T1"], shared.next_ids["T"]), (2, 2))
		self.other("M4")
		self.assertIn("M4", R.load(str(self.path), fresh=True).values)


class Stats(unittest.TestCase):
	"""The statistics file is summed once per request while it and the prices are unchanged."""

	def test_without_a_state_folder(self):
		"""No state folder (no project): the empty sums, inside a request too."""
		with once.reads():
			self.assertEqual(PQ._shared_stats_usage(None, None, 1.0), PQ._collect_local_stats_usage(None, now=1.0))

	def test_each_change_is_seen(self):
		"""A missing file that appears, a second process, another file, time or size, other prices."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		path = Path(folder.name) / "session-stats.jsonl"
		calls = []

		def usage(config=None):
			"""Ask for the shared usage and return the number of calls so far."""
			PQ._shared_stats_usage(folder.name, config, 1.0)
			return len(calls)

		with patch.object(PQ, "_collect_local_stats_usage", lambda state_dir, config, now: calls.append((state_dir, config, now)) or {}), once.reads():
			self.assertEqual((usage(), usage()), (1, 1))
			subprocess.run([sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('{}\\n')", str(path)], check=True)
			self.assertEqual((usage(), usage()), (2, 2))
			stat = path.stat()
			_replace(path, b"[]\n", stat)
			self.assertEqual(usage(), 3, "another file of the same size and time")
			os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 100))
			self.assertEqual(usage(), 4, "another time")
			stat = path.stat()
			with open(path, "ab") as file:
				file.write(b"\n")
			os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
			self.assertEqual(usage(), 5, "another size")
			self.assertEqual((usage({"pricing": {"m": 1}}), usage({"pricing": {"m": 2}}), usage({"pricing": {"m": 2}})), (6, 7, 7))
		self.assertEqual(calls[-1], (folder.name, {"pricing": {"m": 2}}, 1.0))
		with patch.object(PQ, "_shared_stats_usage", return_value={}) as shared:
			PQ.probe_provider_quota("claude", state_dir=folder.name, config={}, now=1.0, _overrides={})
		self.assertEqual(shared.call_args.args, (folder.name, {}, 1.0))


class Server(unittest.TestCase):
	"""What an idle page asks for again and again is not computed or written again while its inputs are unchanged."""

	def setUp(self):
		"""A folder of its own."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.folder = os.path.realpath(folder.name)

	def test_task_usage(self):
		"""Computed again after other statistics or another run log, else a private copy of the kept result."""
		from smk.dashboard import shared
		calls = []
		runs = os.path.join(shared.M.STATE, "agent-runs.jsonl")
		os.makedirs(shared.M.STATE, exist_ok=True)
		with patch.object(task_tokens, "_collect_task_usage_by_id", lambda stats_rows=None: calls.append(1) or {1: {"n": len(calls)}}):
			first = task_tokens.cached_task_usage([], ("stats", 1))
			first[1]["n"] = 99
			self.assertEqual(task_tokens.cached_task_usage([], ("stats", 1)), {1: {"n": 1}})
			self.assertEqual(task_tokens.cached_task_usage([], ("stats", 2)), {1: {"n": 2}})
			with open(runs, "a", encoding="utf-8") as file:
				file.write("{}\n")
			self.assertEqual(task_tokens.cached_task_usage([], ("stats", 2)), {1: {"n": 3}})

	def test_file_heads(self):
		"""The head of a settled brief is read once; a changed file is read again."""
		import agent_metadata
		path = os.path.join(self.folder, "brief.md")
		Path(path).write_text("Model: first\n", encoding="utf-8")
		os.utime(path, (1000, 1000))
		reads = []
		with patch.object(agent_metadata, "text_fields", lambda text: reads.append(text) or {"text": text}):
			self.assertEqual(agent_metadata._header(path), agent_metadata._header(path))
			self.assertEqual(len(reads), 1)
			Path(path).write_text("Model: other\n", encoding="utf-8")
			os.utime(path, (1001, 1001))	# same size: only the time tells, and ctime stands still within one step of a coarse file clock
			self.assertEqual(agent_metadata._header(path), {"text": "Model: other\n"})

	def test_statistics_not_rewritten(self):
		"""Recording the same rows leaves the file as it is; other numbers are written."""
		from smk.usage import session_stats as S
		ledger = os.path.join(self.folder, "session-stats.jsonl")
		row = {"file": os.path.join(self.folder, "a.jsonl"), "fresh": 1}
		with patch.object(S, "LEDGER", ledger):
			S.upsert([row])
			before = os.stat(ledger)
			S.upsert([dict(row)])
			self.assertEqual((os.stat(ledger).st_ino, os.stat(ledger).st_mtime_ns), (before.st_ino, before.st_mtime_ns))
			S.upsert([dict(row, fresh=2)])
			self.assertEqual(json.loads(Path(ledger).read_text(encoding="utf-8"))["fresh"], 2)

	def test_archive_months(self):
		"""Listed once per collection; a new month is there in the next one."""
		from smk.agents import status_files
		live = os.path.join(self.folder, "job.md")
		os.makedirs(os.path.join(self.folder, "archive", "2026-11"))
		with patch.object(status_files, "_months", wraps=status_files._months) as listed:
			with once.reads():
				status_files._archive_places(live)
				self.assertEqual(len(status_files._archive_places(live)), 1)
			self.assertEqual(listed.call_count, 1)
			os.makedirs(os.path.join(self.folder, "archive", "2026-12"))
			with once.reads():
				self.assertEqual(len(status_files._archive_places(live)), 2)

	def test_text_only_results(self):
		"""Picture paths and price keys are worked out once: they depend on their words alone."""
		from smk.dashboard import shared
		from smk.providers import limits
		question_pictures = shared.submod("question_pictures")
		other = os.path.join(self.folder, "other")
		for project in (self.folder, other):
			self.assertEqual(question_pictures._scoped_path(project, "a.png"), question_pictures._scoped_path.__wrapped__(project, "a.png"))
		self.assertTrue(hasattr(limits._default_price_key, "cache_info"))
		for model in ("claude-sonnet-5-6", "no-such-model"):
			self.assertEqual(limits._default_price_key(model), limits._default_price_key.__wrapped__(model))


class DashboardRules(unittest.TestCase):
	"""Single rules of the dashboard's reuse, figures, labels and limits."""

	def test_task_usage_is_computed_again_when_a_ledger_state_changes(self):
		"""Task usage is computed anew after a ledger state changes."""
		first, other = object(), object()
		with patch.object(task_tokens, "_usage_inputs", side_effect=[(1, 2, 3, first, first), (1, 2, 3, first, first), (1, 2, 3, other, first),
		                                                              (1, 2, 3, other, other)]), \
		     patch.object(task_tokens, "_collect_task_usage_by_id", return_value={}) as built, patch.object(task_tokens, "_USAGE", (None, None)):
			counts = [(task_tokens.cached_task_usage([], None), built.call_count)[1] for _ in range(4)]
		self.assertEqual(counts, [1, 1, 2, 3])

	def test_a_header_written_just_now_is_not_kept(self):
		"""A file header written just now is read again next time."""
		import agent_metadata
		with tempfile.TemporaryDirectory() as folder:
			path = os.path.join(folder, "brief.md")
			Path(path).write_text("x\n")
			for age, kept in ((0, False), (60, True)):
				os.utime(path, (time.time() - age,) * 2)
				agent_metadata._header(path)
				self.assertEqual(path in agent_metadata._HEADERS, kept, age)

	def test_archive_months_belong_to_their_folder(self):
		"""Status files of one folder are not reused for another."""
		from smk.agents import status_files
		with tempfile.TemporaryDirectory() as folder, once.reads():
			for name, month in (("a", "2026-01"), ("b", "2026-02")):
				os.makedirs(os.path.join(folder, name, "archive", month))
			for name, month in (("a", "2026-01"), ("b", "2026-02")):
				self.assertEqual(status_files._archive_places(os.path.join(folder, name, "s.md")), [os.path.join(folder, name, "archive", month, "s.md")])

	def test_excess_is_capped_by_the_unmeasured_charges(self):
		"""The unmeasured charges cap the excess that is taken off."""
		from smk.dashboard import metrics_windows
		for total, expected in ((0, 15), (14, 15), (24, 24)):	# never below the measured part
			values = {"a": 20, "b": 5}
			metrics_windows._take_excess(values, {"a": 10}, total)
			self.assertEqual(sum(values.values()), expected, total)

	def test_database_labels(self):
		"""Databases are labelled by the project and place they belong to."""
		from smk.dashboard import metrics_sqlite
		from smk.project import folders
		with tempfile.TemporaryDirectory() as root:
			root = os.path.realpath(root)
			master = type("M", (), {"PROJECT": root, "PROJECTS": None})()
			inside = os.path.join(root, folders.TEMP, folders.DATABASES, "0123456789abcdef.sqlite")
			outside = os.path.join(root, "0123456789abcdef.sqlite")
			with patch.object(metrics_sqlite.shared, "M", master, create=True), patch.object(folders, "main_checkout", return_value=None):
				for full, used, label, leftover in ((inside, False, "0123456789abcdef.sqlite", False), (outside, False, "0123456789abcdef.sqlite", True),
				                                    (inside, True, "Ledger", False)):
					got = metrics_sqlite._describe(os.path.basename(full), full, used)
					self.assertEqual((got["label"], got["leftover"]), (label, leftover), (full, used))

	def test_answers_over_the_size_limit_are_refused(self):
		"""Answers over the size limit are refused."""
		from smk.dashboard import api_core
		with patch.object(api_core, "MAX_JSON", 40):	# the last one: every part fits, the whole answer does not
			for made in (lambda: api_core.encode_json({"a": "x" * 40}), lambda: api_core.Panels({"panels": {"a": {"data": "x" * 40}}}, {}).encode(),
			             lambda: api_core.Panels({"panels": {"a": {"version": "1"}, "b": {"version": "2"}}}, {}).encode()):
				with self.assertRaises(api_core.ApiError):
					made()


class Sums(unittest.TestCase):
	"""T1623: the task groups of a window add up to the window."""

	def test_charges_without_a_usage_record(self):
		"""A task charge that no usage record covers counts only up to the measured usage."""
		import datetime
		from smk.dashboard import metrics_windows
		now = datetime.datetime.now(datetime.timezone.utc)
		stamp = (now - datetime.timedelta(hours=1)).isoformat(timespec="seconds")
		events = [{"ts": stamp, "kind": "t", "id": n, "event": "add", "title": "Plain %d" % n, "category": c} for n, c in ((1, "kit"), (2, "art"))]
		events += [{"ts": stamp, "kind": "t", "id": n, "event": "tokens", "tokens": amount, "agent": "gone-%d" % n} for n, amount in ((1, 700), (2, 301))]
		rows = [{"time": stamp, "tokens": 1000, "agent": "other", "model": "claude-sonnet-5-6", "provider": "claude"}]
		result = metrics_windows._collect_window_breakdowns([], ledger_rows=rows, events=events)
		for name in ("daily", "weekly"):
			self.assertEqual(sum(g[name + "_tokens"] for g in result["by_task_group"]), result["windows"][name]["fresh"], name)


REFRESH = """import json, os, sys
kit, home = sys.argv[1], sys.argv[2]
sys.path.insert(0, kit)
import dashboard
from smk.dashboard import api_core, api_reads
settings = os.path.join(kit, "session-master.json")


def known(key):
	try:
		api_reads._scope(api_core._live_snapshot(), {"project": [key]}, {"tasks"})
		return True
	except api_core.ApiError:
		return False


def write(keys):
	with open(settings, "w") as file:
		json.dump({"projects": {k: {"folder": os.path.join(os.path.dirname(home), k)} for k in keys}}, file)
	api_core._invalidate()


out = [known("one")]
for keys in (["one"], ["one", "two"], ["two"]):
	write(keys)
	out.append([known("one"), known("two")])
with open(settings, "w") as file:
	file.write("{broken")
api_core._invalidate()
out.append(known("two"))
print(json.dumps(out))
"""


class NewProject(unittest.TestCase):
	"""A project registered while the server runs is known to the filtered statistics without a restart."""

	def test_registry_follows_the_settings(self):
		"""Added, a second one added, one removed; a file that cannot be read keeps the list."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		root = os.path.realpath(folder.name)
		home, state = os.path.join(root, "home"), os.path.join(root, "state")
		for path in (home, state, os.path.join(root, "one"), os.path.join(root, "two")):
			os.makedirs(path)
		kit = os.path.join(home, "session-master-kit")
		tkit.copy_kit(kit)
		for name in ("session-master.json", "session-master-config.json"):
			if os.path.exists(os.path.join(kit, name)):
				os.remove(os.path.join(kit, name))
		env = {k: v for k, v in os.environ.items() if not any(part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "SMK_"))}
		env.update(SESSION_MASTER_DIR=state, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		done = subprocess.run([sys.executable, "-I", "-c", REFRESH, kit, home], env=env, cwd=home, capture_output=True, text=True, timeout=120)
		self.assertEqual(done.returncode, 0, done.stderr[-2000:])
		self.assertEqual(json.loads(done.stdout.splitlines()[-1]), [False, [True, False], [True, True], [False, True], True], done.stderr[-2000:])


if __name__ == "__main__":
	unittest.main()

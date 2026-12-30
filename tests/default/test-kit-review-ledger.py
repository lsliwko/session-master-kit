"""Ledger: cut lines, lost databases, busy readers, project copies, restore, open-only changes, imported and attached content."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)
sys.path.pop(0)

sys.dont_write_bytecode = True
sys.path.insert(0, tkit.KIT)
from smk.ledger import host
OPTS = SimpleNamespace(CONFIG={})
host.register(lambda name: getattr(OPTS, name))	# the ledger modules read their settings while they are imported
from smk.ledger import database as db, revisions as R, store, append, project_history as H, records, replay, query_views as Q, task_cmds, entries, imports, views
from smk.base.errors import KitError

RID = "a" * 32


def row(n, put, **kw):
	return dict(v=2, n=n, by="tester", project="home", ts="2026-12-01T00:00:00Z", op="add", put=put, **kw)


def facts(*events):
	state = R.State()
	for ev in events:
		state.apply(records.command(state, [dict(id=1, kind="q", ts="2026-12-01T00:00:00Z", **ev)], staged=True))
	return state, records.facts(state)


class Review(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory(prefix="smk review ")
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)
		self.path, self.db = str(self.dir / "l.jsonl"), str(self.dir / "l.sqlite")
		self.opts = SimpleNamespace(CONFIG={}, PROJECTS=None, REPO=tmp.name, STATE=tmp.name, PROJECT=tmp.name, TOOLING={},
		                            P=SimpleNamespace(open_retry=open), kit_version=lambda: "1.2.3", session_pid=lambda: None)
		host.register(lambda name: getattr(self.opts, name))
		for target in (patch.dict(os.environ, {"MASTER_LEDGER_FILE": self.path}),
		               patch.object(R, "database_for", lambda p: self.db if str(p) == self.path else None),
		               patch.object(store, "_database_for", lambda p: self.db if str(p) == self.path else None)):
			target.start()
			self.addCleanup(target.stop)

	def test_cut_line_is_no_saved_request(self):
		line = R.encode(row(1, {"T1": {"title": "draft", "req": RID}}, req=RID))
		Path(self.path).write_bytes(line[:line.index(RID.encode()) + 32])
		self.assertFalse(append.request_saved(RID))
		Path(self.path).write_bytes(R.encode(row(1, {"T1": {"text": RID}})))
		self.assertFalse(append.request_saved(RID), "an id quoted in a text is no request")
		Path(self.path).write_bytes(line)
		self.assertTrue(append.request_saved(RID))

	def test_sealed_request_without_database(self):
		db.publish(self.path, self.db, row(1, {"T1": {}}, req=RID))
		db.create_snapshot(self.path, self.db)
		self.assertTrue(append.request_saved(RID))
		os.remove(self.db)
		self.assertTrue(append.request_saved(RID))
		Path(self.db).write_bytes(b"not a database")
		self.assertTrue(append.request_saved(RID))
		self.assertFalse(append.request_saved("b" * 32))

	def test_cache_sees_every_line_of_the_file(self):
		db.publish(self.path, self.db, row(1, {"T1": {}}))
		head, last = Path(self.path).read_bytes(), R.encode(row(3, {"T3": {}}))
		for title in ("v1", "v2"):
			Path(self.path).write_bytes(head + R.encode(row(2, {"T2": {"title": title}})) + last)
			R.load(self.path)
			self.assertEqual(R.load(self.path, fresh=True).values["T2"]["title"], title)

	def test_busy_reader_never_sees_a_rolled_back_line(self):
		db.publish(self.path, self.db, row(1, {"T1": {}}))
		reader = db._connect(self.db, readonly=True)
		reader.execute("BEGIN")
		db._top(reader)
		appended = []
		real = db._append
		with patch.object(db, "BUSY_MS", 10), patch.object(db, "_append", lambda *a: (appended.append(a), real(*a))):
			with self.assertRaisesRegex(KitError, "nothing was saved"):
				db.publish(self.path, self.db, row(2, {"T2": {}}, req=RID))
		reader.close()
		self.assertEqual(appended, [])
		self.assertEqual(R.load(self.path).n, 1)

	def copy_case(self, content):
		folder = self.dir / "copy"
		folder.mkdir(exist_ok=True)
		part = folder / "history-0001.jsonl"
		Path(self.path).write_bytes(R.encode(row(1, {"T1": {"title": "original"}, "T2": {}})))
		part.write_bytes(content)
		copy = H.Copy("home", str(self.dir), str(folder))
		return part, H._compare_one(copy, H._Ledger(self.path))[1]

	def test_divergent_copy_without_line_end_stays(self):
		other = R.encode(row(1, {"T1": {"title": "independent"}, "T2": {}})).rstrip()
		part, entry = self.copy_case(other)
		self.assertTrue(entry["problem"])
		self.assertEqual(part.read_bytes(), other)

	def test_whole_and_cut_tails_of_the_ledger_are_completed(self):
		line = R.encode(row(1, {"T1": {"title": "original"}, "T2": {}}))
		for content in (line.rstrip(), line[:-20]):
			part, entry = self.copy_case(content)
			self.assertFalse(entry["problem"])
			self.assertEqual(part.read_bytes(), line)

	def test_restore_never_replaces_a_new_file(self):
		part, out = self.dir / "history-0001.jsonl", self.dir / "restored.jsonl"
		copy = H.Copy("home", str(self.dir), str(self.dir))
		def racing():
			out.write_bytes(b"created after check")
			return [(str(part), R.encode(row(1, {"T1": {}})))]
		with patch.object(H, "_copies", return_value={"home": copy}), patch.object(copy, "read", side_effect=racing), \
		     patch.object(store, "_with_ledger_lock", side_effect=lambda fn: fn()):
			with self.assertRaisesRegex(KitError, "exists"):
				H.restore(str(out))
		self.assertEqual(out.read_bytes(), b"created after check")
		self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["restored.jsonl"])

	def test_status_after_a_concurrent_done(self):
		db.publish(self.path, self.db, row(1, {"T1": dict(order=[1, 0], title="race", stage="open")}))
		real = append.ledger_append
		def interleave(evs, **kw):
			db.publish(self.path, self.db, records.command(R.load(self.path, fresh=True),
			           [dict(kind="t", id=1, event="done", text="test", ts="2026-12-01T00:00:00Z")], staged=True))
			return real(evs, **kw)
		self.opts.GUARD, self.opts.lock_ex, self.opts.read_lock = str(self.dir / "guard"), lambda f: None, lambda: {}
		self.opts.master_blocks, self.opts.plugin_event = lambda *a, **k: None, lambda *a, **k: None
		with patch.object(views, "view_check"), patch.object(views, "t_save"), patch.object(views, "list_path", return_value="local"), \
		     patch.object(append, "ledger_append", side_effect=interleave), patch.object(store, "_with_ledger_lock", side_effect=lambda fn: fn()), \
		     patch.object(store, "master_only_write"):
			with self.assertRaisesRegex(KitError, "T1 is not open"):
				task_cmds.t_status(1, "doing")
		state = R.load(self.path)
		self.assertEqual(Q.rows(state.values, state.n)["v_tasks"][0][3], "closed")

	def test_edits_of_imported_entries_are_shown(self):
		old = self.dir / "old.md"
		old.write_text("# Tasks\n\n## Open\n\n### T1 | old\n- Added: 2026-12-01\n- Source: user\n- Task: first\n  second\n"
		               "- Status: open (2026-12-01)\n\n## Done\n")
		state = R.State()
		state.apply(records.command(state, imports.markdown_events(str(self.dir / "none.md"), str(old)), staged=True))
		before = replay.ledger_replay("t", records.facts(state))[0][0]
		state.apply(records.command(state, [dict(id=1, kind="t", event="set", title="new", text="replacement")], staged=True))
		block = replay.ledger_replay("t", records.facts(state))[0][0]
		self.assertEqual(block, before.replace("| old", "| new").replace("first\n  second", "replacement"))

	def test_edits_of_imported_questions_are_shown(self):
		raw = "### Q1 | old\n- Asked: 2026-12-01\n- Question: first\n  second\n  - a sub point\n- Status: open\n\n"
		state, _ = facts(dict(event="add", title="old", text="first", raw=raw))
		state.apply(records.command(state, [dict(id=1, kind="q", event="edit", title="new", text="replacement", ts="2026-12-01T00:00:00Z")], staged=True))
		block = replay.ledger_replay("q", records.facts(state))[0][0]
		self.assertEqual(entries.q_title(block), "new")
		self.assertIn("- Question: replacement\n- Status: open\n", block)

	def test_picture_added_after_a_replacement(self):
		_, events = facts(dict(event="add", title="p", text="choose", pictures=["old.png"]),
		                  dict(event="edit", replace_pictures=True, pictures=["new.png"]), dict(event="picture", pictures=["later.png"]))
		self.assertEqual(replay.q_attached_pictures(replay.ledger_replay("q", events)[0][0]), ["new.png", "later.png"])

	def test_reopened_thread_closed_by_the_master(self):
		state, events = facts(dict(event="add", title="p", text="question"), dict(event="answer", text="yes", stays=True, answer_id="aa"),
		                      dict(event="reopen", text="again"), dict(event="answer", text="closed", closure="master"))
		self.assertEqual(replay.question_threads(events)[1]["turn"], "closed")
		self.assertEqual(state.values["Q1"]["turn"], "closed")


if __name__ == "__main__":
	unittest.main()

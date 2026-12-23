#!/usr/bin/env python3
"""Check routing, history and first writes against isolated project ledgers."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "tests")] + sys.path):
	import kit


class Consistency(unittest.TestCase):
	"""Exercise ledger consistency across project changes and legacy views."""
	@classmethod
	def setUpClass(cls):
		"""Install an isolated kit with a second project and load ledger modules."""
		project = kit.temp_project()
		cls.root = Path(project.proj).resolve()
		extra = cls.root.parent / "extra"
		extra.mkdir()
		installed = kit.copy_kit(cls.root / "session-master-kit", ROOT / "session-master-kit")
		config = {"projects": {"extra": {"folder": str(extra)}}}
		(installed / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")
		env = patch.dict(os.environ, project.env, clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		with patch.object(sys, "path", [str(installed)] + sys.path):
			import master
		assert Path(master.PROJECT).resolve() == cls.root
		cls.ledger = master._submod("ledger")
		from smk.ledger import revisions
		from smk.usage import model_quality
		cls.revisions, cls.quality, cls.error = revisions, model_quality, master.KitError

	def setUp(self):
		"""Create per-test ledger and view paths and capture command output."""
		folder = self.root / str(len(list(self.root.iterdir())))	# short: a sealed history file adds 140 characters, Windows allows 259
		folder.mkdir()
		self.path = folder / "ledger.jsonl"
		self.tasks = folder / "tasks.md"
		self.questions = folder / "questions.md"
		self.hashes = Path(tkit.side(self.path, ".views.json"))
		env = patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path), MASTER_TASKS_FILE=str(self.tasks),
		                 MASTER_QUESTIONS_FILE=str(self.questions))
		env.start()
		self.addCleanup(env.stop)
		output = redirect_stdout(StringIO())
		output.__enter__()
		self.addCleanup(output.__exit__, None, None, None)

	def _file_store(self):
		"""The dashboard fact cache describes text-ledger inputs; it serves only a ledger without a database."""
		without = patch.object(self.revisions, "database_for", None)
		without.start()
		self.addCleanup(without.stop)

	@contextmanager
	def _writes(self, fail=()):
		"""Record atomic replacements under the ledger lock and optionally fail selected paths."""
		from smk.ledger import store
		original = store._atomic_write_bytes
		paths = []

		def write(path, data):
			"""Inject errors before the selected file is replaced."""
			self.assertTrue(store._LEDGER_LOCK_HELD[0])
			paths.append(Path(path))
			if Path(path) in fail:
				raise OSError(Path(path).name)
			original(path, data)

		with patch.object(store, "_atomic_write_bytes", write):
			yield paths

	def test_refresh_uses_one_locked_read_and_one_replay_per_kind(self):
		"""The views are worked out once, before the lock; the locked read only confirms that nothing changed."""
		from smk.ledger import replay, store, views
		self.ledger.q_add("Ready?")
		self.ledger.t_add("Check", "Check", after="Q1")
		self.ledger.chat_write("ask", text="Details?")
		read = store.ledger_events

		held = []

		def noted_read(*args):
			"""Note whether the ledger lock was held during this read."""
			held.append(store._LEDGER_LOCK_HELD[0])
			return read(*args)

		for request, order in [(("q",), "qt"), (("t", "q", "t"), "tq")]:
			with self._writes() as writes, patch.object(store, "ledger_events", side_effect=noted_read), \
			     patch.object(replay, "_replay", wraps=replay._replay) as passes, \
			     patch.object(store, "_with_ledger_lock", wraps=store._with_ledger_lock) as locks:
				views._write_views(request)
			locks.assert_called_once()
			self.assertEqual(held, [False, True])
			held.clear()
			self.assertEqual([call.args[0] for call in passes.call_args_list], list(order))
			self.assertIs(passes.call_args_list[0].args[1], passes.call_args_list[1].args[1])
			self.assertEqual(writes, [self.questions if k == "q" else self.tasks for k in order] + [self.hashes])
			self.assertIn("## From author", self.questions.read_text(encoding="utf-8"))
			self.assertIn("BLOCKED", self.tasks.read_text(encoding="utf-8"))

	def test_refresh_after_a_write_in_between(self):
		"""A write between the early work and the lock makes the locked refresh work the views out again."""
		from smk.ledger import store, views
		self.ledger.q_add("First?")
		lock = store._with_ledger_lock

		def late(fn, *args, **kwargs):
			"""Another writer is faster: its event is in the ledger before this refresh gets the lock."""
			with patch.object(store, "_with_ledger_lock", lock):
				self.ledger.q_add("Second?")
				self.questions.write_text("old", encoding="utf-8")
			return lock(fn, *args, **kwargs)

		with patch.object(store, "_with_ledger_lock", late):
			views._write_views(("q",))
		self.assertIn("Second?", self.questions.read_text(encoding="utf-8"))

	def test_timed_waits_and_archive(self):
		"""Timed waits refresh tasks first even without a dependency. Archiving uses the same order."""
		self.ledger.t_add("Check", "Check")
		pair = [self.tasks, self.questions, self.hashes]
		with self._writes() as writes:
			self.ledger.q_add("Ready?", prov={"blocks": [1]})
		self.assertEqual(writes, pair)
		with self._writes() as writes:
			self.ledger.q_answer(1, "Yes")
		self.assertEqual(writes, pair)
		with self._writes() as writes:
			self.ledger.write_view("q")
		self.assertEqual(writes, [self.questions, self.hashes])
		self.ledger.t_add("Review", "Review", after="T1")
		with self._writes() as writes:
			self.ledger.q_add("Still ready?", prov={"blocks": [1]})
			self.ledger.q_answer(2, "Yes")
		self.assertEqual(writes, pair + pair)
		self.ledger.t_done(1, "Checked")
		with self._writes() as writes:
			result = self.ledger.M._submod("archiver")._archive_ledger(None)
		self.assertEqual(result["archived_items"], 1)
		self.assertEqual(writes, pair)
		self.assertNotIn("### T1 ", self.tasks.read_text(encoding="utf-8"))

	def test_refresh_after_question_callback_reads_new_state(self):
		"""A plugin can change the ledger before the separate task notification."""
		self.ledger.t_add("Review", "Review")
		block = dict(kind="t", id=1, event="block")

		def change(event, **fields):
			"""Write a task title without refreshing the view inside the callback."""
			if event == "q_add":
				self.assertFalse(self.ledger._LEDGER_LOCK_HELD[0])
				self.ledger.ledger_append([dict(kind="t", id=1, event="set", title="Revised")])

		with self._writes() as writes, patch.object(self.ledger.M, "plugin_event", change):
			self.ledger.q_add("Ready?", question_block=block)
		self.assertEqual(writes, [self.questions, self.tasks, self.hashes, self.tasks, self.hashes])
		self.assertIn("### T1 | Revised", self.tasks.read_text(encoding="utf-8"))

	def test_answer_reuses_only_current_facts_and_questions(self):
		"""Reuse the pre-answer projection, then read the published answer for the views."""
		from smk.ledger import records, replay
		self.ledger.q_add("Ready?")
		self.ledger.t_add("First", "First")
		self.ledger.t_add("Second", "Second", after="T1")
		with patch.object(records, "facts", wraps=records.facts) as facts, \
		     patch.object(replay, "_replay", wraps=replay._replay) as passes, \
		     patch.object(self.revisions, "_restore", wraps=self.revisions._restore) as restores:
			self.ledger.q_answer(1, "Yes")
		self.assertEqual([call.args[0].n for call in facts.call_args_list], [3, 4])
		self.assertEqual(restores.call_count, 0)  # the database holds the state; the text ledger is not restored
		first = passes.call_args_list[0].args[1]
		self.assertEqual(sum(c.args[0] == "q" and c.args[1] is first for c in passes.call_args_list), 1)
		self.assertIn("- Answer: Yes", self.questions.read_text(encoding="utf-8"))

	def test_answer_rechecks_turn_under_lock(self):
		"""A prompt edited after the initial read cannot accept a stale answer."""
		from smk.ledger import append
		self.ledger.q_add("Ready?")
		write = append.ledger_append

		def edit_first(events, *args, **kwargs):
			"""Interleave an edit before the answer takes the lock."""
			if events[0]["event"] == "answer":
				self.ledger.q_edit(1, text="Still ready?")
			return write(events, *args, **kwargs)

		with patch.object(append, "ledger_append", edit_first), self.assertRaisesRegex(self.error, "changed"):
			self.ledger.q_answer(1, "Yes", dashboard=True, revision=1)
		self.assertEqual(self.revisions.load(self.path).n, 2)
		self.assertIn("Still ready?", self.ledger.q_load()[1][0])

	def test_answer_notice_can_change_ledger_before_refresh(self):
		"""A nested write after the project lookup must reach the locked refresh."""
		self.ledger.t_add("Review", "Review")
		self.ledger.q_add("Ready?", prov={"blocks": [1]})

		def change(source, text, **fields):
			"""Change a task without updating the markdown."""
			if source == "question-answer":
				self.ledger.ledger_append([dict(kind="t", id=1, event="set", title="Revised")])

		with patch.object(self.ledger.M, "post", change):
			self.ledger.q_answer(1, "Yes")
		self.assertIn("### T1 | Revised", self.tasks.read_text(encoding="utf-8"))
		self.assertIn("- Answer: Yes", self.questions.read_text(encoding="utf-8"))

	def test_failed_pair_keeps_original_error(self):
		"""No hash write after a first failure. A secondary hash failure must preserve the view error."""
		from smk.ledger import views
		self.path.touch()
		with self._writes([self.tasks]) as writes, self.assertRaisesRegex(OSError, "tasks.md"):
			views._write_views(("t", "q"))
		self.assertEqual(writes, [self.tasks])
		with self._writes([self.questions, self.hashes]) as writes, redirect_stderr(StringIO()) as warnings, \
		     self.assertRaisesRegex(OSError, "questions.md"):
			views._write_views(("t", "q"))
		self.assertEqual(writes, [self.tasks, self.questions, self.hashes])
		self.assertIn("views.json", warnings.getvalue())
		self.assertFalse(self.hashes.exists())

	def test_partial_pair_preserves_backups_and_hashes(self):
		"""Only completed writes get new hashes. A retry must keep the first hand-edit backup."""
		self.ledger.q_add("Ready?")
		self.ledger.t_add("Review", "Review", after="Q1")
		before = json.loads(self.hashes.read_bytes())
		for path in (self.questions, self.tasks):
			path.write_bytes(b"# Custom\r\n\r\n## Open\r\nEdited\r\n")
		with self._writes([self.tasks]) as writes, redirect_stderr(StringIO()) as warnings, self.assertRaisesRegex(OSError, "tasks.md"):
			self.ledger.write_view("q")
		self.assertEqual(writes, [self.questions, self.tasks, self.hashes])
		self.assertEqual(warnings.getvalue().count("edited by hand"), 2)
		self.assertTrue(self.questions.read_bytes().startswith(b"# Custom\n\n## Open\n"))
		before[str(self.questions)] = hashlib.sha256(self.questions.read_bytes()).hexdigest()
		self.assertEqual(json.loads(self.hashes.read_bytes()), before)
		self.ledger.write_view("q")
		for path in (self.questions, self.tasks):
			self.assertEqual([Path(p).read_bytes() for p in tkit.kept(path)], [b"# Custom\r\n\r\n## Open\r\nEdited\r\n"])

	def test_import_reports_before_second_failure(self):
		"""Keep the first file's comparison and backup even if the second write fails."""
		for path in (self.questions, self.tasks):
			path.write_bytes(b"# Custom\r\n\r\n## Open\r\n")
		with self._writes([self.tasks]) as writes, redirect_stderr(StringIO()) as warnings, self.assertRaisesRegex(OSError, "tasks.md"):
			self.ledger.ledger_import()
		self.assertEqual(writes, [self.questions, self.tasks, self.hashes])
		self.assertIn("questions.md differs", warnings.getvalue())
		self.assertEqual([Path(p).read_bytes() for p in tkit.kept(self.questions, "pre-ledger")], [self.tasks.read_bytes()])
		self.assertEqual(list(json.loads(self.hashes.read_bytes())), [str(self.questions)])

	def test_sealed_move_preserves_attribution(self):
		"""Verify project reassignment survives history sealing and subsequent assessment and completion."""
		ledger = self.ledger
		self.assertEqual(ledger.t_load()[1:], ([], []))
		self.assertFalse(self.path.exists())
		ledger.t_add("Count", "Totals")
		ledger.t_status(1, "active")
		ledger.project_cmd("t-project", ["1", "extra"])
		with patch.object(self.revisions, "SEGMENT_BYTES", 1):
			self.quality.record_task_outcome(str(self.root), 1, quality=4)
		ledger.t_done(1, "Complete")
		self.assertEqual(ledger.project_ids(ledger.ledger_events())[("t", "1")], "extra")
		self.assertEqual([(r["op"], r["project"]) for r in self.revisions.history(self.path)],
		                 [("add", "home"), ("status", "home"), ("set", "extra"), ("assessment", "extra"), ("done", "extra")])

	def test_unconverted_tasks_survive_assessment_and_view_refresh(self):
		"""Verify assessment and view refresh reject unconverted tasks without modifying their source."""
		before = b"# Tasks\n\n## Open\n\n### T9 | Totals\n\n## Done\n"
		self.tasks.write_bytes(before)
		with self.assertRaises(self.error):
			self.quality.record_task_outcome(str(self.root), 9, quality=4)
		with self.assertRaises(self.error):
			self.ledger.write_view("t")
		self.assertFalse(self.path.exists())
		self.assertEqual(self.tasks.read_bytes(), before)

	def test_superseding_options_without_default(self):
		"""Verify supersession records the new question and warns when its default is missing."""
		self.ledger.q_add("Include tax?", title="Tax")
		with redirect_stderr(StringIO()) as warnings:
			self.ledger.q_add("Tax?\n(a) Include\n(b) Exclude", title="Tax", supersedes=1)
		self.assertIn("Q2 has options", warnings.getvalue())
		first, second = self.revisions.history(self.path)
		self.assertEqual(first["n"], 1)
		self.assertIn("Q2", second["put"])
		self.assertEqual(second["put"]["Q1/2"]["by"], 2)


if __name__ == "__main__":
	unittest.main()

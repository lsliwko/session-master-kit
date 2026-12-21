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
		folder = self.root / self._testMethodName
		folder.mkdir()
		self.path = folder / "ledger.jsonl"
		self.tasks = folder / "tasks.md"
		self.questions = folder / "questions.md"
		self.hashes = folder / "ledger.jsonl.views.json"
		env = patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path), MASTER_TASKS_FILE=str(self.tasks),
		                 MASTER_QUESTIONS_FILE=str(self.questions))
		env.start()
		self.addCleanup(env.stop)
		output = redirect_stdout(StringIO())
		output.__enter__()
		self.addCleanup(output.__exit__, None, None, None)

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
		"""An implicit task refresh shares the question blocks used to resolve its waits."""
		from smk.ledger import replay, store, views
		self.ledger.q_add("Ready?")
		self.ledger.t_add("Check", "Check", after="Q1")
		self.ledger.chat_write("ask", text="Details?")
		read = store.ledger_events

		def locked_read():
			"""The shared snapshot must be fresh and taken inside the lock."""
			self.assertTrue(store._LEDGER_LOCK_HELD[0])
			return read()

		for request, order in [(("q",), "qt"), (("t", "q", "t"), "tq")]:
			with self._writes() as writes, patch.object(store, "ledger_events", side_effect=locked_read) as reads, \
			     patch.object(replay, "_replay", wraps=replay._replay) as passes, \
			     patch.object(store, "_with_ledger_lock", wraps=store._with_ledger_lock) as locks:
				views._write_views(request)
			locks.assert_called_once()
			reads.assert_called_once()
			self.assertEqual([call.args[0] for call in passes.call_args_list], list(order))
			self.assertIs(passes.call_args_list[0].args[1], passes.call_args_list[1].args[1])
			self.assertEqual(writes, [self.questions if k == "q" else self.tasks for k in order] + [self.hashes])
			self.assertIn("## From author", self.questions.read_text(encoding="utf-8"))
			self.assertIn("BLOCKED", self.tasks.read_text(encoding="utf-8"))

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
		self.assertEqual(restores.call_count, 2)  # before and after; publishing reuses the restore rechecked under the lock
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

	def test_dashboard_facts_are_shared_only_for_verified_inputs(self):
		"""Only the authenticated projection can skip replay. A writer still restores and publishes independently."""
		from smk.base import platform_compat
		from smk.ledger import fact_cache, records, store
		from smk.project import folders
		self.ledger.q_add("Ready?")
		cache = fact_cache.Cache(project=self.root)
		self.addCleanup(cache.close)
		with patch.object(fact_cache, "_ram_directory", return_value=self.root), fact_cache.using(cache):
			expected = store.ledger_events()
			path, secret = cache.descriptor()
			self.assertEqual(Path(path).parent.parent, self.root)
			self.assertTrue(Path(path).parent.name.startswith("smk-%s-ledger-" % folders.project_id(self.root)))
			with (Path(path).parent / "cache.lock").open("r+b") as guard:
				self.assertFalse(platform_compat.lock_try(guard))
			fact_cache.Cache((path, secret)).close()
			self.assertTrue(Path(path).is_file())
			with patch.object(records, "active", wraps=records.active) as project:
				self.assertEqual(store.ledger_events(), expected)
				with fact_cache.using(fact_cache.Cache((path, secret))):
					self.assertEqual(store._AnswerRead().events(), expected)
				project.assert_not_called()
				with fact_cache.using(fact_cache.Cache((path, secret + "ff"))):
					self.assertEqual(store._AnswerRead().events(), expected)
				project.assert_called_once()
			self.path.write_bytes(self.path.read_bytes().replace(b"Ready?", b"Later?"))
			with fact_cache.using(fact_cache.Cache((path, secret))):
				self.assertIn("Later?", str(store._AnswerRead().events()))
			self.assertIn("Later?", str(store.ledger_events()))
			with patch.object(self.ledger.M, "post"), fact_cache.using(fact_cache.Cache(cache.descriptor())):
				self.ledger.q_answer(1, "Yes", dashboard=True, revision=1)
			self.assertEqual(self.revisions.load(self.path).n, 2)
			self.assertIn("- Answer: Yes", self.questions.read_text(encoding="utf-8"))
			self.assertIn("Yes", str(store.ledger_events()))
		self.assertIsNone(fact_cache.current.get())
		cache.close()
		self.assertFalse(Path(path).parent.exists())

	def test_cache_unavailable_or_corrupt(self):
		"""RAM setup failure uses local storage. Broken or unavailable SQLite leaves ordinary reads intact."""
		from smk.ledger import fact_cache, store
		self.ledger.q_add("Ready?")
		expected = store.ledger_events()
		cache = fact_cache.Cache()
		self.addCleanup(cache.close)
		with patch.object(fact_cache, "_ram_directory", return_value=self.root / "missing"), fact_cache.using(cache):
			self.assertEqual(store.ledger_events(), expected)
			self.assertTrue(cache.path.is_file())
			cache.path.write_bytes(b"broken")
			self.assertEqual(store.ledger_events(), expected)
			with patch.object(fact_cache.sqlite3, "connect", side_effect=fact_cache.sqlite3.OperationalError("offline")):
				self.assertEqual(store.ledger_events(), expected)
				self.assertIsNone(cache.descriptor())

	def test_cache_read_transaction_does_not_displace_ram_file(self):
		"""A reader blocking publication leaves the existing cache usable on retry."""
		from contextlib import closing
		from smk.ledger import fact_cache, store
		self.ledger.q_add("Ready?")
		cache = fact_cache.Cache()
		self.addCleanup(cache.close)
		with patch.object(fact_cache, "_ram_directory", return_value=self.root), fact_cache.using(cache):
			store.ledger_events()
			original = cache.path
			with closing(fact_cache.sqlite3.connect(original)) as db:
				db.execute("BEGIN")
				db.execute("SELECT * FROM facts").fetchone()
				self.path.write_bytes(self.path.read_bytes().replace(b"Ready?", b"Later?"))
				self.assertIn("Later?", str(store.ledger_events()))
				self.assertEqual(cache.path, original)
			self.assertIn("Later?", str(store.ledger_events()))
			self.assertEqual(cache.path, original)

	def test_cache_skips_snapshot_recovery(self):
		"""The same active tail cannot hide a changed snapshot or damaged sealed history."""
		from smk.ledger import fact_cache, records, store
		self.ledger.q_add("Before")
		with patch.object(self.revisions, "SEGMENT_BYTES", 1):
			self.ledger.q_add("After")
		part, = self.path.parent.glob("*.history/*.jsonl")
		cache = fact_cache.Cache()
		self.addCleanup(cache.close)
		with patch.object(fact_cache, "_ram_directory", return_value=self.root), fact_cache.using(cache):
			expected = store.ledger_events()
			part.with_suffix(".snapshot").write_bytes(b"invalid")
			with patch.object(records, "active", wraps=records.active) as project:
				self.assertEqual(store.ledger_events(), expected)
				self.assertEqual(store.ledger_events(), expected)
				self.assertEqual(project.call_count, 2)
			part.write_bytes(b"invalid")
			with self.assertRaisesRegex(self.error, "Damaged ledger history"):
				store.ledger_events()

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
			self.assertEqual(Path(str(path) + ".hand-edit.bak").read_bytes(), b"# Custom\r\n\r\n## Open\r\nEdited\r\n")

	def test_import_reports_before_second_failure(self):
		"""Keep the first file's comparison and backup even if the second write fails."""
		for path in (self.questions, self.tasks):
			path.write_bytes(b"# Custom\r\n\r\n## Open\r\n")
		with self._writes([self.tasks]) as writes, redirect_stderr(StringIO()) as warnings, self.assertRaisesRegex(OSError, "tasks.md"):
			self.ledger.ledger_import()
		self.assertEqual(writes, [self.questions, self.tasks, self.hashes])
		self.assertIn("questions.md differs", warnings.getvalue())
		self.assertEqual(Path(str(self.questions) + ".pre-ledger.bak").read_bytes(), self.tasks.read_bytes())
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

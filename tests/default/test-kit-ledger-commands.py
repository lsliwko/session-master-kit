#!/usr/bin/env python3
"""Checked commands with private project state, real ledger locking and no services."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))


class Commands(unittest.TestCase):
	"""Exercise revision-backed ledger commands and their history."""
	@classmethod
	def setUpClass(cls):
		"""Configure an isolated ledger and load the command and revision modules."""
		scratch = tempfile.TemporaryDirectory()
		cls.addClassCleanup(scratch.cleanup)
		cls.path = Path(scratch.name) / "ledger.jsonl"
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=scratch.name, SESSION_MASTER_DIR=scratch.name,
		                 MASTER_LEDGER_FILE=str(cls.path), MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1",
		                 MASTER_TASKS_FILE=str(cls.path.with_suffix(".tasks")), MASTER_QUESTIONS_FILE=str(cls.path.with_suffix(".questions")))
		env.start()
		cls.addClassCleanup(env.stop)
		import master
		cls.master = master
		cls.ledger = master._submod("ledger")
		from smk.ledger import revisions
		cls.store = revisions

	def setUp(self):
		"""Reset the ledger and mock valid master ownership for each case."""
		from smk.ledger import store
		self.path.write_bytes(b"")
		(Path(self.master.STATE) / "author-shown.json").unlink(missing_ok=True)	# the question numbers start again
		Path(store._database_for(self.path)).unlink(missing_ok=True)	# accept the emptied file
		output = redirect_stdout(StringIO())
		output.__enter__()
		self.addCleanup(output.__exit__, None, None, None)
		for name, value in dict(read_lock={"name": "primary", "pid": 3}, session_pid=3, owner_state="alive", master_blocks=None,
		                        current_fence_token=7, post=None).items():
			mock = patch.object(self.master, name, return_value=value)
			mock.start()
			self.addCleanup(mock.stop)

	def test_mixed_prompt_versions(self):
		"""A choice survives the wire exactly and an unsupported value stops the next write."""
		old = self.store.encode(dict(v=2, n=1, by="test", project="home", op="reserve", ts="2026-01-01", put={"next/Q": 2}))
		self.path.write_bytes(old)
		text = "Keep (both); [west]\n- Open"
		self.ledger.q_add("Which?", proposed_answers=[dict(id="a", text=text)], default="a")
		self.ledger.q_answer(2, text, prompt="Q2/1@2", chosen="a")
		before = self.path.read_bytes()
		self.assertTrue(before.startswith(old))
		self.assertEqual(self.store.replay(before.splitlines()).values["Q2/2"]["text"], text)
		bad = json.loads(before.splitlines()[-1])
		bad["n"], bad["put"]["Q2/2"]["schema"] = 4, 2
		with self.assertRaisesRegex(self.master.KitError, "schema"):
			self.store.publish(self.path, bad)
		self.assertEqual(self.path.read_bytes(), before)

	def test_options_warn_only_after_question_number_is_assigned(self):
		"""Verify missing-default warnings identify the newly assigned question number."""
		options = "Round totals?\n(a) Yes\n(b) No"
		with redirect_stderr(StringIO()) as warnings:
			self.assertEqual(self.ledger.q_add(options, default="a"), 1)
			self.assertEqual(warnings.getvalue(), "")
			self.assertEqual(self.ledger.q_add(options), 2)
		self.assertIn("WARNING: Q2 has options a/b but no --default", warnings.getvalue())
		self.assertEqual(len(warnings.getvalue().splitlines()), 1)
		first, second = map(json.loads, self.path.read_bytes().splitlines())
		self.assertIn("Q1", first["put"])
		self.assertIn("Q2/1", second["put"])
		self.assertEqual(second["n"], 2)

	def test_edit_answer_reopen_and_handle(self):
		"""Verify question edits, answers, handling and reopening preserve turn history and waits."""
		l = self.ledger
		l.t_add("Export totals", "Report")
		l.q_add("Include totals?", title="Totals", question_block={"kind": "t", "id": 1, "event": "block"})
		self.assertEqual(self.store.load(self.path).values["T1"]["after"], ["Q1"])
		l.q_edit(1, text="Include tax?")
		with self.assertRaises(self.master.KitError):
			l.q_answer(1, "Yes", dashboard=True, revision=1)
		l.q_answer(1, "Yes", dashboard=True, revision=2)
		l.item_show("q", 1)	# the answer of the page is read before its receipt
		l.q_handled([1])
		l.item_reopen("q", 1, text="Use whole numbers?")
		self.assertIn("waits for Q1", l.t_load()[1][0])
		l.q_answer(1, "No", dashboard=True, revision=4)
		state = self.store.load(self.path)
		self.assertEqual(state.n, 7)
		self.assertEqual(state.values["Q1/2"]["prompt"], "Q1/1@3")
		self.assertIn("Q1/2/handled", state.values)
		self.assertNotIn("Q1/4/handled", state.values)
		self.assertEqual(l.unhandled_answers()[0]["text"], "No")
		self.assertNotIn("waits for Q1", l.t_load()[1][0])
		self.assertEqual([json.loads(line)["n"] for line in self.path.read_bytes().splitlines()], list(range(1, 8)))
		with redirect_stdout(StringIO()) as out:
			l.item_history("q", 1)
		self.assertIn("Include totals?", out.getvalue())
		self.assertIn("Q1 edit ", out.getvalue())
		self.assertIn("Include tax?", out.getvalue())

	def test_charges_and_late_measurement(self):
		"""Verify repeated and delayed usage reports produce a single correctly split charge."""
		l = self.ledger
		for name in ("first", "second", "third"):
			l.t_add("Work", name)
		l.task_tokens_add([1, 2, 3], 101, agent="fixture", run_id="r7")
		l.task_tokens_add([1, 2, 3], 101, agent="fixture", run_id="r7", seconds=8)
		l.task_tokens_add([1, 2, 3], 101, agent="fixture", run_id="r7", seconds=8)
		state = self.store.load(self.path)
		self.assertEqual(state.n, 5)
		self.assertEqual(state.values["R:r7/usage"]["tokens"], 101)
		totals = l.task_token_summary(l.ledger_events())
		self.assertEqual([(totals[n]["tokens"], totals[n]["seconds"]) for n in (1, 2, 3)], [(35, 4), (33, 2), (33, 2)])

	def test_supersession_releases_wait_in_one_revision(self):
		"""A superseded question keeps its task waiting until the replacement is answered."""
		l = self.ledger
		l.t_add("Report", "Totals")
		l.q_add("First?", title="First", question_block={"kind": "t", "id": 1, "event": "block"})
		l.q_add("Replacement?", title="Second", supersedes=1)
		last = list(self.store.history(self.path))[-1]
		self.assertEqual(last["n"], 3)
		self.assertEqual(last["put"]["Q1/2"]["by"], 2)
		self.assertIn("Q2/1", last["put"])
		self.assertFalse(any(k.startswith("T1/wait_release/") for k in last["put"]))
		self.assertIn("waits for Q1", l.t_load()[1][0])
		l.q_answer(2, "yes")
		self.assertNotIn("waits for Q1", l.t_load()[1][0])

	def test_project_transitions_are_single_commands(self):
		"""Verify project pause, resume and release each commit a single revision."""
		l = self.ledger
		for title in ("First", "Second", "Later"):
			l.t_add("Work", title, project="Group")
		l.t_pause_project("Group", "waiting")
		l.t_pause_project("Group", resume=True)
		self.assertEqual(self.store.load(self.path).n, 5)
		l.t_prerelease(1)
		l.t_prerelease(2)
		l.t_postrelease(3)
		with patch.object(self.master, "plugin_report"):
			self.assertEqual(l.t_release("Group", dry_run=True), [1, 2])
			self.assertEqual(self.store.load(self.path).n, 8)
			l.t_release("Group", "ready")
		last = list(self.store.history(self.path))[-1]
		self.assertEqual(last["n"], 9)
		for ref in ("T1", "T2"):
			release, = [v for k, v in last["put"].items() if k.startswith(ref + "/release/")]
			self.assertEqual(release["completion"], last["put"][ref]["completion"])
		self.assertEqual(last["put"]["T3"]["stage"], "open")

	def test_assessment_belongs_to_one_completion(self):
		"""Verify task quality is recorded against the corresponding completion."""
		l = self.ledger
		l.t_add("Export totals", "Report")
		l.t_done(1, "Complete", quality=4)
		state = self.store.load(self.path)
		key = state.values["T1"]["completion"]
		self.assertEqual(state.n, 2)
		self.assertEqual(state.values["T1/assessment/2"]["completion"], key)
		self.assertEqual(state.values["T1/assessment/2"]["quality"], 4)

	def test_archive_keeps_history_and_numbers(self):
		"""Verify archiving handled questions preserves history and monotonic numbering."""
		l = self.ledger
		l.q_add("First?", title="First")
		l.q_answer(1, "Yes")
		archiver = self.master._submod("archiver")
		self.assertEqual(archiver._archive_ledger(None)["archived_items"], 0)
		l.q_handled([1])
		self.assertEqual(archiver._archive_ledger(None)["archived_items"], 0)	# answered, not closed: it stays
		l.q_answer(1, "Finished", track=False, closure="master")
		self.assertEqual(archiver._archive_ledger(None)["archived_items"], 1)
		l.q_add("Second?", title="Second")
		self.assertIn(1, l.archived_questions({1}))
		self.assertIn("Q2", self.store.load(self.path).values)
		self.assertEqual([r["op"] for r in self.store.history(self.path)], ["add", "answer", "handled", "close", "archive", "add"])


if __name__ == "__main__":
	unittest.main()

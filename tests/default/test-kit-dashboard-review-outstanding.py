"""Review readiness: outstanding work on review rows, the ready count and the approve-close outcome. Synthetic rows, no server, no ledger."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client


def row(tid, **extra):
	"""Return a synthetic review row with the fields the panel reads."""
	return dict(dict(id=tid, state="review", linked_questions=[], waiting_questions=[], live_workers=[], paused=False, waits_for=""), **extra)


class ReviewOutstanding(unittest.TestCase):
	"""Outstanding work is listed, counted out of the ready number and never blocks a deliberate close."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture environment so the dashboard modules import like in the other dashboard tests."""
		F.build()
		os.environ.update(F.ENV)
		Client(F.KIT)
		global actions_tasks, api_actions, api_core, api_panels, api_reads
		from smk.dashboard import actions_tasks, api_actions, api_core, api_panels, api_reads

	def test_outstanding_work_texts(self):
		"""Open and awaited questions, workers, a pause and a wait are listed; answered questions and verification are not."""
		self.assertEqual(api_panels._outstanding_work(row(1)), [])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"id": 4, "state": "answered"}])), [])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"id": 7, "state": "open"}, {"id": 4, "state": "answered"}])), ["open question Q7"])
		self.assertEqual(api_panels._outstanding_work(row(1, waiting_questions=[9])), ["open question Q9"])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"id": 9, "state": "open"}], waiting_questions=[9])), ["open question Q9"])
		self.assertEqual(api_panels._outstanding_work(row(1, live_workers=[{"agent": "a1"}, {"agent": "a2"}])), ["worker still registered (a1, a2)"])
		self.assertEqual(api_panels._outstanding_work(row(1, paused=True)), ["paused in ledger"])
		self.assertEqual(api_panels._outstanding_work(row(1, waits_for="Q3")), ["waits for Q3"])
		self.assertEqual(api_panels._outstanding_work(row(1, verification="Not verified yet", last_verified=None)), [])

	def test_missing_or_malformed_data_is_not_an_error(self):
		"""A row without the keys, with None values or with malformed entries lists nothing and never raises."""
		self.assertEqual(api_panels._outstanding_work({"id": 1, "state": "review"}), [])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=None, waiting_questions=None, live_workers=None)), [])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=["x", None], waiting_questions=["9", None], live_workers=["w", None])), [])
		self.assertEqual(api_panels._outstanding_work(row(1, live_workers=[{"run_id": "r"}])), ["worker still registered (worker)"])

	def test_question_ids_and_worker_names_are_normalised(self):
		"""A missing question id is skipped (no sort error, no "QNone"), a non-string agent is joined, an answered question beats a stale waiting entry."""
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"state": "open"}])), [])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"state": "open"}, {"id": 3, "state": "open"}])), ["open question Q3"])
		self.assertEqual(api_panels._outstanding_work(row(1, live_workers=[{"agent": 7}, {"agent": "a"}])), ["worker still registered (7, a)"])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"id": 5, "state": "answered"}], waiting_questions=[5])), [])
		self.assertEqual(api_panels._outstanding_work(row(1, linked_questions=[{"id": 5, "state": "answered"}], waiting_questions=[5, 6])), ["open question Q6"])

	def test_ready_count_excludes_outstanding(self):
		"""in_review counts every review row; ready_to_merge only rows without outstanding work; approve-close stays offered."""
		snap = dict(tasks_detail=[row(1), row(2, linked_questions=[{"id": 5, "state": "open"}]), row(3, live_workers=[{"agent": "a"}]),
		                          row(4, paused=True), row(5, state="in_progress", live_workers=[{"agent": "a"}])])
		with patch.object(api_panels, "_task_list_item", side_effect=lambda t, done_at=None: dict(t)), patch.object(api_panels, "_done_epochs", return_value={}):
			panel = api_panels._panel_tasks(snap, {})
		self.assertEqual((panel["in_review"], panel["ready_to_merge"]), (4, 1))
		by_id = {t["id"]: t for t in panel["open"]}
		self.assertEqual(by_id[1]["outstanding"], [])
		self.assertEqual(by_id[2]["outstanding"], ["open question Q5"])
		self.assertEqual(by_id[5]["outstanding"], [])	# only review rows carry the list
		for tid in (1, 2, 3):
			self.assertIn("approve-close", by_id[tid]["actions"], tid)

	def approve(self, task, close=(True, "T1 closed (done).")):
		"""Return the API reply of approve-close on TASK with the ledger writer replaced by CLOSE."""
		with patch.object(api_reads, "_find_task", return_value=(task, True)), patch.object(api_core, "_live_snapshot", return_value={}), \
				patch.object(actions_tasks, "_close_task", return_value=close) as closer:
			status, data = api_actions.post_task_action({}, {}, task["id"], "approve-close")
		closer.assert_called_once_with(task["id"], outcome="done", result="Approved from dashboard")
		return status, data

	def test_approve_clean_row(self):
		"""A clean review row closes with the plain message and an empty outstanding list."""
		status, data = self.approve(row(1))
		self.assertEqual((status, data["message"], data["outstanding"]), (200, "T1 closed (done).", []))

	def test_approve_with_outstanding_still_closes_and_says_so(self):
		"""A deliberate approval is not blocked; the reply names what was left open."""
		status, data = self.approve(row(1, linked_questions=[{"id": 5, "state": "open"}], live_workers=[{"agent": "a"}]))
		self.assertEqual(status, 200)
		self.assertEqual(data["outstanding"], ["open question Q5", "worker still registered (a)"])
		self.assertIn("T1 closed (done).", data["message"])
		self.assertIn("Closed with outstanding work: open question Q5; worker still registered (a).", data["message"])

	def test_failed_close_is_an_error(self):
		"""A failed ledger write is reported as an error, with no outstanding text."""
		with self.assertRaises(api_core.ApiError) as ctx:
			self.approve(row(1, linked_questions=[{"id": 5, "state": "open"}]), close=(False, "denied"))
		self.assertEqual((ctx.exception.status, ctx.exception.message), (422, "denied"))

	def test_paused_review_row_is_rejected_before_close(self):
		"""A paused review row has no approve-close action: 409 and the ledger writer is never reached."""
		task = row(1, paused=True)
		with patch.object(api_reads, "_find_task", return_value=(task, True)), patch.object(api_core, "_live_snapshot", return_value={}), \
				patch.object(actions_tasks, "_close_task") as closer:
			with self.assertRaises(api_core.ApiError) as ctx:
				api_actions.post_task_action({}, {}, 1, "approve-close")
		self.assertEqual(ctx.exception.status, 409)
		closer.assert_not_called()

	def test_approval_with_a_body_is_still_rejected(self):
		"""No new input is accepted: a body on approve-close stays a 400 and nothing is closed."""
		task = row(1)
		with patch.object(api_reads, "_find_task", return_value=(task, True)), patch.object(api_core, "_live_snapshot", return_value={}), \
				patch.object(actions_tasks, "_close_task") as closer:
			with self.assertRaises(api_core.ApiError) as ctx:
				api_actions.post_task_action({}, {"confirm": True}, 1, "approve-close")
		self.assertEqual(ctx.exception.status, 400)
		closer.assert_not_called()

	def test_close_reports_undelivered_notice(self):
		"""A closed task whose master notice failed says so; a delivered notice leaves the message unchanged."""
		fake = SimpleNamespace(KIT_DIR="kit", M=SimpleNamespace(PROJECT="."), PC=SimpleNamespace(text_kwargs=lambda: {}, subprocess_error=str))
		with patch.object(actions_tasks, "shared", fake), patch.object(actions_tasks.actions_core, "_master_env", return_value=({}, None)), \
				patch.object(actions_tasks.actions_core, "_post_project", return_value=[]):
			for post, tail in ((SimpleNamespace(returncode=0), ""), (SimpleNamespace(returncode=1), " The master inbox notice was not delivered."), (OSError("x"), " The master inbox notice was not delivered.")):
				with patch.object(actions_tasks.subprocess, "run", side_effect=[SimpleNamespace(returncode=0, stdout="", stderr=""), post]):
					self.assertEqual(actions_tasks._close_task(2), (True, "T2 closed (done)." + tail))

	def test_failed_ledger_close_does_not_post_a_notice(self):
		"""A non-zero t-done exit stops before the master notice, so no half-written close is announced."""
		fake = SimpleNamespace(KIT_DIR="kit", M=SimpleNamespace(PROJECT="."), PC=SimpleNamespace(text_kwargs=lambda: {}, subprocess_error=str))
		with patch.object(actions_tasks, "shared", fake), patch.object(actions_tasks.actions_core, "_master_env", return_value=({}, None)):
			with patch.object(actions_tasks.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="locked")) as run:
				self.assertEqual(actions_tasks._close_task(2), (False, "locked"))
		self.assertEqual(run.call_count, 1)

	def test_task_detail_carries_outstanding_for_the_modal(self):
		"""The task detail used by the modal passes the same outstanding list as the row, and only for open review tasks."""
		snapshot = dict(tasks_detail=[row(1, linked_questions=[{"id": 5, "state": "open"}]), row(2, state="in_progress", waiting_questions=[5])])
		with patch.object(api_core, "_live_snapshot", return_value=snapshot):
			panel = api_panels._panel_tasks(snapshot, {})["open"]
			self.assertEqual(api_reads.get_task({}, {}, 1)["outstanding"], panel[0]["outstanding"])
			self.assertEqual(panel[0]["outstanding"], ["open question Q5"])
			self.assertEqual(api_reads.get_task({}, {}, 2)["outstanding"], [])


class ReviewOutstandingPage(unittest.TestCase):
	"""The page shows the outstanding reasons beside each approve-close button, as bound text, with no extra step."""

	@classmethod
	def setUpClass(cls):
		"""Read the v2 page source."""
		root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
		with open(os.path.join(root, "session-master-kit", "assets", "v2", "index.html"), encoding="utf-8") as f:
			cls.page = f.read()

	def buttons(self):
		"""Return the page lines that hold an approve-close button."""
		return [line for line in self.page.splitlines() if "taskAction(" in line and "'approve-close')\"" in line and "Approve &amp; Close" in line]

	def test_every_approve_button_is_preceded_by_its_reasons(self):
		"""Both the task row and the task modal open the button group with the reasons, gated like the button;
		only buttons stand between the reasons and Approve & Close."""
		lines = self.page.splitlines()
		buttons = self.buttons()
		found = [i for i, line in enumerate(lines) if line in buttons]
		self.assertEqual(len(found), 2)
		for i, subject in zip(found, ("t", "modal.task")):
			start = next(j for j in range(i - 1, -1, -1) if "data-outstanding=" in lines[j] or "btn-list" in lines[j])
			self.assertIn("btn-list", lines[start - 1])
			self.assertTrue(all(line.lstrip().startswith("<button") for line in lines[start + 1:i]), lines[start + 1:i])
			reasons = lines[start]
			self.assertIn("data-outstanding=", reasons)
			self.assertIn("can(%s,'approve-close')" % subject, reasons)
			self.assertIn("x-text=\"'Outstanding: ' + (%s.outstanding || []).join('; ')\"" % subject, reasons)
			self.assertIn("(%s.outstanding || []).length" % subject, reasons)

	def test_reasons_use_safe_text_binding_and_add_no_action(self):
		"""The reasons are x-text only (never x-html) and carry no click handler; the button action is unchanged."""
		for line in self.page.splitlines():
			if "data-outstanding=" in line:
				self.assertNotIn("x-html", line)
				self.assertNotIn("@click", line)
		for line in self.buttons():
			self.assertEqual(line.count("taskAction("), 1)
			self.assertNotIn("confirm", line.lower())


if __name__ == "__main__":
	unittest.main()

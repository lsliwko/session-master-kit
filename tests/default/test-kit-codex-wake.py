"""Offline checks for the task loop's Codex queue and delivery observations."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

base = tkit.load_path("wake_loop_base", Path(__file__).with_name("test-task-loop-check.py"))
base.setUpModule()
tp = base.tp


class Wake(unittest.TestCase):
	"""Exercise the registered listener with a private rollout and a recording command runner."""

	run_in = base.LoopPush.run_in
	run_clock = base.Hardening.run_clock

	def setUp(self):
		"""Create a verified loop, two notices, and an idle master thread."""
		base.LoopPush.setUp(self)
		self.thread = "01234567-89ab-cdef-0123-456789abcdef"
		self.owner.update(name="lead", thread_id=self.thread)
		self.rec = dict(pid=os.getpid(), lstart="start", fence_token=4)
		self.pid = self.root / "task-loop.pid.json"
		self.pid.write_text(json.dumps(self.rec))
		self.lease = self.root / "task-loop.lease"
		self.lease.write_text(json.dumps(dict(self.rec, token="mine")))
		self.path = self.root / tp.WAKE_FILE
		self.posts = [dict(inbox_id=i, fence=4, text="private notice", **{"from": sender})
		              for i, sender in enumerate(("task-loop", "dashboard"), 1)]
		self.cursor = 0
		self.master.read_inbox = lambda locked=False: (self.posts, self.cursor)
		self.rollout = self.root / ("rollout-" + self.thread + ".jsonl")
		self.turn()
		env = patch.dict(os.environ, CODEX_TRANSCRIPTS_DIR=str(self.root))
		env.start()
		self.addCleanup(env.stop)
		self.api.run.return_value = {"ok": True, "timed_out": False}

	def turn(self, kind="task_complete", turn="first", **fields):
		"""Write one session header and a final event."""
		meta = {"id": self.thread, "cwd": str(self.root)}
		meta.update(fields)
		self.rollout.write_text(json.dumps(dict(type="session_meta", payload=meta)) + "\n" +
		                        json.dumps(dict(type="event_msg", payload=dict(type=kind, turn_id=turn))) + "\n")

	def tick(self, now=1000, quota=True):
		"""Dispatch one tick with an offline quota decision."""
		with patch.object(tp, "_loop_quota", return_value=quota):
			self.run_in(self.hooks["loop_tick"], {"now": now})

	def test_separate_receipt_turn_and_ack(self):
		"""A queue receipt, another turn and handling every post are independent events."""
		self.posts[1]["to"] = "lead"
		self.tick()
		self.api.run.assert_called_once_with(["codex", "queue", "--thread", self.thread, "--message", tp.WAKE_MESSAGE], timeout=8)
		self.assertNotIn("private notice", str(self.api.run.call_args) + self.path.read_text())
		first = json.loads(self.path.read_text())
		self.assertEqual((first["posts"], first["queue"], first["receipt_at"]), ([1, 2], "accepted", 1000))
		self.assertNotIn("next_turn", first)
		self.assertNotIn("acknowledged_at", first)
		self.turn("task_started", "second")
		self.posts[1]["handled"] = True
		self.tick(1010)
		second = json.loads(self.path.read_text())
		self.assertEqual((second["next_turn"], second["observed_at"]), ("second", 1010))
		self.assertNotIn("acknowledged_at", second)
		self.cursor = 1
		self.tick(1020)
		self.assertEqual(json.loads(self.path.read_text())["acknowledged_at"], 1020)
		self.assertIn("queue accepted, next turn observed, inbox acknowledged", self.run_in(self.cmds["task-loop"], ["status"])[1])
		self.api.run.assert_called_once()

	def test_no_queue_for_a_host_that_wakes_itself(self):
		"""Only a host whose wake is a queue gets one."""
		self.owner["provider"] = "claude"
		self.tick()
		self.api.run.assert_not_called()

	def test_archived_ack_and_missing_inbox(self):
		"""A missing file proves nothing, while a durable archive offset covers the batch."""
		self.tick()
		self.posts.clear()
		self.tick(1010)
		self.assertNotIn("acknowledged_at", json.loads(self.path.read_text()))
		(self.root / "inbox.jsonl.offset").write_text("2")
		self.rollout.unlink()
		self.tick(1020)
		record = json.loads(self.path.read_text())
		self.assertEqual(record["acknowledged_at"], 1020)
		self.assertNotIn("next_turn", record)

	def test_stall_warns_once_without_retry(self):
		"""Repeated ticks and new notices cannot start a wake loop."""
		self.tick()
		self.tick(1299)
		self.assertFalse(json.loads(self.path.read_text())["stalled"])
		self.tick(1300)
		self.tick(1800)
		self.assertEqual(sum("stalled" in str(c) for c in self.api.log.call_args_list), 1)
		self.assertIn("warning: stalled", self.run_in(self.cmds["task-loop"], ["status"])[1])
		self.posts.append(dict(self.posts[0], inbox_id=3))
		self.turn(turn="second")
		self.tick(1900)
		self.api.run.assert_called_once()
		self.cursor = 2
		self.tick(1910)
		self.assertEqual(self.api.run.call_count, 2)
		self.assertEqual(json.loads(self.path.read_text())["posts"], [3])

	def test_new_posts_need_new_turn_and_cooldown(self):
		"""Require a new completed turn, new posts and the two-minute gap."""
		self.tick()
		self.cursor = 2
		self.posts.append(dict(self.posts[1], inbox_id=3))
		self.turn(turn="second")
		self.tick(1119)
		self.turn()
		self.tick(1120)
		self.api.run.assert_called_once()
		self.turn(turn="second")
		self.tick(1121)
		self.assertEqual(self.api.run.call_count, 2)

	def test_uncertain_or_failed_attempt(self):
		"""Never replay an unsuccessful command, even if its outcome is unknown."""
		for timed_out, expected in ((True, "uncertain"), (False, "failed")):
			self.api.run.return_value = dict(ok=False, timed_out=timed_out)
			self.tick()
			self.tick(1600)
			wake = json.loads(self.path.read_text())
			self.assertEqual(wake["queue"], expected)
			self.assertNotIn("receipt_at", wake)
			self.api.run.assert_called_once()
			self.api.run.reset_mock()
			self.path.unlink()

	def test_interrupted_submission(self):
		"""A restart after a lost response sees the durable reservation."""
		self.api.run.side_effect = OSError("interrupted")
		with self.assertRaises(OSError):
			self.tick()
		self.tick(1500)
		self.api.run.assert_called_once()
		self.assertEqual(json.loads(self.path.read_text())["queue"], "uncertain")

	def test_unverified_or_busy_rollout(self):
		"""Refuse other projects, other threads, missing data, interruptions and active turns."""
		for fields in (dict(id="other"), dict(cwd="other"), dict(turn=""), dict(kind="task_started"),
		               dict(kind="turn_aborted"), dict(kind="agent_message")):
			self.turn(**fields)
			self.tick()
		self.turn()
		with self.rollout.open("a") as out:
			out.write("{")
		self.tick()
		self.rollout.unlink()
		self.tick()
		self.api.run.assert_not_called()

	def test_notice_filters(self):
		"""Only unread, matching, correctly addressed posts from the two senders qualify."""
		self.posts = [dict(self.posts[0], **fields) for fields in
		              ({"from": "agent"}, {"to": "peer"}, {"handled": True}, {"fence": 3}, {"fence": None})]
		self.tick()
		self.api.run.assert_not_called()

	def test_owner_loop_and_provider_gates(self):
		"""Reject stale claims, dead owners, inactive loops and disabled providers."""
		for changes in (dict(provider="claude"), dict(thread_id="wrong"), dict(fence_token=5), dict(lstart=""), dict(pid=0)):
			with patch.dict(self.owner, changes):
				self.tick()
		for state in ("unknown", "dead"):
			with patch.object(self.master, "owner_state", side_effect=["alive", state]):
				self.tick()
		with patch.object(self.master.P, "context_limits", return_value={"task_loop_enabled": False}):
			self.tick()
		self.tick(quota=False)
		for changes in (dict(pid=os.getpid() + 1), dict(fence_token=5), dict(lstart="other")):
			self.pid.write_text(json.dumps(dict(self.rec, **changes)))
			self.tick()
		self.pid.write_text(json.dumps(self.rec))
		self.lease.unlink()
		self.tick()
		self.api.run.assert_not_called()

	def test_pause_stop_and_damaged_state(self):
		"""Treat corrupt markers conservatively and respect a session pause or global stop."""
		pause = self.root / tp.PAUSE_FILE
		session = {k: self.owner[k] for k in tp.PAUSE_KEYS}
		for text in ("{", '{"stopped":true}', json.dumps(session)):
			pause.write_text(text)
			self.tick()
		pause.write_text(json.dumps(dict(session, fence_token=3)))
		for text in ("{", "{}"):
			self.path.write_text(text)
			self.tick()
		self.api.run.assert_not_called()
		self.path.unlink()
		self.tick()
		self.api.run.assert_called_once()

	def test_changes_during_delivery_check(self):
		"""Revalidate ownership, inbox and completion at the point of dispatch."""
		with patch.object(self.master, "read_lock", side_effect=[self.owner, dict(self.owner, pid=99)]):
			self.tick()
		with patch.object(self.master, "read_inbox", side_effect=[(self.posts, 0), (self.posts, 2)]):
			self.tick()
		with patch.object(self.master.P.get_provider("gpt"), "transcript_turn", side_effect=[("first", True), ("second", False)]):
			self.tick()
		self.api.run.assert_not_called()
		self.assertFalse(self.path.exists())

	def test_round_combines_fresh_push_with_dashboard_notice(self):
		"""The maintenance event sees the ordinary post written earlier in this round."""
		def read(locked=False):
			"""Number the dashboard notice and posts from the temporary inbox."""
			rows = [self.posts[1]] + base.Hardening.inbox(self)
			return [dict(row, inbox_id=i) for i, row in enumerate(rows, 1)], 0

		self.master.read_inbox = read
		maintenance = Mock()
		maintenance.loop_step.side_effect = lambda: self.hooks["loop_tick"]({"now": 1000})
		self.master._submod = lambda name: maintenance if name == "maintenance" else Mock()
		with patch.object(tp, "_loop_snapshot", return_value=(None, ["task loop: pending"])):
			self.run_clock(["run"], until=1030)
		maintenance.loop_step.assert_called_once()
		self.api.run.assert_called_once()
		self.assertEqual(json.loads(self.path.read_text())["posts"], [1, 2])

	def test_new_fence_ignores_previous_delivery(self):
		"""An unacknowledged batch belongs only to its original claim."""
		self.tick()
		self.owner["fence_token"] = 5
		self.pid.write_text(json.dumps(dict(self.rec, fence_token=5)))
		self.tick(1400)
		self.api.run.assert_called_once()
		self.assertNotIn("Codex wake", self.run_in(self.cmds["task-loop"], ["status"])[1])
		self.posts.append(dict(self.posts[1], inbox_id=3, fence=5))
		self.turn(turn="second")
		self.tick(1410)
		self.assertEqual(self.api.run.call_count, 2)
		self.assertEqual(json.loads(self.path.read_text())["posts"], [3])

	def test_post_during_handover(self):
		"""A superseded round cannot post a push under its successor's fence."""
		def takeover(*args, **kwargs):
			"""Change ownership between the loop's initial check and its post."""
			self.master.read_lock.return_value = dict(self.owner, fence_token=5)
			self.master.current_fence_token = lambda: 5
			return None, ["task loop: pending"]

		with patch.object(tp, "_loop_snapshot", side_effect=takeover) as snapshot:
			self.run_clock(["run"], until=1030)
		snapshot.assert_called_once()
		self.assertFalse(Path(self.master.INBOX).exists())
		self.assertFalse((self.root / tp.NOTIFIED_FILE).exists())


if __name__ == "__main__":
	unittest.main()

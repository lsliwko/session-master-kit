"""In-process message tests with real ledger, registry and inbox files, no host or server."""
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
sys.path.insert(0, str(ROOT / "session-master-kit"))


class Messages(unittest.TestCase):
	"""Fixed ownership and no provider processes. The guard and ledger locks are real."""

	@classmethod
	def setUpClass(cls):
		"""Keep the test project, session state and history outside the checkout."""
		temp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(temp.cleanup)
		os.environ.update(SESSION_MASTER_PROJECT_DIR=temp.name, SESSION_MASTER_DIR=temp.name, MASTER_NO_PLUGINS="1",
		                  MASTER_LEDGER_FILE=str(Path(temp.name) / "ledger.jsonl"), MASTER_NO_STATS="1")
		import master
		cls.master = master
		cls.messages = master._submod("agent_messages")
		cls.ledger = master._submod("ledger")

	def setUp(self):
		"""Give each case a fresh run and ledger."""
		Path(self.ledger.ledger_path()).write_bytes(b"")
		tkit.drop_ledger_database(self.ledger.ledger_path())	# accept the emptied file
		Path(self.master.INBOX).write_bytes(b"")
		Path(self.master.INBOX + ".top").unlink(missing_ok=True)
		self.entry = dict(kind="agent", agent="worker", run_id="a", agent_id="child", provider="claude")
		self.master.write_procs([self.entry])
		self.lock = {"name": "primary", "provider": "claude", "pid": 3}
		for key, value in dict(read_lock=lambda: self.lock, live_lock=lambda **kw: self.lock, session_pid=lambda: 3,
		                       owner_state=lambda lock: "alive" if lock else "none", master_blocks=lambda *a, **kw: None).items():
			mock = patch.object(self.master, key, value)
			mock.start()
			self.addCleanup(mock.stop)

	def command(self, *args):
		"""Capture a command without starting a process."""
		with redirect_stdout(io.StringIO()) as out:
			self.messages.cli(list(args))
		return out.getvalue()

	def test_live(self):
		"""Only an explicit receipt changes the waiting state. Command hints contain no user data."""
		text = '<img onerror="x">\n$(echo hi) "quoted" \u2603'
		self.assertFalse(self.messages.detail("worker")["running"])
		self.assertTrue(self.messages.detail("worker")["can_send"])
		self.command("send", "worker", text)
		hint = self.master.read_inbox()[0][0]["text"]
		self.assertIn("agent-message forward 1", hint)
		self.assertIn("agent-message forwarded 1", hint)
		self.assertNotIn("echo hi", hint)
		self.assertEqual(self.messages.detail("worker")["tool"], "SendMessage")
		payload = json.loads(self.command("forward", "1").splitlines()[1])
		self.assertEqual(payload, {"tool": "SendMessage", "arguments": {"to": "child", "message": text}})
		self.assertEqual(self.messages.history()[1]["state"], "waiting")
		self.command("forwarded", "1")
		self.assertEqual(self.messages.history()[1]["state"], "forwarded")
		with self.assertRaises(self.master.KitError):
			self.command("failed", "1", "late")
		self.assertEqual(self.command("list"), "")

	def test_offline(self):
		"""Queued before claim and still recoverable after the shared cursor moves."""
		self.lock = None
		self.assertIn("offline", self.command("send", "worker", "One"))
		self.assertFalse(self.messages.detail("worker")["master_online"])
		with self.assertRaises(self.master.KitError):
			self.command("forward", "1")
		with self.assertRaises(self.master.KitError):
			self.command("forwarded", "1")
		self.lock = {"name": "other", "pid": 3}
		self.master.ack(1)
		self.assertTrue(any("agent-message list" in h for h in self.master.question_reminders({})))
		self.assertEqual(self.master.question_reminders({"agent_id": "child"}), [])
		self.command("failed", "1", "<host unavailable>")
		row = json.loads(self.command("list", "worker"))
		self.assertEqual((row["state"], row["reason"]), ("failed", "<host unavailable>"))

	def test_routes(self):
		"""A native path can receive input. A one-shot launch of the same provider cannot."""
		self.entry.update(provider="codex", what="agent_path=/root/helper")
		self.master.write_procs([self.entry])
		self.assertEqual(self.messages.detail("worker")["mode"], "live")
		self.command("send", "worker", "First")
		payload = json.loads(self.command("forward", "1").splitlines()[1])
		self.assertEqual(payload, {"tool": "send_message", "arguments": {"target": "/root/helper", "message": "First"}})
		self.command("forwarded", "1")
		self.entry.update(agent_run={"provider": "gpt"})
		self.master.write_procs([self.entry])
		self.assertEqual(self.messages.detail("worker")["mode"], "followup")
		self.command("send", "worker", "follow-up")
		for cmd in ("forward", "forwarded"):
			with self.assertRaises(self.master.KitError):
				self.command(cmd, "2")
		self.master.write_procs([dict(self.entry, done=True)])
		self.assertIn("follow-up", self.command("forward", "2"))
		self.master.write_procs([dict(self.entry, run_id="b")])
		self.command("forwarded", "2")
		self.assertEqual(self.messages.detail("worker")["messages"], [])
		self.assertFalse(self.messages.detail("worker", "a")["running"])
		for name in ("unknown", "gemini", "gpt"):
			self.master.write_procs([dict(kind="agent", agent="worker", provider=name, what="")])
			self.assertEqual(self.messages.detail("worker")["mode"], "followup")

	def test_stale(self):
		"""Reject wrong targets and lifecycle changes, even for writes direct to the ledger."""
		self.command("send", "worker", "Initial")
		for fields in (dict(done=True), dict(idle=True), dict(state="paused"), dict(run_id="b"), dict(archived=True),
		               dict(agent="other"), dict(provider="other")):
			self.master.write_procs([dict(self.entry, **fields)])
			with self.assertRaises(self.master.KitError):
				self.messages.send("worker", "Late", "a", "live")
			with self.assertRaises(self.master.KitError):
				self.command("forward", "1")
		self.assertEqual(len(self.messages.history()), 1)
		self.command("failed", "1", "Recipient stopped")

	def test_automatic_receipts(self):
		"""Only the launcher can resolve its own queued messages after its child exits."""
		self.entry.update(agent_run={"provider": "gpt"}, launcher_pid=os.getpid(), followups=True)
		self.master.write_procs([self.entry])
		self.assertIn("automatic follow-up", self.command("send", "worker", "First"))
		self.command("send", "worker", "Second")
		self.assertTrue(self.messages.detail("worker")["automatic"])
		self.assertNotIn("agent-message forward", self.master.read_inbox()[0][0]["text"])
		rows = self.messages.pending_followups("worker", "a")
		self.assertEqual([r["text"] for r in rows], ["First", "Second"])
		self.assertEqual(self.messages.pending_followups("worker", "wrong"), [])
		with self.assertRaises(self.master.KitError):
			self.messages.finish_followups(rows)
		self.master.write_procs([dict(self.entry, run_id="b", followup_from="a", worker_exit=1)])
		with self.assertRaises(self.master.KitError):
			self.messages.send("worker", "Late", "a", "followup")
		with self.assertRaises(self.master.KitError):
			self.command("forwarded", "1")
		with patch.object(self.master, "master_blocks", return_value="other"):
			self.messages.finish_followups(rows)
		self.assertEqual([r["state"] for r in self.messages.detail("worker", "a")["messages"]],
		                 ["forwarded", "forwarded"])

	def test_missing_resume_session(self):
		"""Record why an ended run cannot resume and never launch a replacement."""
		self.entry.update(agent_run={"provider": "gpt"}, launcher_pid=os.getpid(), followups=True, agent_id=None)
		self.master.write_procs([self.entry])
		self.command("send", "worker", "Keep this in the history")
		ended = dict(self.entry, worker_exit=1)
		self.master.write_procs([ended])
		runner = self.master._submod("agent_run")
		with patch.object(runner, "_run", return_value=(0, ended)) as run:
			self.assertEqual(runner._run_chain(SimpleNamespace(job="worker", stop=lambda: None, claim=None)), 0)
			run.assert_called_once()
		row = self.messages.history()[1]
		self.assertEqual((row["state"], row["reason"]), ("failed", "The run did not report a resumable session ID."))

	def test_launcher_that_does_not_deliver(self):
		"""Automatic delivery is promised only for a launcher that records that it delivers."""
		self.entry.update(agent_run={"provider": "gpt"}, launcher_pid=os.getpid())
		self.master.write_procs([self.entry])
		self.assertNotIn("automatic", self.command("send", "worker", "First"))
		self.assertFalse(self.messages.detail("worker")["automatic"])
		self.assertEqual(self.messages.pending_followups("worker", "a"), [])

	def test_followups_take_the_messages_of_the_registered_run(self):
		"""The token of the run is the registered one, also when the mailbox names a later one by now."""
		from smk.agents import mailbox
		with tempfile.TemporaryDirectory() as work:
			box = mailbox.prepare(work)
			token = mailbox.run_of(box)
			mailbox.send(box, "mine")
			(box / "run").write_text("later")
			self.master.write_procs([dict(self.entry, mail_run=token)])
			self.assertEqual(len(self.messages.followups("worker", "a", work)), 1)

	def test_interrupted_follow_up_reports_its_mail(self):
		"""A follow-up that breaks off records the carried messages as not delivered, also without an inbox."""
		from smk.agents import mailbox
		with tempfile.TemporaryDirectory() as work:
			box = mailbox.prepare(work)
			mailbox.send(box, "carried")
			ended = dict(self.entry, agent_id="native", worker_exit=1, work_dir=work, launcher_pid=os.getpid())
			self.master.write_procs([ended])
			runner = self.master._submod("agent_run")
			with patch.object(runner, "_run", side_effect=[(0, ended), RuntimeError("broke")]), \
					patch.object(self.master, "post", side_effect=OSError("full")), redirect_stdout(io.StringIO()) as out, \
					self.assertRaises(RuntimeError):
				runner._run_chain(SimpleNamespace(job="worker", stop=lambda: None, claim="a"))
			self.assertEqual([p.parent.name for p in box.glob("*/*.msg.json")], ["late"])
			self.assertIn("1 not delivered to worker", out.getvalue())

	def test_limits(self):
		"""Message text and failure reasons use the same limit."""
		for value in ("", " \n", None, "a\0", "\ud800", "a" * 4001):
			with self.assertRaises(self.master.KitError):
				self.messages.send("worker", value, "a", "live")
		self.command("send", "worker", "x" * 4000)
		with self.assertRaises(self.master.KitError):
			self.command("failed", "1", " ")
		with patch.object(self.master, "master_blocks", return_value="other"):
			with self.assertRaises(self.master.KitError):
				self.command("failed", "1", "denied")
		self.assertEqual(self.messages.history()[1]["state"], "waiting")

	def test_post_failure(self):
		"""A broken inbox must not invite duplicate sends."""
		with patch.object(self.master, "post", side_effect=OSError):
			self.assertIn("Inbox unavailable", self.command("send", "worker", "Keep this"))
		self.assertIn("agent-message forward 1", self.command("list"))


if __name__ == "__main__":
	unittest.main()

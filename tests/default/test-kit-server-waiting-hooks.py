"""The running server takes in the waiting calls of the hooks that only record: each runs once, also with a restart in between.
ROOT = argv[1]."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


class Sweep(unittest.TestCase):
	"""The server's sweep of waiting hook calls."""
	def setUp(self):
		"""A kit copy with its own state; hook runs are recorded instead of run."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		kit = Path(temp.name) / "session-master-kit"
		tkit.copy_kit(kit, tkit.kit_dir(root=ROOT), skip=(".state", "plugins", "briefs", "__pycache__"))
		sys.path.insert(0, str(kit))
		self.addCleanup(sys.path.remove, str(kit))
		env = patch.dict(os.environ, SESSION_MASTER_DIR=str(Path(temp.name) / "state"), SESSION_MASTER_PROJECT_DIR=temp.name)
		env.start()
		self.addCleanup(env.stop)
		import master  # noqa: F401  (sets up the kit's modules)
		from smk.dashboard import hook_api, server_v3, shared
		self.server = server_v3
		self.waiting = Path(temp.name) / "state" / "server-waiting"
		self.waiting.mkdir(parents=True)
		self.ran, self.posts, self.rc = [], [], 0
		def run(req):
			"""Record the run and answer with the set exit code."""
			self.ran.append(req["id"])
			return 200, {"rc": self.rc, "err": "timed out"}
		stub = SimpleNamespace(STATE=str(self.waiting.parent), PROJECT=temp.name, kit_version=lambda: "0",
		                       post=lambda who, text, **kw: self.posts.append(text))
		for target, name, value in ((shared, "M", stub), (hook_api, "run_waiting", run), (hook_api, "publish", lambda port: None),
		                            (hook_api, "unpublish", lambda port: None), (hook_api, "stop", lambda: None)):
			mock = patch.object(target, name, value, create=True)
			mock.start()
			self.addCleanup(mock.stop)

	def add(self, name, hook="agent-hook"):
		"""One waiting hook call."""
		(self.waiting / name).write_text(json.dumps({"id": name, "hook": hook, "stdin": "{}", "env": {"A": "1"}}))

	def test_a_started_server_takes_hooks_in_until_it_stops(self):
		"""Once a minute, each call once; the thread ends with the server. The minutes are played by a stand-in for the stop event."""
		minutes, threads = [], []
		def first():
			"""Add a waiting call before the first minute."""
			self.add("a.json")
		def failing():
			"""Add a call and let the sweep fail once."""
			self.add("b.json")
			self.server._sweep_hooks = Mock(side_effect=OSError("busy"))	# a failed minute does not end the thread
		def again():
			"""Put the real sweep back."""
			self.server._sweep_hooks = sweep
		def lost():
			"""Bring back a file that was already handled."""
			self.add("b.json")	# the same file again (its removal was lost)
		steps = [first, failing, again, lost]
		def wait(seconds):
			"""Run the next step in place of the minute's sleep."""
			minutes.append(seconds)
			if steps:
				steps.pop(0)()
				return False
			return self.server._STOP.is_set.return_value
		sweep = self.server._sweep_hooks
		stop = Mock()
		stop.wait.side_effect = wait
		stop.is_set.return_value = True
		def thread(target, **kwargs):
			"""Record the thread target without starting a thread."""
			threads.append(target)
			return Mock()
		with patch.object(self.server, "_STOP", stop), patch.object(self.server, "_sweep_hooks", sweep), \
		     patch.object(self.server, "threading", SimpleNamespace(Thread=thread)):
			self.server.started(1, "id")
			threads[0]()
			self.assertEqual(minutes, [60] * 5)
			stop.clear.assert_called_once_with()
			stop.set.assert_not_called()
			self.server.stopped("id")
			stop.set.assert_called_once_with()
		self.server.drain_waiting()	# a restart
		self.assertEqual(self.ran, ["a.json", "b.json"])
		self.assertEqual(list(self.waiting.glob("*.json")), [])

	def test_minute_takes_commands_once_in_order(self):
		"""A busy server queues the same command it retried. Even a reappearing file runs only once."""
		import urllib.error
		client, home = self.server.server_client, self.server.shared.M
		stop, opener = Mock(), Mock()
		opener.open.side_effect = [urllib.error.HTTPError("url", 503, "Busy", {"Retry-After": "1"}, None) for _ in range(3)]
		def tick(seconds):
			if stop.wait.call_count > 2:
				return True
			(self.waiting / "z.json").write_text(json.dumps({"id": "z", "argv": ["t-list"]}))
			if stop.wait.call_count == 1:
				self.assertEqual(client.forward(home, ["t-list"]), client.QUEUED_EXIT)
			return False
		stop.wait.side_effect = tick
		with patch.object(self.server, "_STOP", stop), patch.object(self.server, "run_request", return_value=(200, {"rc": 0})) as run, \
		     patch.object(client, "_client_env", return_value={}), patch.object(client, "ping", return_value={}), \
		     patch.object(client, "read_record", return_value={"port": 1}), patch.object(client, "read_key", return_value="test"), \
		     patch("urllib.request.build_opener", return_value=opener), patch("time.sleep") as wait, patch("sys.stderr"):
			self.server.take_in_waiting()
		self.assertEqual([c.args[0] for c in wait.call_args_list], [1, 1])
		first = run.call_args_list[0].args[0]["id"]
		self.assertEqual([json.loads(c.args[0].data)["id"] for c in opener.open.call_args_list], [first] * 3)
		self.assertEqual([c.args[0]["id"] for c in run.call_args_list], [first, "z"])
		self.assertFalse(list(self.waiting.glob("*.json")))

	def test_only_the_recording_hooks_are_swept(self):
		"""Hooks that give notices, other writes and unreadable files stay; a failure is told as one of a running server."""
		for hook in ("prompt-hook", "post-hook", "session-hook"):
			self.add(hook + ".json", hook)
		(self.waiting / "a-write.json").write_text(json.dumps({"id": "w", "argv": ["t-list"]}))
		(self.waiting / "b-cut.json").write_text("{cut")
		kept = sorted(p.name for p in self.waiting.glob("*.json"))
		self.add("z.json", "event-hook")
		self.rc = 2
		self.server._sweep_hooks(str(self.waiting))
		self.assertEqual(self.ran, ["z.json"])
		self.assertEqual(sorted(p.name for p in self.waiting.glob("*.json")), kept)
		self.assertIn("failed while the server was running", self.posts[0])


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])

#!/usr/bin/env python3
"""Test worker CLI, transport, state and panels with fake processes and clocks."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import queue
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

ROOT = sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
P = tkit.temp_project("kit-workers-")
os.environ.clear()
os.environ.update(P.env, HOME=P.tmp, USERPROFILE=P.tmp, CODEX_HOME=P.tmp, SESSION_MASTER_PROJECT_DIR=P.proj,
                  MASTER_NO_SELF_TEST="1", MASTER_TEST_LOAD="1", SMK_QUOTA_CACHE_ONLY="1", SMK_AGENT_JOB="verify", SMK_AGENT_RUN="a")
kit = tkit.copy_kit(os.path.join(P.proj, "session-master-kit"), tkit.kit_dir(ROOT))
D = tkit.load("dashboard", folder=kit)
M = D.M
from smk.base import platform_compat as PC  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.dashboard import api_panels  # noqa: E402
from smk.workers import cli, controller, records, runner  # noqa: E402

WAIT = cli.wait


class Priority(unittest.TestCase):
	"""Check target-specific command prefixes without launching the programs."""

	def test_priority(self):
		"""Check platform scheduling options and Windows suspension limits."""
		with patch.object(PC, "PLATFORM", "darwin"):
			self.assertEqual(PC.worker_command(["suite"], 20)[0], ["nice", "-n", "20", "/usr/sbin/taskpolicy", "-b", "suite"])
		with patch.object(PC, "PLATFORM", "linux"), patch.object(PC.shutil, "which", return_value="ionice"):
			self.assertEqual(PC.worker_command(["suite"], 20)[0], ["nice", "-n", "19", "ionice", "-c3", "suite"])
		with patch.object(PC, "PLATFORM", "win32"), patch.object(PC.subprocess, "IDLE_PRIORITY_CLASS", 64, create=True):
			self.assertTrue(PC.worker_command(["suite"], 20)[1]["creationflags"] & 64)
			with self.assertRaisesRegex(OSError, "checkpoint"):
				PC.suspend_worker(Mock(), True)


class Workers(unittest.TestCase):
	"""No real client, worker process, signal or sleep."""

	def setUp(self):
		"""Isolate the registry and replace process operations with test doubles."""
		self.job = dict(kind="agent", agent="verify", run_id="a", tasks=[4], owner="lead", pid=None, what="tests")
		M.write_procs([self.job])
		self.root = Path(tkit.temp_dir("target-"))
		local = dict(allowed=True, work_root=str(self.root), pause_timeout=2, freeze_seconds=10)
		self.devices = {"desk": local, "box": dict(local, transport="ssh", alias="lab", label="Lab tests"),
		                "tag": dict(hosts=["lab"]), "off": dict(allowed=1)}
		self.replace(M, "CONFIG", dict(devices=self.devices))
		self.replace(M, "STATE", str(self.root / "state"))
		self.store = records.Records(M)
		self.spawn = self.replace(PC, "spawn_detached", Mock())
		self.kill = self.replace(PC, "kill_tree", Mock())
		self.freeze = self.replace(PC, "suspend_worker", Mock())
		self.replace(PC, "process_row", Mock(return_value=dict(start="stamp")))
		self.replace(PC, "worker_command", lambda args, priority: (args, {}))
		self.children = []
		self.replace(runner.subprocess, "Popen", self.fake_child)
		self.replace(cli, "wait", lambda store, wid, action, deadline: store.read(wid))

	def replace(self, obj, key, value):
		"""Restore the patched attribute after this test."""
		p = patch.object(obj, key, value)
		self.addCleanup(p.stop)
		return p.start()

	def fake_child(self, args, **kw):
		"""Track a simulated child with a controllable return code."""
		child = Mock(pid=100 + len(self.children), args=args, env=kw["env"], returncode=None)
		child.poll.side_effect = lambda: child.returncode
		self.children.append(child)
		return child

	def call(self, *args):
		"""Capture the output of one worker command."""
		out = io.StringIO()
		with redirect_stdout(out):
			self.assertTrue(M.tooling_main("worker", args))
		return out.getvalue().strip()

	def start(self, name="desk", *opts):
		"""Build a target from the request recorded by the CLI."""
		self.wid = self.call("start", "--device", name, *opts, "--", "check", "two words", "--task", "99")
		self.row = self.store.read(self.wid)
		argv, spec = self.row["request"]
		self.argv = argv
		self.target = runner.Runner(spec)
		self.target.checkpoint.mkdir(parents=True)
		self.addCleanup(self.target.release)
		return self.target

	def test_allowlist(self):
		"""Reject implicit devices and unsafe SSH aliases before launch."""
		for name in ("unknown", "tag", "off"):
			with self.assertRaisesRegex(KitError, "not allowed"):
				self.start(name)
		self.devices["box"]["alias"] = "-oProxyCommand=x"
		with self.assertRaisesRegex(KitError, "ssh alias"):
			self.start("box")
		self.spawn.assert_not_called()

	def test_owner(self):
		"""Reject unrelated tasks and inactive or superseded owners."""
		with self.assertRaisesRegex(KitError, "task"):
			self.start("desk", "--task", "3")
		for change in (dict(done=True), dict(run_id="b"), dict(archived=True)):
			M.write_procs([dict(self.job, **change)])
			with self.assertRaisesRegex(KitError, "current agent"):
				self.start()
		self.spawn.assert_not_called()

	def test_checkpoint(self):
		"""Require a fresh acknowledgement and use the configured resume command."""
		t = self.start("desk", "--checkpoint-cmd", "save state", "--continue-cmd", "check resume")
		self.assertEqual(self.argv[0], sys.executable)
		self.assertEqual(t.tick("run", 0)["lstart"], "stamp")
		self.assertEqual(t.proc.env["SMK_WORKER_ID"], self.wid)
		self.assertEqual(t.proc.env["SMK_PAUSE_FILE"], str(t.pause))
		self.assertEqual(t.proc.env["SMK_CHECKPOINT_DIR"], str(t.checkpoint))
		self.assertEqual(t.proc.args, ["check", "two words", "--task", "99"])
		t.ack.touch()
		self.assertEqual(t.tick("pause", 1)["state"], "pausing")
		self.assertTrue(t.pause.exists())
		self.assertFalse(t.ack.exists())
		self.assertEqual(t.hook.args, ["save", "state"])
		t.ack.touch()
		t.hook.returncode = 0
		self.assertEqual(t.tick("pause", 2)["state"], "paused")
		self.assertIsNone(t.proc)
		self.assertIsNone(t.slot)
		self.assertFalse(t.pause.exists())
		self.assertEqual(t.tick("run", 3)["state"], "running")
		self.assertEqual(t.proc.args, ["check", "resume"])
		t.log.write_bytes(b"first\nlast\n")
		t.proc.returncode = 0
		done = t.tick("run", 4)
		self.assertEqual((done["state"], done["last_line"]), ("done", "last"))

	def test_fallback_and_thaw(self):
		"""Resume the same frozen process and stop it on expiry."""
		t = self.start()
		t.tick("run", 0)
		proc = t.proc
		t.tick("pause", 1)
		self.assertEqual(t.tick("pause", 3)["state"], "frozen")
		self.freeze.assert_called_once_with(proc, True)
		self.assertEqual(t.tick("run", 4)["state"], "running")
		self.freeze.assert_called_with(proc, False)
		self.assertIs(t.proc, proc)
		t.tick("freeze", 5)
		self.assertEqual(t.tick("freeze", 15)["state"], "stopped")
		self.kill.assert_called_once_with(proc)

	def test_start_during_hold(self):
		"""Delay the first launch without treating it as a restart."""
		t = self.start("desk", "--continue-cmd", "resume")
		self.assertEqual(t.tick("pause", 0)["state"], "paused")
		self.assertFalse(self.children)
		t.tick("run", 1)
		self.assertEqual(t.proc.args[0], "check")

	def test_stale_reply(self):
		"""Accept only the observation for the current request."""
		self.start()
		self.store.control(self.wid, "pause")
		controller.update(self.store, self.wid, observed=0, state="paused")
		with self.assertRaisesRegex(ValueError, "not confirmed"):
			WAIT(self.store, self.wid, "pause", 0)
		controller.update(self.store, self.wid, observed=1)
		self.assertEqual(WAIT(self.store, self.wid, "pause", 0)["state"], "paused")

	def test_missing_ack(self):
		"""Reject an exit without a checkpoint acknowledgement."""
		t = self.start()
		t.tick("run", 0)
		t.tick("pause", 1)
		t.proc.returncode = 0
		self.assertEqual(t.tick("pause", 3)["state"], "failed")
		self.freeze.assert_not_called()

	def test_unavailable_freeze(self):
		"""Keep the running state when suspension is unavailable."""
		t = self.start()
		t.tick("run", 0)
		self.freeze.side_effect = OSError("unsupported")
		result = t.tick("freeze", 1)
		self.assertEqual((result["state"], result["note"]), ("running", "unsupported"))

	def test_lease_loss(self):
		"""Release the frozen process when the control stream closes."""
		t = self.start()
		frames = [dict(t.spec, id="isolated"), "run", "freeze"]
		stream = io.StringIO("".join(json.dumps(item) + "\n" for item in frames))
		with patch.object(PC, "on_stop_signals"), redirect_stdout(io.StringIO()), self.assertRaises(EOFError):
			runner.serve(stream)
		self.kill.assert_called_once_with(self.children[0])

	def test_capacity_and_lock(self):
		"""Enforce both the local reservation and the target lock."""
		t = self.start()
		with self.assertRaisesRegex(KitError, "capacity"):
			self.start()
		self.assertEqual(t.tick("run", 0)["state"], "running")
		other = runner.Runner(dict(t.spec, id="other"))
		self.addCleanup(other.release)
		self.assertIn("busy", other.gate())
		t.tick("stop", 1)
		self.assertFalse(other.gate())

	def test_load(self):
		"""Reject launch at the configured load limit."""
		self.devices["box"]["max_load"] = 3
		t = self.start("box")
		with patch.object(PC, "load_average", return_value=3):
			self.assertEqual(t.tick("run", 0)["state"], "failed")
		self.assertFalse(self.children)

	def test_device_hold(self):
		"""Keep manual pauses when a device hold ends."""
		self.replace(records.time, "time", Mock(return_value=100))
		self.call("pause-device", "desk", "--reason", "maintenance", "--until", "4102444800")
		self.assertEqual(json.loads(self.call("list"))["holds"]["desk"]["reason"], "maintenance")
		with self.assertRaisesRegex(KitError, "device paused"):
			self.start()
		with patch.object(records.time, "time", return_value=4102444801):
			self.assertEqual(self.store.holds(), {})
		self.call("continue-device", "desk")
		self.start()
		self.call("pause", self.wid)
		self.call("pause-device", "desk")
		with self.assertRaisesRegex(KitError, "device paused"):
			self.call("continue", self.wid)
		self.call("continue-device", "desk")
		self.assertEqual(self.store.read(self.wid)["want"], "pause")
		for verb, want in (("continue", "run"), ("freeze", "freeze"), ("thaw", "run"), ("stop", "stop")):
			self.call(verb, self.wid)
			self.assertEqual(self.store.read(self.wid)["want"], want)

	def test_expiry_between_frames(self):
		"""A runner can stop at its own deadline before the next controller write."""
		t = self.start()
		t.tick("run", 0)
		t.tick("freeze", 1)
		lines = queue.Queue()
		lines.put(json.dumps(t.tick("freeze", 11)))
		proc = Mock()
		proc.stdin.write.side_effect = [None, BrokenPipeError()]
		with patch.object(runner, "messages", return_value=lines):
			controller.supervise(M, self.store, self.wid, proc, t.spec)
		row = self.store.read(self.wid)
		self.assertEqual((row["state"], row["note"]), ("stopped", "freeze limit reached"))

	def test_fake_ssh(self):
		"""Drive controller frames over a fake duplex channel with the same server as local execution."""
		t = self.start("box")
		self.assertEqual(self.argv[0], "ssh")
		self.assertEqual(self.argv[-2], "lab")
		self.assertNotIn("two words", str(self.argv))
		lines, actions = queue.Queue(), []
		proc = Mock()

		def write(line):
			"""Route each controller frame to the simulated target."""
			msg = json.loads(line)
			if isinstance(msg, dict):
				self.assertEqual(msg, t.spec)
				return
			actions.append(msg)
			lines.put(json.dumps(t.tick(msg, len(actions))))

		def step(delay):
			"""Advance the hold and checkpoint between controller frames."""
			if len(actions) == 1:
				self.call("pause-device", "box")
			elif len(actions) == 2:
				t.ack.touch()
			elif len(actions) == 3:
				self.assertEqual(self.store.read(self.wid)["state"], "paused")
				self.call("continue-device", "box")
			else:
				self.call("stop", self.wid)

		proc.stdin.write.side_effect = write
		with patch.object(runner, "messages", return_value=lines), patch.object(controller.time, "sleep", side_effect=step):
			controller.supervise(M, self.store, self.wid, proc, t.spec)
		self.assertEqual(actions, ["run", "pause", "pause", "run", "stop"])
		row = json.loads(self.call("status", self.wid))
		self.assertEqual((row["state"], row["host"], row["remote_pid"]), ("stopped", "lab", 101))
		self.assertNotIn("request", row)

	def test_container(self):
		"""Preserve argument boundaries in a container entry command."""
		self.devices["box"].update(transport="container", container=["enter", "test image"])
		self.start("box")
		self.assertEqual(self.argv[:3], ["enter", "test image", "python3"])

	def test_resume_load(self):
		"""Check the load again before thawing a process."""
		self.devices["desk"]["max_load"] = 2
		t = self.start()
		with patch.object(PC, "load_average", side_effect=[1, 3, 1]):
			t.tick("run", 0)
			t.tick("freeze", 1)
			self.assertEqual(t.tick("run", 2)["state"], "frozen")
			self.assertEqual(t.tick("run", 3)["state"], "running")

	def test_failed_child(self):
		"""Keep the exit code and release the target slot on failure."""
		t = self.start()
		t.tick("run", 0)
		t.proc.returncode = 7
		result = t.tick("run", 1)
		self.assertEqual((result["state"], result["rc"]), ("failed", 7))
		self.assertIsNone(t.slot)

	def test_orphan_sweep(self):
		"""Request a stop after owner replacement and expire stale records."""
		self.start()
		M.write_procs([dict(self.job, run_id="b")])
		records.sweep(M)
		self.assertEqual(self.store.read(self.wid)["want"], "stop")
		self.assertIn("verify", records.active_jobs(M))
		with patch.object(records.time, "time", return_value=self.row["heartbeat"] + 100):
			records.sweep(M)
		self.assertEqual(self.store.read(self.wid)["state"], "failed")
		self.assertFalse(records.active_jobs(M))
		self.kill.assert_not_called()

	def test_dashboard(self):
		"""Show device capacity and worker state while hiding private paths and hosts."""
		self.start("box", "--label", "suite")
		controller.update(self.store, self.wid, state="running", last_line="private")
		self.replace(M, "proc_rows", lambda: [])
		M.write_procs([dict(self.job, worker_pid=81, worker_lstart="worker")])
		self.replace(M, "owner_state", lambda row: "alive" if row and row.get("pid") == 81 else "dead")
		panel = json.loads(json.dumps(api_panels._panel_processes(D.live_snapshot(), None)))
		self.assertEqual(panel["rows"][0]["devices"], ["Lab tests"])
		worker = panel["rows"][0]["workers"][0]
		self.assertEqual((worker["id"], worker["label"], worker["state"], worker["task"]), (self.wid, "suite", "running", 4))
		self.assertEqual([r["used"] for r in panel["worker_capacity"] if r["device"] == "box"], [1])
		self.assertNotIn("private", json.dumps(panel))
		self.assertNotIn("host", worker)
		self.assertNotIn("checkpoint", worker)
		self.assertEqual(worker["action"], "pause")
		self.store.control(self.wid, "pause")
		self.assertEqual(records.dashboard(M)[0][("verify", "a")][0]["action"], "continue")
		self.store.device("box", {"until": None})
		self.assertNotIn("action", records.dashboard(M)[0][("verify", "a")][0])
		self.store.device("box", None)
		self.store.control(self.wid, "run")
		self.assertEqual(records.dashboard(M)[0][("verify", "a")][0]["action"], "pause")
		self.store.control(self.wid, "stop")
		self.assertNotIn("action", records.dashboard(M)[0][("verify", "a")][0])
		controller.update(self.store, self.wid, state="done")
		self.assertNotIn("action", records.dashboard(M)[0][("verify", "a")][0])


if __name__ == "__main__":
	unittest.main()

"""Live scenarios for test-kit-file-claims-inbox-and-protected-paths.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-file-claims-inbox-and-protected-paths")
Proj = base.Proj
json = base.json
read = base.read
signal = base.signal
sleeper = base.sleeper
subprocess = base.subprocess
time = base.time
write = base.write


class AfterDemo(unittest.TestCase):
	"""The watcher that runs commands after a demo."""
	def _wait_gone(self, pid, secs=15):
		"""Wait until process PID ends."""
		pc = base.tkit.load("platform_compat")
		end = time.time() + secs
		while time.time() < end:
			if pc.pid_alive(pid) is False:
				return True
			time.sleep(0.2)
		return False

	def test_m2_cleared_command_does_not_run(self):
		"""A command cleared while the watcher waits is not run (real watcher process)."""
		P = Proj()
		game = sleeper()
		out = P.s("ran.txt")
		r = P.run("after-demo", "--pid", game.pid, "echo ran >> '%s'" % out)
		self.assertEqual(r.returncode, 0, r.stderr)
		time.sleep(1.0)
		self.assertEqual(P.run("after-demo-clear").returncode, 0)
		game.kill()
		game.wait()
		time.sleep(3.0)
		self.assertFalse(os.path.exists(out), "the cleared command ran")

	def test_m3_killed_watcher_does_not_repeat_a_command(self):
		"""A watcher killed while its command runs: the next watcher does not run that command again."""
		P = Proj()
		game = sleeper()
		out = P.s("ran.txt")
		write(P.s("after-demo.seq"), "1")
		write(P.s("after-demo-queue.json"), json.dumps([{"id": 1, "pid": game.pid,
		      "cmd": "echo ran >> '%s'; sleep 4" % out, "cwd": P.root}]))
		watcher = subprocess.Popen([sys.executable, "-I", os.path.join(P.kit, "master.py"), "after-demo-watch"],
		                           cwd=P.root, env=P.env)
		game.kill()
		game.wait()
		try:
			deadline = time.monotonic() + 10
			while not read(out) and watcher.poll() is None and time.monotonic() < deadline:
				time.sleep(0.1)
			self.assertEqual(read(out).count("ran"), 1)
			self.assertIsNone(watcher.poll())
		finally:
			watcher.kill()
			watcher.wait(timeout=5)
		time.sleep(0.5)
		g2 = sleeper()
		P.run("after-demo", "--pid", g2.pid, "true")
		g2.kill()
		g2.wait()
		time.sleep(5.0)
		self.assertEqual(read(out).count("ran"), 1, "the command ran again")

class AgentFinished(base.AgentFinished):
	"""Check agent completion and waits for unregistered processes."""
	def test_m6_m7_m8_status_close(self):
		"""An agent closed through its status file: claims released, working time kept, proc-wait still reports it."""
		P = Proj()
		self._agent(P, "j4")
		self.assertEqual(P.run("lock-files", "j4", "src/a.py").returncode, 0)
		time.sleep(2.2)
		write(P.p("docs/agent-status/j4.md"), "- x\nSTATUS: DONE\n")
		P.run("status-all")
		self.assertIn("no active file locks", P.run("file-locks").stdout, "M8: the claim of the finished agent stayed")
		r = P.run("proc-wait", timeout=30)
		self.assertIn("AGENT j4 DONE", r.stdout, "M6: " + r.stdout)
		r = P.run("agent-done", "j4", "--tokens", "1000", "--model", "m", "--kind", "x")
		self.assertEqual(r.returncode, 0, r.stderr)
		rows = [json.loads(l) for l in read(P.s("token-ledger.jsonl")).splitlines() if l.strip()]
		self.assertGreaterEqual(rows[-1].get("seconds", -1), 2, "M7: " + str(rows[-1]))
		self.assertTrue(P.run("agent-done", "j4", "--tokens", "1000").returncode == 0, "twice")

	def test_l18_live_unregistered_pid_is_waited_for(self):
		"""proc-wait PID of a live process that is not registered keeps waiting."""
		P = Proj()
		target = sleeper()
		with self.assertRaises(subprocess.TimeoutExpired):
			P.run("proc-wait", target.pid, timeout=4)


class AgentEnd(base.AgentEnd):
	"""Exercise agent cleanup after process exit, archival and concurrent updates."""
	def test_proc_wait(self):
		"""proc-wait ends an agent with a final STATUS line like the other paths and announces it once."""
		self.close_status()
		self.assertIn("AGENT job-x DONE (status file)", self.P.run("proc-wait", timeout=30).stdout)
		self.assertEqual(self.seen(), [("status file", None, None)])
		self.assertEqual(self.claims(), [])
		self.assertIn("nothing to watch", self.P.run("proc-wait", timeout=30).stdout)
		self.assertEqual(len(self.events()), 1)

	def test_orphan(self):
		"""An agent whose session is gone: ended + orphaned, claims released, folder kept, no event until it really ends."""
		self.orphan()
		out = self.P.run("proc-wait", timeout=30).stdout
		self.assertIn("AGENT job-x ORPHANED", out)
		e = self.entry()
		self.assertTrue(e["orphaned"] and e["ended"])
		self.assertFalse(e.get("done") or e.get("finished"))
		self.assertEqual((self.claims(), self.events()), ([], []))
		self.assertTrue(os.path.isdir(self.wd))
		self.close_status()
		self.P.run("status-all")
		self.assertEqual(self.seen(), [("status file", None, None)])
		e = self.entry()
		self.assertTrue(e["done"])
		self.assertNotIn("orphaned", e)

	def test_archive(self):
		"""archive: a refused RUNNING agent is untouched; a forced one loses its claims and sends one event; --keep-dir keeps the folder."""
		self.P.run("archive", "job-x")
		self.assertEqual((len(self.claims()), self.events()), (2, []))
		out = self.P.run("archive", "job-x", "--force", "--keep-dir").stdout
		self.assertEqual(out, "archived 1 agent(s): job-x\n")
		self.assertEqual((self.claims(), self.seen()), ([], [("archived", None, None)]))
		e = self.entry()
		self.assertTrue(e["archived"] and e["finished"])
		self.assertNotIn("done", e)
		self.assertTrue(os.path.isdir(self.wd))
		self.P.run("archive", "job-x", "--force")
		self.P.run("status-all")
		self.assertEqual(len(self.events()), 1)

	def test_archive_after_the_end(self):
		"""archive of an agent that already ended sends nothing again and removes its folder as before."""
		self.close_status()
		self.P.run("status-all")
		self.assertIn("work dir removed", self.P.run("archive", "job-x").stdout)
		self.assertEqual(self.seen(), [("status file", None, None)])

	def test_entries_without_marker(self):
		"""Entries done before the marker existed: status-all and archive stay silent, agent-done sends its event once."""
		self.change("job-x", done=True, ended="2026-01-01 00:00:00")
		self.close_status()
		self.P.run("status-all")
		self.assertEqual(self.events(), [])
		self.done("--tokens", "5")
		self.done("--tokens", "5")
		self.assertEqual(self.seen(), [("agent-done", 5, None)])
		self.change("job-x", finished=None, finished_tokens=None)
		self.P.run("archive", "job-x")
		self.assertEqual(len(self.events()), 1)
		self.assertNotIn("finished", self.entry())

	def test_registered_again(self):
		"""The same job name registered again is a new run with its own event."""
		self.done("--tokens", "5")
		self.add("job-x")
		self.assertNotIn("finished", self.entry())
		self.done("--tokens", "6")
		self.assertEqual(self.seen(), [("agent-done", 5, None), ("agent-done", 6, None)])

	def test_parallel_ends(self):
		"""Several commands that notice the same end at the same time send one event."""
		self.close_status()
		cmd = [sys.executable, "-I", os.path.join(self.P.kit, "master.py"), "status-all"]
		ps = [subprocess.Popen(cmd, cwd=self.P.root, env=self.P.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(5)]
		self.assertEqual([p.wait(timeout=60) for p in ps], [0] * 5)
		self.assertEqual(self.seen(), [("status file", None, None)])


if __name__ == "__main__":
	cases.run(AfterDemo, AgentFinished, AgentEnd)

#!/usr/bin/env python3
"""A host without process access and Antigravity setup: nothing is reported ended without proof; a line without ts; seeded providers."""
import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

master = tkit.load("master", register=True)
installer = master._submod("installer")
sys.path.insert(0, installer.M.KIT_DIR)
import providers as P  # noqa: E402
sys.path.pop(0)
from smk.agents import listening  # noqa: E402
from smk.base import platform_compat as PC  # noqa: E402
from smk.session import agent_asks, batching, identity, inbox, processes  # noqa: E402


class Unverified(unittest.TestCase):
	def wait(self, exists):
		with mock.patch.object(processes, "alive", lambda pid: False), mock.patch.object(PC, "pid_alive", lambda pid: exists), \
		     mock.patch.object(batching, "beat"), mock.patch.object(batching, "beat_end"), mock.patch.object(batching, "count"), \
		     mock.patch.object(inbox.P, "session_activity", lambda *a: "busy"), contextlib.redirect_stdout(io.StringIO()):
			return inbox.wait_for_posts(4242, "gemini", hours=0)

	def test_wait_goes_on_without_proof(self):
		self.assertEqual(self.wait(None), 3)

	def test_wait_ends_with_proof(self):
		self.assertEqual(self.wait(False), 4)

	def events(self, state, **more):
		row = dict(run_id="r1", worker_pid=4242, worker_lstart="x", agent="job", **more)
		asked = lambda *a: state if a == (4242, "x") else "dead"
		with mock.patch.object(agent_asks, "rows", lambda: [row]), mock.patch.object(identity, "identity_state", asked), \
		     mock.patch.object(listening, "added", lambda e: time.time()), mock.patch.object(processes, "session_pid", lambda: None):
			return listening.Watch(False).events({})[0]

	def test_agent_not_reported_gone_without_proof(self):
		self.assertEqual(self.events("unknown"), [])
		self.assertIn("process gone", self.events("dead")[0][0])
		self.assertIn("process gone", self.events("unknown", worker_exit=1)[0][0])	# a recorded end is proof


class Lines(unittest.TestCase):
	def test_line_without_ts(self):
		posts = [(1, {"from": "a", "text": "hand made"}), (2, {"from": "a", "text": "good", "ts": "2026-01-01 00:00:00"})]
		for full in (True, False):
			lines = inbox.inbox_collapse(posts, full=full, lock={})[1]
			self.assertIn("#1 (inbox line without ts, skipped)", lines[0])
			self.assertIn("good", lines[1])


	def test_repeated_line_without_ts(self):
		posts = [(n, {"from": "a", "text": "same", "ts": "2026-01-01 00:00:00"}) for n in (1, 2, 3)] + [(4, {"from": "a", "text": "same"})]
		lines = inbox.inbox_collapse(posts, lock={}, merge=False)[1]
		self.assertIn("x3", lines[0])
		self.assertIn("#4 (inbox line without ts, skipped)", lines[1])


class Compaction(unittest.TestCase):
	def test_text(self):
		reason = P.get_provider("gemini").SELF_COMPACT_REASON
		self.assertNotIn("lets no program", reason)
		self.assertIn("--conversation", reason)


class Seed(unittest.TestCase):
	def setUp(self):
		project = tkit.temp_project()
		self.root = Path(project.proj)
		for patch in (mock.patch.dict(os.environ, project.env, clear=True),
		              mock.patch.object(master, "session_provider", return_value="claude"),
		              mock.patch.object(installer, "running_processes")):
			patch.start()
			self.addCleanup(patch.stop)

	def install(self, hosts, dry=False):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			self.assertEqual(installer.install_kit(str(self.root), dry=dry, self_test=False, hosts=hosts), 0)
		return out.getvalue()

	def seeded(self):
		return installer._project_upgrade(str(self.root), str(self.root / tkit.KIT_FOLDER)).state / "general-settings.json"

	def test_antigravity_enables_gemini(self):
		self.assertIn("would enable claude, gpt, gemini, ollama", self.install(["antigravity"], dry=True))
		self.install(["antigravity"])
		self.assertEqual(json.loads(self.seeded().read_text())["enabled_providers"], ["claude", "gpt", "gemini", "ollama"])

	def test_other_hosts_and_existing_setting(self):
		self.install(["claude"])
		before = self.seeded().read_bytes()
		self.assertEqual(json.loads(before)["enabled_providers"], ["claude", "gpt", "ollama"])
		self.install(["antigravity"])
		self.assertEqual(self.seeded().read_bytes(), before)

	def test_setup_installs_and_seeds(self):
		real = installer.install_kit
		quiet = lambda *a, **k: real(*a, **dict(k, self_test=False))
		with mock.patch.object(installer, "install_kit", quiet), contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(installer._setup([str(self.root), "--provider", "antigravity", "--yes"], Path(installer.M.KIT_DIR)), 0)
		self.assertTrue((self.root / tkit.KIT_FOLDER / "master.py").is_file())
		self.assertIn("gemini", json.loads(self.seeded().read_text())["enabled_providers"])

	def test_setup_passes_its_hosts(self):
		with mock.patch.object(installer, "install_kit", return_value=0) as run, contextlib.redirect_stdout(io.StringIO()):
			installer._setup([str(self.root), "--provider", "antigravity", "--dry-run"], Path(installer.M.KIT_DIR))
		self.assertEqual(run.call_args.kwargs["hosts"], ["antigravity"])


if __name__ == "__main__":
	unittest.main()

#!/usr/bin/env python3
"""Idle-and-ready compaction: `master.py compact-ready` (READY and each deferral reason on fixtures), the pure readiness function,
the configuration defaults, the hard-limit hook (deferred line, READY line, require_idle off, failed check) and the Claude Code
auto-compact window staying above the hard limit. Usage: python3 test-kit-compact-idle.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import subprocess
import sys
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.join(ROOT, "tests", "default", "test-kit-compact.py")
BASE = tkit.load_path("kitcompact_base", HERE, register=True)
T = BASE.T
CFG_ON = {"require_idle": True, "check_handover": True, "idle_seconds": 30}


class ReadinessFunction(unittest.TestCase):
	"""context_tuning.compact_readiness and compact_config on plain dictionaries."""

	def test_defaults(self):
		"""auto_compact defaults: require_idle and check_handover on, 30 s idle, native margin and timeout set; overrides are typed."""
		c = T.compact_config({"auto_compact": {"enabled": True}})
		self.assertEqual((c["mode"], c["require_idle"], c["check_handover"], c["idle_seconds"]), ("compact", True, True, 30))
		self.assertEqual((c["native_margin"], c["ready_timeout"]), (15000, 6))
		c = T.compact_config({"auto_compact": {"enabled": True, "require_idle": False, "idle_seconds": 90, "native_margin": "x"}})
		self.assertEqual((c["require_idle"], c["idle_seconds"], c["native_margin"]), (False, 90, 15000))
		self.assertEqual(T.compact_config({"auto_compact": True})["require_idle"], True)
		self.assertEqual(T.compact_config(None)["mode"], "new_session")

	def test_each_reason_and_ready(self):
		"""Every fact gives its own reason; no facts is READY; require_idle off is always READY."""
		self.assertEqual(T.compact_readiness({}, CFG_ON), {"ready": True, "reasons": []})
		self.assertIn("sub-agent", T.compact_readiness({"agents": ["a1"]}, CFG_ON)["reasons"][0])
		self.assertIn("process", T.compact_readiness({"procs": ["demo"]}, CFG_ON)["reasons"][0])
		self.assertIn("unread inbox", T.compact_readiness({"inbox": 2}, CFG_ON)["reasons"][0])
		self.assertIn("handover stale", T.compact_readiness({"handover": {"stale": True, "minutes": 300, "tracked": 4}}, CFG_ON)["reasons"][0])
		self.assertTrue(T.compact_readiness({"handover": {"stale": False, "minutes": 3, "tracked": 0}}, CFG_ON)["ready"])
		self.assertIn("merge in progress", T.compact_readiness({"git_op": "merge"}, CFG_ON)["reasons"][0])
		self.assertIn("5.00 s ago", T.compact_readiness({"idle_seconds": 5}, CFG_ON)["reasons"][0])
		self.assertTrue(T.compact_readiness({"idle_seconds": 31}, CFG_ON)["ready"])
		self.assertTrue(T.compact_readiness({"agents": ["a"], "inbox": 3}, dict(CFG_ON, require_idle=False))["ready"])
		self.assertEqual(len(T.compact_readiness({"agents": ["a"], "inbox": 3, "git_op": "rebase"}, CFG_ON)["reasons"]), 3)
		self.assertTrue(T.compact_readiness({"handover": {"stale": True}}, dict(CFG_ON, check_handover=False))["ready"])


class NativeWindow(unittest.TestCase):
	"""The Claude Code autoCompactWindow stays above the kit's hard limit with the idle-ready compaction."""

	def test_window_margin(self):
		"""claude_window keeps hard + 35000 + native_margin; without a margin it is unchanged."""
		self.assertEqual(T.claude_window(300000, 150000), 300000)
		self.assertEqual(T.claude_window(300000, 150000, 15000), 300000 + T._providers().get_provider("claude").COMPACT_MARGIN + 15000)
		self.assertEqual(T.claude_window(120000, 150000, 0), 150000 + T._providers().get_provider("claude").COMPACT_MARGIN)

	def test_windows_follow_config(self):
		"""claude_windows adds the margin only for auto_compact with require_idle."""
		doc = {"models": {"claude-opus-5-5": {"provider": "claude", "hard": 300000, "soft": 200000, "applied": True, "ceiling": 300000}}}
		P = BASE.P
		plain = T.claude_windows(doc, {}, {}, P)["claude-opus-5-5"]
		on = T.claude_windows(doc, {"main_context": {"auto_compact": {"enabled": True}}}, {}, P)["claude-opus-5-5"]
		off = T.claude_windows(doc, {"main_context": {"auto_compact": {"enabled": True, "require_idle": False}}}, {}, P)["claude-opus-5-5"]
		self.assertEqual(plain, off)
		self.assertEqual(on, plain + T._providers().get_provider("claude").COMPACT_MARGIN + 15000)


class CompactReadyCommand(BASE.Project):
	"""`master.py compact-ready` in an isolated project: the READY case and each deferral reason."""

	CONFIG = {"main_context": {"auto_compact": {"enabled": True}}}

	def setUp(self):
		"""Claim the master role and write a fresh handover."""
		super().setUp()
		rc, out, err = self.run_k("master.py", "claim", "m-idle")
		self.assertEqual(rc, 0, out + err)
		self.assertIn("master-hooks", self.run_k("master.py", "inbox")[1])
		self.assertEqual(self.run_k("master.py", "ack", "1")[0], 0)
		self.handover = os.path.join(self.proj, "docs", "handover.md")
		with open(self.handover, "w") as f:
			f.write("# Handover\n")
		self.sleepers = []

	def tearDown(self):
		"""Stop the helper processes."""
		for p in self.sleepers:
			p.kill()
			p.wait()
			p.stdin.close()

	def ready(self, *args):
		"""Run compact-ready and return (exit code, parsed --json document)."""
		rc, out, err = self.run_k("master.py", "compact-ready", "--json", *args)
		self.assertIn(rc, (0, 1), out + err)
		return rc, json.loads(out)

	def sleeper(self):
		"""Start a live helper process and return it."""
		p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		self.sleepers.append(p)
		return p

	def test_ready(self):
		"""Nothing running, no inbox, fresh handover -> READY, exit 0, text output READY."""
		rc, doc = self.ready()
		self.assertEqual((rc, doc["ready"], doc["reasons"]), (0, True, []))
		rc, out, err = self.run_k("master.py", "compact-ready")
		self.assertEqual((rc, out.strip()), (0, "compact-ready: READY"))

	def test_running_agent(self):
		"""A registered running agent defers; after agent-done it is READY again."""
		status = os.path.join(self.proj, "docs", "agent-status", "job-a.md")
		with open(status, "w") as f:
			f.write("Hard rules read: docs/hard-rules.md\n- step\n")
		rc, out, err = self.run_k("master.py", "agent-add", "--from", "m-idle", "job-a", "does a", "--status", "docs/agent-status/job-a.md")
		self.assertEqual(rc, 0, out + err)
		rc, doc = self.ready()
		self.assertEqual(rc, 1)
		self.assertIn("1 sub-agent(s) running (job-a)", doc["reasons"][0])
		with open(status, "a") as f:
			f.write("STATUS: DONE\n")
		self.assertEqual(self.ready()[0], 0)
		rc, out, err = self.run_k("master.py", "compact-ready")
		self.assertEqual(rc, 0, out + err)

	def test_registered_process(self):
		"""A live registered process defers."""
		p = self.sleeper()
		rc, out, err = self.run_k("master.py", "proc-add", "--from", "m-idle", str(p.pid), "long demo run")
		self.assertEqual(rc, 0, out + err)
		rc, doc = self.ready()
		self.assertEqual(rc, 1)
		self.assertIn("registered process(es) running (long demo run)", doc["reasons"][0])
		p.kill()
		p.wait()
		self.assertEqual(self.ready()[0], 0)

	def test_unread_inbox(self):
		"""An unread inbox post defers; ack makes it READY."""
		rc, out, err = self.run_k("master.py", "post", "--from", "agent-x", "report ready")
		self.assertEqual(rc, 0, out + err)
		rc, doc = self.ready()
		self.assertEqual(rc, 1)
		self.assertIn("1 unread inbox post(s)", doc["reasons"][0])
		rc, out, err = self.run_k("master.py", "ack", "2")
		self.assertEqual(rc, 0, out + err)
		self.assertEqual(self.ready()[0], 0)

	def test_stale_handover(self):
		"""A handover older than the stale age defers; `check_handover: false` ignores it."""
		old = time.time() - 5 * 3600
		os.utime(self.handover, (old, old))
		rc, doc = self.ready()
		self.assertEqual(rc, 1)
		self.assertIn("handover stale", doc["reasons"][0])
		with open(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), "w") as f:
			json.dump({"main_context": {"auto_compact": {"enabled": True, "check_handover": False}}}, f)
		self.assertEqual(self.ready()[0], 0)

	def test_git_operation(self):
		"""A merge in progress (MERGE_HEAD) or an index.lock defers; removing it is READY."""
		git = os.path.join(self.proj, ".git")
		os.makedirs(git)
		marker = os.path.join(git, "MERGE_HEAD")
		with open(marker, "w") as f:
			f.write("0" * 40 + "\n")
		rc, doc = self.ready()
		self.assertEqual(rc, 1)
		self.assertIn("merge in progress", doc["reasons"][0])
		os.remove(marker)
		with open(os.path.join(git, "index.lock"), "w") as f:
			f.write("")
		self.assertIn("git write (index.lock) in progress", self.ready()[1]["reasons"][0])
		os.remove(os.path.join(git, "index.lock"))
		self.assertEqual(self.ready()[0], 0)

	def test_recent_activity(self):
		"""With --transcript a model request younger than idle_seconds defers; an old one is READY; without it the check is skipped."""
		self.assertEqual(self.ready()[0], 0)
		fresh = self.stamped_transcript("fresh", 3)
		rc, doc = self.ready("--transcript", fresh)
		self.assertEqual(rc, 1)
		self.assertIn("last activity", doc["reasons"][0])
		self.assertEqual(self.ready("--transcript", self.stamped_transcript("old", 600))[0], 0)

	def test_require_idle_off_and_bad_option(self):
		"""require_idle false is READY whatever runs; an unknown option exits 2."""
		with open(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), "w") as f:
			json.dump({"main_context": {"auto_compact": {"enabled": True, "require_idle": False}}}, f)
		rc, out, err = self.run_k("master.py", "post", "--from", "x", "hello")
		self.assertEqual(rc, 0, out + err)
		rc, out, err = self.run_k("master.py", "compact-ready")
		self.assertEqual((rc, out.strip()), (0, "compact-ready: READY (require_idle is off)"))
		rc, out, err = self.run_k("master.py", "compact-ready", "--bogus")
		self.assertEqual(rc, 2)
		self.assertIn("usage: master.py compact-ready", err)

	def stamped_transcript(self, name, seconds_ago):
		"""Write a Claude transcript with 310k context whose last request is SECONDS_AGO seconds old; return its path."""
		p = os.path.join(self.tmp, name + ".jsonl")
		ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - seconds_ago))
		rec = {"type": "assistant", "timestamp": ts, "message": {"id": name, "model": "claude-opus-5-5",
		       "usage": {"input_tokens": 100, "cache_read_input_tokens": 309900, "cache_creation_input_tokens": 0, "output_tokens": 50}}}
		with open(p, "w") as f:
			f.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n" + json.dumps(rec) + "\n")
		return p

	def test_hook_deferred_then_ready(self):
		"""At the hard limit the hook prints one `compaction deferred` line while an inbox post is unread, then COMPACT NOW."""
		rc, out, err = self.run_k("master.py", "post", "--from", "agent-x", "report ready")
		self.assertEqual(rc, 0, out + err)
		tp = self.stamped_transcript("big", 600)
		out = self.prompt(tp)
		self.assertIn("compaction deferred: 1 unread inbox post(s)", out)
		self.assertNotIn("COMPACT NOW", out)
		self.assertNotIn("TIME TO COMPACT", out)
		self.assertEqual(self.run_k("master.py", "ack", "2")[0], 0)
		out = self.prompt(tp)
		self.assertIn("COMPACT NOW", out)
		self.assertNotIn("deferred", out)

	def test_hook_recent_activity_defers(self):
		"""The hook passes its transcript: a request seconds ago defers, an old one asks for /compact."""
		self.assertIn("compaction deferred: last activity", self.prompt(self.stamped_transcript("busy", 2)))
		self.assertIn("COMPACT NOW", self.prompt(self.stamped_transcript("quiet", 900)))

	def test_hook_require_idle_off(self):
		"""require_idle false: the hook asks for the compaction at once, even with an unread inbox post."""
		with open(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), "w") as f:
			json.dump({"main_context": {"auto_compact": {"enabled": True, "require_idle": False}}}, f)
		self.assertEqual(self.run_k("master.py", "post", "--from", "x", "hello")[0], 0)
		out = self.prompt(self.stamped_transcript("big2", 2))
		self.assertIn("COMPACT NOW", out)
		self.assertNotIn("deferred", out)

	def test_hook_failed_check_is_ready(self):
		"""A failing readiness check (master.py missing) counts as READY: the compaction is requested."""
		os.remove(os.path.join(self.proj, "session-master-kit", "master.py"))
		self.assertIn("COMPACT NOW", self.prompt(self.stamped_transcript("big3", 2)))


if __name__ == "__main__":
	unittest.main()

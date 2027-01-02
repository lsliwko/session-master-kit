#!/usr/bin/env python3
"""The disk of a queue machine: a folder that does not fit is not sent, a short disk is cleaned and told once, and --only binds on all machines."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as F  # noqa: E402
del sys.path[:2]

if os.name == "nt":
	print("SKIP the job queue tests need POSIX")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

Q = F.load(ROOT)
HUGE = 10 ** 9	# GB: more than any disk


def inbox():
	home = Q.service.home
	try:
		with open(os.path.join(home.STATE, "master-inbox.jsonl"), encoding="utf-8") as f:
			return [json.loads(line)["text"] for line in f]
	except OSError:
		return []


class QueueDisk(unittest.TestCase):
	def test_tree_that_does_not_fit_is_not_sent(self):
		with F.Env(Q) as env:
			runner = env.remote("small", min_disk_gb=HUGE)
			env.machines([runner])
			tree = env.folder("tree")
			with open(os.path.join(tree, "a"), "w") as f:
				f.write("content")
			link = Q.service.Link(runner, Q.store.settings()[1])
			try:
				link.open()
				with self.assertRaisesRegex(Q.service.NoRoom, "GB"):
					link.upload(tree)
				self.assertEqual(os.listdir(os.path.join(runner["work"], "cache")), [])
			finally:
				link.close()

	def test_a_failed_copy_pins_no_file(self):
		with F.Env(Q) as env:
			runner = env.remote("small", min_disk_gb=HUGE)
			env.machines([runner])
			tree, cache = env.folder("tree"), os.path.join(runner["work"], "cache")
			with open(os.path.join(tree, "a"), "w") as f:
				f.write("content")
			link = Q.service.Link(runner, Q.store.settings()[1])
			try:
				link.open()
				sha = Q.service._sha(os.path.join(tree, "a"))
				with open(os.path.join(cache, sha), "w") as f:
					f.write("content")
				with self.assertRaises(Q.service.NoRoom):
					link.upload(tree)
				os.utime(os.path.join(cache, sha), (1, 1))
				link.prune(60)
				self.assertEqual(os.listdir(cache), [])
				link.call("have", shas=["b" * 64])	# missing: the start fails while it copies
				with self.assertRaises(Q.service.Refused):
					link.call("start", run="smk-q-x", files=[["b", "b" * 64, 0o600]], links=[])
				open(os.path.join(cache, "b" * 64), "w").close()
				os.utime(os.path.join(cache, "b" * 64), (1, 1))
				link.prune(60)
				self.assertEqual(os.listdir(cache), [])
			finally:
				link.close()

	def no_room(self, env, *runners, **fields):
		"""The only job after its folder did not fit on the first of RUNNERS."""
		env.machines(list(runners))
		worker = Q.service.Worker(runners[0], Q.store.settings()[1])
		Q.store.update(lambda s: s["jobs"][-1].update(dict(state="copying", machine=runners[0]["name"], run="smk-q-x"), **fields))
		with mock.patch.object(worker.link, "open"), mock.patch.object(worker.link, "prune"), \
		     mock.patch.object(worker.link, "upload", side_effect=Q.service.NoRoom("too big")):
			worker.start_job(Q.store.load()["jobs"][-1])
		return Q.store.load()["jobs"][-1]

	def test_a_machine_without_room_is_asked_again(self):
		with F.Env(Q) as env:
			one, two = env.local("one", tags=["render"]), env.local("two")
			env.machines([one, two])
			tree, store, plan, now = env.folder("tree"), Q.store, Q.plan, time.time()

			def planned():
				state, cfg = store.load(), store.settings()[1]
				look = {n: {"ok": True, "cpus": 4, "mem_free_gb": 8, "mem_total_gb": 8, "disk_free_gb": 90, "load1": 0} for n in ("one", "two")}
				return plan.plan(state, plan.machines(store.settings()[0], state, look, cfg), cfg)["start"]

			self.assertEqual(env.cli("add", "--tree", tree, "--", "true")[0], 0)
			job = self.no_room(env, one, two)
			self.assertEqual((job["state"], job["not"]), ("waiting", []))
			self.assertEqual(planned(), [(job["id"], "two")])
			with mock.patch.object(plan.time, "time", lambda: now + plan.FULL_SECONDS + 5):	# asked again, so it may win now
				self.assertIsNone(plan._no_room(dict(job, disk=None), plan.machines([one], store.load(), {"one": {"ok": True, "cpus": 4, "mem_free_gb": 8, "mem_total_gb": 8, "disk_free_gb": 90, "load1": 0}},
				                                                                    store.settings()[1])[0], store.settings()[1]))
			told = len(inbox())
			self.no_room(env, one, two)
			self.assertEqual(len(inbox()), told)	# told once

			self.assertEqual(env.cli("add", "--tree", tree, "--needs", "render", "--", "true")[0], 0)
			job = self.no_room(env, one, two)	# the other machine lacks what it needs
			self.assertEqual(job["state"], "failed")
			store.action("cancel", store.load()["jobs"][0]["id"])
			store.action("retry", job["id"])
			self.assertEqual(planned(), [(job["id"], "one")])

	def test_short_disk_is_cleaned_oldest_first_and_told_once(self):
		with F.Env(Q) as env:
			runner = env.remote("short", min_disk_gb=HUGE)
			env.machines([runner])
			cache = os.path.join(runner["work"], "cache")
			os.makedirs(cache)
			old, fresh = os.path.join(cache, "a" * 64), os.path.join(cache, "b" * 64)
			for path, age in ((old, 3600), (fresh, 0)):
				with open(path, "w") as f:
					f.write("x")
				os.utime(path, (time.time() - age,) * 2)
			worker = Q.service.Worker(runner, Q.store.settings()[1])
			before = len(inbox())
			try:
				worker.link.open()
				for _ in range(2):
					worker.make_room({"disk_free_gb": 1.0})
					worker.cleaned = 0.0
			finally:
				worker.link.close()
			self.assertEqual((os.path.exists(old), os.path.exists(fresh)), (False, True))
			told = inbox()[before:]
			self.assertEqual(len(told), 1, told)
			self.assertIn("short", told[0])

	def test_only_binds_on_all_machines(self):
		with F.Env(Q) as env:
			env.machines([env.local("big"), env.local("own", last_resort=True)])
			code, output = env.cli("add", "--only", "own", "--background", "--", "true")
			self.assertEqual(code, 0, output)
			self.assertIn("this job waits for these machines alone (own). Use --prefer for a preference.", output)
			self.assertEqual(env.cli("add", "--only", "big", "--background", "--", "false")[0], 0)
			first, second = Q.store.load()["jobs"]
			runners, cfg = Q.store.settings()
			rows = Q.plan.machines(runners, Q.store.load(), {}, cfg)
			self.assertEqual(Q.plan.refused(first, rows), {"big": "not named by --only"})
			self.assertEqual(Q.plan.refused(second, rows), {"own": "not named by --only"})


if __name__ == "__main__":
	unittest.main()

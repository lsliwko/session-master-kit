#!/usr/bin/env python3
"""Stale notes and memos, lost reports and usage, vanished files and repeated work of the base, queue and agent modules.
Usage: python3 -I tests/default/test-kit-repairs-base-queue.py [KIT_ROOT]"""
import json
import math
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(HERE))
Q = fx.load(ROOT)
store, service = Q.store, Q.service
from smk.base import facts_cache, platform_compat as PC, reuse, timefmt  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.jobqueue import agent_job, estimate, metrics, queue_text, starts  # noqa: E402
from smk.agents import closing, overview, review_run, status_files, workflows  # noqa: E402


def put(path, text):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)
	return path


def job(number, state="waiting", **more):
	return dict({"id": number, "state": state, "title": "t", "cpus": 1, "mem_gb": 1, "waiter": {"pid": 1}, "machine": "one",
	             "exit_code": None, "why": None, "started_ts": None, "ended_ts": None, "task": None, "agent": None,
	             "kind": "test", "needs": [], "only": [], "not": [], "minutes": 10, "priority": 0, "after": [], "tree": None,
	             "cwd": ".", "outs": [], "out_to": ".", "retries": 0, "argv": ["true"], "project": "home", "state_dir": ".",
	             "run": None, "attempt": 1, "tries": 0, "lost": 0, "added_ts": 1, "waiting_since": 1, "cancel": False,
	             "offset": 0, "marks": {}}, **more)


class Base(unittest.TestCase):
	def setUp(self):
		self.env = fx.Env(Q).__enter__()
		self.place = self.env.place


class Notes(Base):
	"""The note of a waiter follows the last state written."""

	def interleave(self, first, second):
		"""Run the update SECOND right after the update FIRST has released the queue lock."""
		store.update(lambda s: s.update(jobs=[job(1, "running")]))
		sf = PC.state_files()
		real, done = sf.locked.__exit__, []

		def leave(lock, *exc):
			real(lock, *exc)
			if lock.path.endswith("queue.json.lock") and not done:
				done.append(1)
				second()

		with patch.object(sf.locked, "__exit__", leave):
			first()
		self.assertEqual(done, [1])

	def set(self, **fields):
		return lambda: store.update(lambda s: s["jobs"][0].update(**fields))

	def test_old_update_keeps_the_later_end(self):
		self.interleave(self.set(why="x"), self.set(state="done", exit_code=0))
		self.assertTrue(os.path.exists(store.note_file(1)))

	def test_old_end_is_not_brought_back(self):
		self.interleave(self.set(state="done", exit_code=0), self.set(state="waiting"))
		self.assertFalse(os.path.exists(store.note_file(1)))

	def test_unchanged_update_repairs(self):
		store.update(lambda s: s.update(jobs=[job(1, "done", exit_code=0)]))
		os.remove(store.note_file(1))
		store.update(lambda s: None)
		self.assertTrue(os.path.exists(store.note_file(1)))


class Faults(Base):
	def test_replaced_status_file(self):
		path = put(os.path.join(self.place, "a.md"), "STATUS: DONE    \n")
		old = time.time() - 60
		os.utime(path, (old, old))
		first = PC.latest_agent_status(path)
		put(path + ".new", "STATUS: RUNNING \n")
		os.utime(path + ".new", (old, old))
		os.replace(path + ".new", path)
		self.assertEqual(PC.latest_agent_status(path), PC.latest_agent_status_read(path))
		self.assertNotEqual(PC.latest_agent_status(path), first)

	def test_report_written_meanwhile_is_kept(self):
		copy, there = os.path.join(self.place, "copy"), os.path.join(self.place, "status", "job.md")
		src = put(os.path.join(copy, "job.md"), "STATUS: DONE\n")
		sf = PC.state_files()
		real = sf.write_file

		def late(path, data, *args, **kw):
			put(there, "another report\n")
			return real(path, data, *args, **kw)

		with patch.object(status_files, "_in_copy", lambda root, status: src), patch.object(status_files, "status_dir", lambda key: os.path.dirname(there)), \
				patch.object(status_files.PC, "checked_write_path", lambda p: p), patch.object(sf, "write_file", late):
			with self.assertRaises(FileExistsError):
				status_files.collect_status("job", copy, "job.md", force=True)
		with open(there) as f:
			self.assertEqual(f.read(), "another report\n")

	def test_unreadable_transcript_is_pending(self):
		path = put(os.path.join(self.place, "agent.jsonl"), '{"a": 1}\n')
		at = {}
		with patch("builtins.open", side_effect=PermissionError):
			list(workflows._new_rows(path, at, [100]))
		self.assertTrue(at.get("behind"))
		self.assertEqual(list(workflows._new_rows(path, at, [100])), [{"a": 1}])
		self.assertFalse(at["behind"])
		missing = {}
		list(workflows._new_rows(path + ".gone", missing, [100]))
		self.assertFalse(missing.get("behind"))

	def test_budget_is_a_limit(self):
		path = put(os.path.join(self.place, "agent.jsonl"), '{"a": 1}\n' * 3)
		at, budget = {}, [1]
		self.assertEqual(list(workflows._new_rows(path, at, budget)), [])
		self.assertEqual(budget, [0])
		self.assertTrue(at["behind"])
		self.assertEqual(len(list(workflows._new_rows(path, at, [1000]))), 3)

	def test_facts_cache_memory_limit(self):
		facts_cache.use(self.place)
		st = os.stat(put(os.path.join(self.place, "f"), "x"))
		os.utime(os.path.join(self.place, "f"), (1, 1))
		st = os.stat(os.path.join(self.place, "f"))
		with patch.object(facts_cache, "LIMIT", 30), patch.dict(facts_cache._KINDS, clear=True):
			with facts_cache.on():
				for n in range(50):
					facts_cache.fact("k", str(n), st, lambda: "v", str)
			entries = next(iter(facts_cache._KINDS.values()))[1]
			self.assertEqual(list(entries), [str(n) for n in range(20, 50)])
		facts_cache.use(None)

	def test_deeply_nested_line(self):
		path = put(os.path.join(self.place, "s.jsonl"), '{"a": 1}\n{"b": %s%s}\n{"a": 2}\n' % ("[" * 200000, "]" * 200000))
		self.assertEqual(reuse.jsonl_rows(path), [{"a": 1}, {"a": 2}])

	def test_last_moment_of_a_step(self):
		db = metrics.Store(os.path.join(self.place, "m.sqlite"))
		start = 1_700_000_000 - 1_700_000_000 % metrics.BUCKET
		db.tidied = start + metrics.BUCKET
		db.add("one", start + metrics.BUCKET - 0.0005, {"ok": True, "busy": 0.5}, {})
		self.assertEqual(db.rows("one", start, start, "five")[0][1].get("busy"), 0.5)
		db.close()

	def test_plan_leaves_stored_jobs(self):
		waiting = {"id": 1, "state": "waiting", "after": [], "class": "main", "priority": 0, "waiting_since": 0, "cpus": 1, "mem_gb": 1,
		           "only": [], "not": [], "needs": [], "kind": "test", "title": "t", "command": ["true"], "project": "p"}
		state = {"jobs": [waiting]}
		before = dict(waiting)
		cfg = dict(store.DEFAULTS, require_why_main=[])
		Q.plan.plan(state, [], cfg, now=10.0)
		self.assertEqual(waiting, before)

	def test_metrics_change_is_published(self):
		block = {"runners": [{"name": "one", "local": True}], "metrics": {"enabled": True}}
		saved = service.publish(block, store.own_settings(block), None)
		block["metrics"] = {"enabled": False}
		saved = service.publish(block, store.own_settings(block), saved)
		self.assertEqual(store.read("runners.json")["metrics"], {"enabled": False})
		with patch.object(store, "write", side_effect=AssertionError("unchanged")):
			service.publish(block, store.own_settings(block), saved)

	def test_confirmed_start_drops_the_warning(self):
		entry = job(1, "copying", run="r", offset=0, unsure=True, why="could not start" + service.HELD, cancel=False, outs=[], tries=0,
		            retries=0, waiter=None)
		store.update(lambda s: s.update(jobs=[entry]))
		worker = service.Worker({"name": "one", "local": True}, dict(store.DEFAULTS))
		row = {"state": "running", "offset": 0, "data": "", "result": None}
		with patch.object(worker.link, "call", lambda *a, **k: {"runs": {"r": row}}):
			worker.follow(store.load()["jobs"][0])
		got = store.load()["jobs"][0]
		self.assertEqual((got["state"], got["why"]), ("running", None))

	def test_every_task_reaches_the_launcher(self):
		row = {"task": 3, "start": {"job": "j", "tasks": [3, 5]}}
		self.assertEqual(agent_job._environment(row)["TASK"], "3,5")
		self.assertEqual(agent_job._environment({"task": 3, "start": {"job": "j"}})["TASK"], "3")

	def test_reminder_without_a_task_number(self):
		with patch.object(agent_job, "_master", lambda: None), patch.object(agent_job, "_ready", lambda: {}):
			with self.assertRaises(ValueError):
				agent_job.remind(["text", "--when", "quiet", "--task", ","])

	def test_saved_figures_only_for_the_look_itself(self):
		"""The look at a provider asks no provider program; a probe of another thread at that moment still may."""
		quota, seen = starts.submod("provider_quota"), []

		def probe(*_args, **_options):
			other = threading.Thread(target=lambda: seen.append(quota.cache_only()))
			other.start()
			other.join()
			seen.append(quota.cache_only())
			return {"status": "ok"}

		with patch.object(quota, "probe_provider_quota", probe), patch.object(quota, "provider_usable", lambda *_a, **_o: (True, "")), \
				patch.dict(os.environ, {"SMK_QUOTA_CACHE_ONLY": ""}):
			self.assertIsNone(starts.provider_block("claude", {}, None, {"min_quota_pct": 0}))
			self.assertEqual((seen, quota.cache_only()), ([False, True], False))

	def test_vanished_status_file(self):
		path = put(os.path.join(self.place, "a.md"), "x\n")
		rows = [{"kind": "agent", "agent": n, "tasks": [], "added": "2000-01-01 00:00:00", "status": "a.md"} for n in ("first", "second")]

		def gone(entry):
			return os.path.join(self.place, "gone.md") if entry["agent"] == "first" else path

		os.utime(path, (1, 1))
		exists = os.path.exists
		with patch.object(overview.running, "read_procs", lambda: rows), patch.object(overview.registry.execution, "may_run", lambda e: True), \
				patch.object(overview.registry, "agent_state", lambda e: "RUNNING"), patch.object(status_files, "status_abspath", gone), \
				patch.object(overview.os.path, "exists", lambda p: str(p).endswith("gone.md") or exists(p)), \
				patch.object(overview, "agent_live_signs", lambda *a: False):
			found = overview.agents_stalled(1)
		self.assertIn("second", [row[0] for row in found])

	def test_refused_half_is_queued_again(self):
		asked, answers = [], iter(["", "no room", ""])

		def queue(name, path):
			asked.append(name)
			return next(answers)

		with patch.object(review_run.home, "STATE", self.place), patch.object(review_run, "joint", lambda brief: (1, ["a", "b"], None)), \
				patch.object(review_run, "sizes", lambda *a: ({}, {})), patch.object(review_run, "part_brief", lambda *a: "brief"), \
				patch.object(review_run, "verdict", lambda *a: ("overrun", "too long")):
			settle = lambda: review_run.settle(job="r", run="1", brief="", work=self.place, tasks=[1], provider="p", model="m",
			                                   overrun=True, status_path=None, queue=queue)
			settle()
			second = settle()
			third = settle()
		self.assertEqual(asked, ["r-a", "r-b", "r-b"])
		self.assertNotIn("Part r-a", second)
		self.assertIn("queued before", third)

	def test_one_reminder_for_one_crossing(self):
		faults = put(os.path.join(self.place, "faults.md"), "# x\n")
		review_run.reminder(faults, 10, 100, now=1000)
		sf = PC.state_files()
		real, other = sf.update_json, []

		def late(path, change, *args, **kw):
			if not other:
				other.append(None)
				other[0] = review_run.reminder(faults, 60, 100, now=1001)
			return real(path, change, *args, **kw)

		with patch.object(sf, "update_json", late):
			mine = review_run.reminder(faults, 60, 100, now=1001)
		self.assertEqual([bool(other[0]), bool(mine)], [True, False])


class Closing(Base):
	def candidates(self, names):
		return lambda: [(n, os.path.join(self.place, n + ".md"), ["quiet"]) for n in names]

	def test_age_must_be_finite(self):
		put(os.path.join(self.place, "a.md"), "x\n")
		with patch.object(closing, "close_candidates", self.candidates(["a"])):
			with self.assertRaises(KitError):
				closing.close_all("r", float("nan"), dry=True)

	def test_moved_file_does_not_stop_the_batch(self):
		put(os.path.join(self.place, "b.md"), "x\n")
		with patch.object(closing, "close_candidates", self.candidates(["a", "b"])):
			self.assertEqual(closing.close_all("r", 0, dry=True), 1)

	def test_finished_meanwhile_is_not_counted(self):
		with patch.object(closing, "close_status", lambda *a: False):
			self.assertFalse(closing._close_one("a", "p", ["w"], "r", False))


class Unchanged(Base):
	"""Less work, the same result."""

	def test_speed_ratio_once_per_pair(self):
		rows = {"p|c|a": [[10, 0]], "p|c|b": [[20, 0]]}
		kept = estimate.Snapshot(rows)
		self.assertEqual(estimate.speed_ratio(kept, "a", "b"), estimate.speed_ratio(rows, "a", "b"))
		with patch.object(estimate, "_median", side_effect=AssertionError("again")):
			self.assertEqual(estimate.speed_ratio(kept, "a", "b"), 0.5)

	def test_minute_stamps(self):
		for text in ("2024-02-29T23:59", "2023-02-29T10:00", "2024-01-01T24:00", "2024-1-1T1:00", "2024-01-01t10:00", "0000-01-01T00:00"):
			try:
				from datetime import datetime, timezone
				want = datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp()
			except ValueError:
				want = None
			self.assertEqual(timefmt.parse_utc(text, "%Y-%m-%dT%H:%M"), want, text)

	def test_queue_text(self):
		queue_text.keep()	# the service's way: without it the text is that of json itself
		self.addCleanup(queue_text.drop)
		for size in (1, 5000):
			state = {"jobs": [{"id": 1, "x": "y" * size}]}
			for _ in range(2):
				self.assertEqual(queue_text.encode(state), json.dumps(state))
			state["jobs"][0]["x"] = "z" * size
			self.assertEqual(queue_text.encode(state), json.dumps(state))

	def test_registry_index(self):
		facts = starts.Facts({})
		rows = [{"agent": "a", "n": 1}]
		with patch.object(starts.agent_asks, "rows", lambda: rows):
			self.assertEqual([facts.entry("a"), facts.entry("a"), facts.entry("b")], [rows[0], rows[0], None])
		new = [{"agent": "b"}]
		with patch.object(starts.agent_asks, "rows", lambda: new):
			self.assertEqual([facts.entry("a"), facts.entry("b")], [None, new[0]])


if __name__ == "__main__":
	unittest.main(verbosity=1)

#!/usr/bin/env python3
"""What the job queue keeps free: the file cache of a machine within its size, the work a job declared ended with an evicted,
cancelled or timed out attempt, and the place of a reservation whose waiting process has ended.
Usage: python3 -I tests/default/test-kit-queue-care.py [KIT_ROOT]"""
import io
import os
import signal
import subprocess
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
store, service = Q.store, Q.service
from smk.jobqueue import agent_care as care  # noqa: E402
DEAD = {"pid": 99999999, "start": "x"}
HOLD = ("env", "QUEUE_HOLD=1", "true")


def put(cache, name, age, size=1000):
	path = os.path.join(cache, name * 64)
	with open(path, "wb") as f:
		f.write(b"x" * size)
	os.utime(path, (time.time() - age,) * 2)
	return path


class Cache(unittest.TestCase):
	def test_size_limit_removes_the_oldest_use_and_keeps_the_copy_under_way(self):
		with F.Env(Q) as env:
			runner = env.remote("small", cache_gb=2500 / 2 ** 30)
			env.machines([runner])
			cache = os.path.join(runner["work"], "cache")
			os.makedirs(cache)
			asked, older, newer, last = put(cache, "a", 9000), put(cache, "b", 8000), put(cache, "c", 7000), put(cache, "d", 0)
			link = service.Link(runner, store.settings()[1])
			try:
				link.open()
				link.call("have", shas=["a" * 64])	# touched and pinned until the run is made
				os.utime(asked, (time.time() - 9000,) * 2)	# a copy which takes long
				link.prune(60)
			finally:
				link.close()
			self.assertEqual([os.path.exists(p) for p in (asked, older, newer, last)], [True, False, False, True])

	def test_without_a_setting_a_quarter_of_the_disk_and_every_start_prunes(self):
		with F.Env(Q) as env:
			runner = env.remote("plain")
			env.machines([runner])
			cache = os.path.join(runner["work"], "cache")
			os.makedirs(cache)
			kept = put(cache, "a", 9000)
			link = service.Link(runner, store.settings()[1])
			try:
				link.open()
				link.prune(60)
			finally:
				link.close()
			self.assertTrue(os.path.exists(kept))
			runner["cache_gb"] = 1 / 2 ** 30
			env.machines([runner])
			self.assertEqual(env.cli("add", "--", "true")[0], 0)
			worker = service.Worker(runner, store.settings()[1])
			try:
				worker.round()
				service.dispatch({"plain": worker}, store.settings()[1])
				self.assertTrue(worker.starts)
				put(cache, "a", 9000)
				worker.start_job(worker.starts.pop(0))
			finally:
				worker.link.close()
			self.assertFalse(os.path.exists(kept))


class Ends(unittest.TestCase):
	def job(self, env, argv=HOLD, **fields):
		env.machines([env.local("box")])
		self.assertEqual(env.cli("add", "--", *argv)[0], 0)
		number = store.load()["jobs"][-1]["id"]
		store.update(lambda s: store.job(s, number).update(dict(state="running", machine="box", run="smk-q-x-%d" % number,
		                                                        started_ts=time.time(), started_mono=time.monotonic()), **fields))
		return number

	def one(self, number):
		return store.job(store.load(), number)

	def test_every_end_but_done_hands_the_declared_work_to_its_machine(self):
		with F.Env(Q) as env:
			for name, change, ended in (
					("cancelled", lambda j: store.finish(j, "cancelled"), True),
					("timed out", lambda j: store.finish(j, "failed", 1, "time limit"), True),
					("evicted", lambda j: service._evicted(j, "evicted: no memory"), True),
					("done", lambda j: store.finish(j, "done", 0), False),
					("finished by its program", lambda j: (j.update(end_code=1), store.finish(j, "cancelled")), False),
					("failed on its own", lambda j: store.finish(j, "failed", 2, "exit code 2"), False),
					("lost once", lambda j: service._lose(j, "lost", {"lost_max": 3}), True),
					("lost for good", lambda j: service._lose(j, "lost", {"lost_max": 0}), True)):
				number = self.job(env)
				self.assertEqual(env.cli("works", str(number), "pgid:4321")[0], 0)
				store.update(lambda s: change(store.job(s, number)))
				self.assertEqual([r[:2] for r in self.one(number).get("end_works") or ()], [["box", "pgid:4321"]] if ended else [], name)
				if not ended:	# its own program ended it: another attempt has nothing to end
					store.action("retry", number)
					self.assertEqual(self.one(number).get("end_works") or [], [], name)

	def test_work_on_another_machine_is_declared_with_its_name(self):
		with F.Env(Q) as env:
			number = self.job(env, ("true",))
			env.machines([env.local("box"), env.local("far")])
			self.assertNotEqual(env.cli("works", str(number), "pgid:4321")[0], 0)	# holds no place
			self.assertNotEqual(env.cli("works", str(number), "gone/pgid:4321")[0], 0)
			self.assertEqual(env.cli("works", str(number), "far/pgid:4321")[0], 0)
			self.assertEqual([r[:2] for r in self.one(number)["started"]], [["far", "pgid:4321"]])

	def test_the_machine_ends_the_declared_group_and_what_left_it(self):
		with F.Env(Q) as env:
			runner = env.remote("box")
			env.machines([runner])
			lead, child = self.group()
			link = service.Link(runner, store.settings()[1])
			try:
				link.open()
				# declared before this group began: the number was taken again, so it stays
				self.assertFalse(link.call("end", name="pgid:%d" % lead.pid, age=3600)["left"])
				self.assertIsNone(lead.poll())
				number = self.job(env)
				# declared a moment after the group began, further than the two clock readings can be apart
				store.update(lambda s: store.job(s, number).update(end_works=[["box", "pgid:%d" % lead.pid, time.time() + 1]]))
				worker = service.Worker(runner, store.settings()[1])
				worker.link = link
				worker.end_left(store.load()["jobs"])
			finally:
				link.close()
			lead.wait(10)
			self.assertTrue(F.gone(child))
			self.assertEqual(self.one(number)["end_works"], [])


	def group(self):
		"""(leader of a new process group, process id of its child, which has a session of its own as a runner of tests does)."""
		code = ("import subprocess,sys,time\n"
		        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
		        "print(c.pid, flush=True)\ntime.sleep(60)")
		lead = subprocess.Popen([sys.executable, "-I", "-c", code], start_new_session=True, stdout=subprocess.PIPE, text=True)
		self.addCleanup(lead.wait)
		self.addCleanup(lead.stdout.close)
		self.addCleanup(lead.kill)
		child = int(lead.stdout.readline())
		self.addCleanup(end, child, care._processes(child).get(child))
		return lead, child

	def test_a_name_used_again_belongs_to_the_later_attempt(self):
		with F.Env(Q) as env:
			runner = dict(env.remote("box"), containers=env.containers({}))
			env.machines([runner])
			number, now = self.job(env), time.time()
			env.containers({"work": now - 50, "work-1": now - 40, "work-late": now - 5, "work-none": None, "workshop": now - 50})
			store.update(lambda s: store.job(s, number).update(end_works=[["box", "work", now - 45, now - 20]]))
			worker = service.Worker(runner, store.settings()[1])
			try:
				worker.link.open()
				worker.end_left(store.load()["jobs"])
				self.assertEqual(sorted(env.containers()), ["work", "work-1", "work-late", "work-none", "workshop"])	# one has no time: none is guessed
				env.containers({"work": now - 50, "work-1": now - 40, "work-late": now - 5, "workshop": now - 50})
				other = self.job(env, started_ts=now - 42)	# it runs since before the end and has declared one of them
				store.update(lambda s: store.job(s, other).update(started=[["box", "work-1", now - 1]]))
				worker.end_left(store.load()["jobs"])
			finally:
				worker.link.close()
			self.assertEqual(sorted(env.containers()), ["work-1", "work-late", "workshop"])
			self.assertEqual(self.one(number)["end_works"], [])

	def test_a_group_that_an_attempt_declares_again_stays(self):
		with F.Env(Q) as env:
			runner = env.remote("box")
			env.machines([runner])
			lead, _ = self.group()
			name = "pgid:%d" % lead.pid
			old, new = self.job(env), self.job(env)
			store.update(lambda s: (store.job(s, old).update(end_works=[["box", name, time.time(), time.time()]]),
			                        store.job(s, new).update(started=[["box", name, time.time()]])))
			worker = service.Worker(runner, store.settings()[1])
			try:
				worker.link.open()
				worker.end_left(store.load()["jobs"])
			finally:
				worker.link.close()
			self.assertIsNone(lead.poll())
			self.assertEqual(self.one(old)["end_works"], [])

	def test_an_ended_job_stays_until_its_work_is_ended(self):
		with F.Env(Q) as env:
			cfg = dict(store.settings()[1], keep_jobs=0)
			for days, kept in ((1, True), (store.LEFT_DAYS + 1, False)):
				number = self.job(env)
				store.update(lambda s: store.job(s, number).update(state="cancelled", ended_ts=1.0, end_works=[["far", "x", 1.0, time.time() - days * 86400]]))
				store.update(lambda s: store.tidy(s, cfg))
				self.assertEqual(self.one(number) is not None, kept, days)

	def test_a_fault_of_the_clean_up_does_not_close_the_machine(self):
		with F.Env(Q) as env:
			runner = env.remote("box")
			env.machines([runner])
			worker = service.Worker(runner, store.settings()[1])
			with mock.patch.object(worker, "end_left", side_effect=service.Refused("no process list")), mock.patch("builtins.print"):
				try:
					worker.round()
				finally:
					worker.link.close()
			self.assertTrue(worker.look["ok"], worker.look)

	def test_work_that_cannot_be_ended_is_told_after_a_day(self):
		with F.Env(Q) as env:
			runner, told, lines = env.remote("box"), [], []
			env.machines([runner])
			number = self.job(env)
			worker = service.Worker(runner, store.settings()[1])
			answers = {"clock": {"now": time.time()}, "end": {"left": True, "why": "no answer of the program"}}
			with mock.patch.object(worker.link, "call", lambda op, *a, **k: answers[op]), mock.patch("builtins.print", lambda *a, **k: lines.append(a[0])), mock.patch.object(service, "_post", told.append):
				for ago, left in ((3600, 1), (3600, 1), (90000, 0)):	# declared long before the end of the attempt: the end counts
					store.update(lambda s: store.job(s, number).update(end_works=[["box", "x", time.time() - 100000, time.time() - ago]]))
					worker.end_left(store.load()["jobs"])
					self.assertEqual(len(self.one(number)["end_works"]), left)
			self.assertEqual((len(told), len(lines)), (1, 1))	# one line at once, one message after a day
			self.assertIn("no answer of the program", lines[0])



def end(pid, row):
	"""End the process PID when it still is the one of ROW."""
	if row:
		care._signal(pid, care._processes(pid).get(pid, row)[:2] + row[2:], signal.SIGKILL)


class Replaced(unittest.TestCase):
	"""Containers of the name `work`, on a simulated container program."""
	job = Ends.job

	def test_a_request_that_arrives_late_spares_what_was_made_after_the_end(self):
		"""The attempt ended 10 seconds before the request was written, another one made its container 8 seconds before; it is read 4 seconds later."""
		now, answers = time.time(), []
		clock = mock.Mock(wraps=time, time=lambda: now + 4)

		def call(op, *_a, containers=None, **fields):
			if op == "clock":
				return {"now": now}
			fields.pop("live")
			with mock.patch.object(care, "time", clock):
				answers.append(self.ended({"a1": ("work", now - 60), "b2": ("work-new", now - 8)}, **{k: fields[k] for k in ("ended", "now") if k in fields}))
			return {"left": False}
		with F.Env(Q) as env:
			runner = env.remote("box")
			env.machines([runner])
			number = self.job(env)
			store.update(lambda s: store.job(s, number).update(end_works=[["box", "work", now - 50, now - 10]]))
			worker = service.Worker(runner, store.settings()[1])
			with mock.patch.object(worker.link, "call", call), mock.patch.object(service.time, "time", lambda: now):
				worker.end_left(store.load()["jobs"])
		self.assertEqual(answers, [("", ["b2"])])

	def ended(self, rows, meanwhile=None, **times):
		"""(answer of end_named, the ids that are left) for the containers ROWS {id: (name, time)}, which become MEANWHILE once their times are told."""
		state = {"rows": rows}

		def run(argv, **_):
			rows, out = state["rows"], []
			if argv[1] == "ps":
				out = ["%s %s" % (number, row[0]) for number, row in rows.items()]
			elif argv[1] == "inspect":
				made = {number: care.time.strftime("%Y-%m-%dT%H:%M:%SZ", care.time.gmtime(row[1])) for number, row in rows.items()}
				out = ['"%s" "%s" "0001-01-01T00:00:00Z"' % (n, made[n]) for n in argv[6:]]
				state["rows"] = rows if meanwhile is None else meanwhile
			else:
				state["rows"] = {n: row for n, row in rows.items() if not {n, row[0]} & set(argv[3:])}	# rm takes an id or a name
			return subprocess.CompletedProcess(argv, 0, "\n".join(out), "")
		with mock.patch.object(care.subprocess, "run", run):
			return care.end_named("work", 100, "program", **times), sorted(state["rows"])

	def test_a_later_container_of_the_same_name_stays(self):
		now = time.time()
		self.assertEqual(self.ended({"a1": ("work", now - 90)}, {"b2": ("work", now)}, ended=50), ("", ["b2"]))

	def test_a_time_between_two_clock_readings_is_not_judged(self):
		now = 1000000
		for made, slack, left in ((now - 53, 2, []), (now - 49, 2, ["a1"]), (now - 47, 2, ["a1"]), (now - 51, 0, [])):
			answer, ids = self.ended({"a1": ("work", made)}, ended=50, now=now, slack=slack)
			self.assertEqual((ids, "cannot be told" in answer), (left, made == now - 49), made)


class Groups(unittest.TestCase):
	"""Whose a process group is, on simulated process lists {pid: (parent, group, age, start)}."""
	job, one = Ends.job, Ends.one

	def ended(self, *looks, age=30, seen=None, moment=None, slack=0):
		"""(answer of _of_group for the group 900, the signals sent): each look sees the next of LOOKS, the last one again and again. MOMENT: what
		the reading at the moment of a signal gives instead of the last look."""
		sent, looks, clock, last = [], list(looks), iter(range(1000)), {}

		def processes(only=None):
			if only is None:
				last["rows"] = looks.pop(0) if len(looks) > 1 else looks[0]
				return last["rows"]
			rows = last["rows"] if moment is None else moment
			return {pid: row for pid, row in rows.items() if pid == only}
		with mock.patch.object(care, "_processes", processes), mock.patch.object(care, "_handle", lambda pid: None), \
		     mock.patch.object(care.os, "kill", lambda pid, number: sent.append((pid, number))), \
		     mock.patch.object(care.time, "monotonic", lambda: next(clock)), mock.patch.object(care.time, "sleep", lambda s: None):
			return care._of_group(900, age, 1, seen, slack), sent

	def test_young_members_without_their_leader(self):
		young = {901: (1, 900, 3, 100)}
		doubt = ("whether the process group 900 is the declared one cannot be told", [])
		self.assertEqual(self.ended(young, {}), doubt)
		self.assertEqual(self.ended(young, {}, seen={"901": 100}), ("", [(901, 15)]))
		self.assertEqual(self.ended(young, {}, seen={"901": 50}), doubt)	# another process with that number
		self.assertEqual(self.ended({900: (1, 900, 29, 100)}, {}, slack=2), doubt)	# its leader began between two clock readings

	def test_a_number_taken_again_is_another_group(self):
		self.assertEqual(self.ended({900: (1, 900, 3, 100), 901: (900, 900, 2, 101)}), ("", []))
		self.assertEqual(self.ended({900: (1, 900, 28.5, 100)}), ("", []))

	def test_the_second_signal_reaches_the_same_process_only(self):
		old, other = {900: (1, 900, 40, 100), 901: (900, 901, 5, 135)}, {900: (1, 900, 0, 140), 901: (1, 901, 5, 135)}
		self.assertEqual(self.ended(old, other, {}), ("", [(900, 15), (901, 15), (901, 9)]))

	def test_a_number_taken_again_within_a_second_gets_no_signal(self):
		one, again = {900: (1, 900, 40, 100), 901: (900, 901, 5, 135)}, {901: (1, 950, 4.2, 135.8)}
		self.assertEqual(self.ended(one, again), ("", [(900, 15), (901, 15)]))
		self.assertEqual(self.ended(one, {901: (1, 901, 4.2, 135.8)}), ("", [(900, 15), (901, 15)]))	# in a group of the same number
		self.assertEqual(self.ended(one, {}, moment=again), ("", []))	# taken between the look and the signal
		self.assertEqual(self.ended(one, {}, moment={900: (1, 950, 40, 100), 901: (900, 950, 5, 135)}), ("", []))	# in another group by now

	def test_a_process_that_changed_its_group_stays_and_is_named(self):
		one, moved = {900: (1, 900, 40, 100), 901: (900, 901, 5, 135)}, {901: (1, 950, 6, 135)}
		self.assertEqual(self.ended(one, moved), ("processes 901 stay: now in another group", [(900, 15), (901, 15)]))

	def test_two_looks_give_one_start(self):
		proc = subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE)
		self.addCleanup(proc.stdin.close)
		self.addCleanup(proc.wait)
		self.addCleanup(proc.kill)
		row = care._processes()[proc.pid]
		self.assertEqual(care._processes(proc.pid)[proc.pid][3], row[3])
		self.assertEqual(row[:2], (os.getpid(), os.getpgid(proc.pid)))
		self.assertLess(abs(row[2]), 60)
		care._signal(proc.pid, (*row[:3], row[3] + 0.8), signal.SIGKILL)
		care._signal(proc.pid, (row[0], row[1] + 1, *row[2:]), signal.SIGKILL)
		self.assertIsNone(proc.poll())
		care._signal(proc.pid, row, signal.SIGKILL)
		self.assertEqual(proc.wait(10), -signal.SIGKILL)

	def test_a_look_that_cannot_tell_is_no_proof_for_the_signals(self):
		"""The leader began between the two clock readings around the declaration: watch and end of one round send nothing."""
		rows, sent = {900: (1, 900, 29, 971)}, []
		with F.Env(Q) as env:
			runner = env.remote("box")
			env.machines([runner])
			number = self.job(env)
			now = time.time()
			store.update(lambda s: store.job(s, number).update(end_works=[["box", "pgid:900", now - 30, now - 29.6]]))
			worker = service.Worker(runner, store.settings()[1])
			clock = mock.Mock(wraps=time, time=lambda: now, monotonic=iter([1.0, 3.0]).__next__)

			def call(op, *_a, **fields):
				if op == "clock":
					return {"now": now}
				if op == "watch":
					return {"groups": care.look_at(fields["groups"], fields["seen"], now, fields["slack"])}
				why = care.end_named(fields["name"], fields["age"], None, 0, seen=fields["seen"], now=now, slack=fields["slack"])
				return {"left": bool(why), "why": why}
			with mock.patch.object(care, "_processes", lambda only=None: rows), mock.patch.object(care, "_signal", lambda *a: sent.append(a)), \
			     mock.patch.object(care.time, "time", lambda: now), mock.patch.object(service, "time", clock), \
			     mock.patch.object(worker.link, "call", call), mock.patch("builtins.print"):
				worker.end_left(store.load()["jobs"])
			self.assertEqual((sent, worker.groups), ([], {}))
			self.assertEqual(len(self.one(number)["end_works"]), 1)

	def test_a_group_that_was_left_takes_no_newcomer(self):
		"""The proven member went to another group and stays; a later process of the number gets no signal."""
		one = {900: (1, 900, 40, 100), 901: (900, 901, 5, 135)}
		moved, later = {901: (1, 950, 6, 135)}, {901: (1, 950, 6, 135), 902: (1, 900, 0, 141)}
		answer, sent = self.ended(one, moved, later)
		self.assertNotIn(902, [pid for pid, _ in sent], answer)

	def test_what_starts_meanwhile_ends_too(self):
		self.assertEqual(self.ended({900: (1, 900, 40, 100)}, {902: (1, 900, 0, 140)}, {}),
		                 ("", [(900, 15), (902, 9)]))

	def test_an_ended_new_leader_of_the_number_takes_no_signal(self):
		"""The held leader left, its number was taken again and the new leader has ended too: what that one started stays."""
		old = {900: ("S", 1, 50)}
		looks = [old, {900: ("Z", 1, 699), 902: ("S", 1, 699)}, {}]
		now, sent = [old], []

		def listed(path):
			now[0] = looks.pop(0) if looks else {}
			return [str(pid) for pid in now[0]]

		def opened(name, *a, **k):
			if name == "/proc/uptime":
				return io.StringIO("700 0")
			pid = int(name.split("/")[2])
			state, parent, start = now[0][pid]
			return io.StringIO("%d (x) %s %d 900 %s%d" % (pid, state, parent, "0 " * 16, start * 100))
		with mock.patch.object(care.os.path, "exists", lambda p: True), mock.patch.object(care.os, "listdir", listed), \
		     mock.patch.object(care.os, "sysconf", lambda n: 100, create=True), mock.patch("builtins.open", opened), \
		     mock.patch.object(care, "_handle", lambda pid: None), mock.patch.object(care.os, "kill", lambda pid, number: sent.append(pid)):
			care._of_group(900, 35, 0)
		self.assertEqual(sent, [900])

	def test_a_look_carries_the_group_on(self):
		def look(age, seen, rows):
			with mock.patch.object(care, "_processes", lambda only=None: rows):
				return care.look_at({"900": age}, seen)
		seen = look(20, {}, {900: (1, 900, 40, 100), 901: (900, 900, 1, 139)})
		seen = look(32, seen, {901: (1, 900, 13, 139), 902: (901, 900, 1, 151)})	# the leader has ended
		self.assertEqual(seen, {"900": {"901": 139, "902": 151}})
		self.assertEqual(look(90, {}, {903: (1, 900, 5, 300)}), {})
		self.assertEqual(look(90, seen, {900: (1, 900, 5, 300)}), {})

	def test_a_process_name_of_any_bytes(self):
		def opened(name, *a, **k):
			data = b"123.0 0" if "uptime" in name else b"999 (bad\xff) S 1 999 " + b"0 " * 20
			return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors=k.get("errors"))
		with mock.patch.object(care.os.path, "exists", lambda p: True), mock.patch.object(care.os, "listdir", lambda p: ["999"]), \
		     mock.patch.object(care.os, "sysconf", lambda n: 100, create=True), mock.patch("builtins.open", opened):
			self.assertEqual(care._processes(), {999: (1, 999, 123.0, 0.0)})

	def test_times_of_container_programs(self):
		for text, want in (("2026-01-02T03:04:05.5Z", 1767323045.5), ("2026-01-02T05:04:05+02:00", 1767323045.0), ("2026-01-02 03:04:05.123456789 +0000 UTC", 1767323045.123456789),
		                   ("yesterday", None), (None, None)):
			self.assertEqual(care._stamp(text), want, text)


class DeadPlaces(unittest.TestCase):
	job, one = Ends.job, Ends.one

	def sleeper(self):
		proc = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
		self.addCleanup(proc.wait)
		self.addCleanup(proc.kill)
		return proc, {"pid": proc.pid, "start": store.PC.lock_process_start(proc.pid), "host": service.waiters.here()}

	def look(self):
		service.dispatch({}, store.settings()[1])

	def test_a_reservation_whose_waiter_ended_gives_its_place_back(self):
		with F.Env(Q) as env:
			proc, waiter = self.sleeper()
			number = self.job(env, waiter=waiter)
			# long after its start, as after a sleep of the computer or a restart of the service
			def age(state):
				row = store.job(state, number)
				row["started_ts"] = time.time() - 3000
				row.pop("started_mono", None)
			store.update(age)
			self.look()
			self.assertFalse(self.one(number)["cancel"])
			proc.kill()
			proc.wait()
			self.look()
			self.assertTrue(self.one(number)["cancel"] and self.one(number)["abandoned"])

	def test_a_waiter_that_nobody_reaped_has_ended(self):
		with F.Env(Q) as env:
			_, waiter = self.sleeper()
			number = self.job(env, waiter=waiter)
			with mock.patch.object(store.PC, "pid_zombie", lambda pid: pid == waiter["pid"]):
				self.look()
			self.assertTrue(self.one(number)["cancel"])

	def test_who_is_never_cut_off(self):
		with F.Env(Q) as env:
			_, living = self.sleeper()
			for name, argv, fields in (("another waiter lives", HOLD, {"waiter": DEAD, "others": [living]}),
			                           ("no waiter recorded", HOLD, {"waiter": None}),
			                           ("not a reservation", ("true",), {"waiter": DEAD})):
				number = self.job(env, argv, **fields)
				self.look()
				self.assertFalse(self.one(number)["cancel"], name)
			with mock.patch.object(store.PC, "lock_process_start", return_value=None):	# the system does not tell
				number = self.job(env, waiter=living)
				self.look()
				self.assertFalse(self.one(number)["cancel"])

	def test_the_same_number_in_another_namespace_is_another_waiter(self):
		with F.Env(Q) as env:
			number = self.job(env, waiter=dict(DEAD, host="elsewhere"))
			log = store.log_file(number)
			store.update(lambda s: service.waiters.add(store.job(s, number), dict(DEAD, host=service.waiters.here()), log))
			self.look()
			self.assertFalse(self.one(number)["cancel"])
			self.assertNotEqual(*(service.waiters.beat_file(log, dict(DEAD, host=h)) for h in ("elsewhere", service.waiters.here())))

	def test_a_retry_does_not_end_by_the_waiters_of_the_first_run(self):
		with F.Env(Q) as env:
			number = self.job(env, waiter=DEAD, others=[DEAD])
			store.update(lambda s: store.finish(store.job(s, number), "cancelled"))
			store.action("retry", number)
			self.look()
			self.assertEqual(self.one(number)["state"], "waiting")

	def test_a_repeatable_place_stays_while_any_waiter_lives(self):
		with F.Env(Q) as env:
			_, living = self.sleeper()
			for others, bound in (([living], True), ([dict(DEAD, host="elsewhere")], True), ([], False)):
				number = self.job(env, waiter=DEAD, others=others, repeatable=True)
				self.assertIs(store.bound(self.one(number), store.settings()[1]), bound, others)

	def test_signs_of_life_nobody_asks_for_are_forgotten(self):
		seen, clock = service.waiters._SEEN, [1000.0]
		seen.clear()
		with mock.patch.object(service.waiters.time, "monotonic", lambda: clock[0]):
			for number in range(5):
				service.waiters.gone(dict(DEAD, host="elsewhere"), "/none/%d.log" % number)
				clock[0] += 600
		self.assertLess(len(seen), 4)

	def test_a_second_wait_keeps_the_first_counted(self):
		with F.Env(Q) as env:
			_, first = self.sleeper()
			proc, second = self.sleeper()
			number = self.job(env, waiter=first)
			store.update(lambda s: service.waiters.add(store.job(s, number), second, store.log_file(number)))
			proc.kill()
			proc.wait()
			self.look()
			self.assertFalse(self.one(number)["cancel"])

	def test_a_waiter_elsewhere_by_its_sign_of_life(self):
		with F.Env(Q) as env:
			waiter = {"pid": 5, "start": "x", "host": "elsewhere"}
			number = self.job(env, waiter=waiter)
			beat, clock = service.waiters.beat_file(store.log_file(number), waiter), [1000.0]
			open(beat, "w").close()
			with mock.patch.object(service.waiters.time, "monotonic", lambda: clock[0]):
				for step in range(4):	# it touches its file: it lives, however long the watch
					os.utime(beat, ns=(step, step))
					self.look()
					clock[0] += 40
				self.assertFalse(self.one(number)["cancel"])
				clock[0] += 10
				self.look()
			self.assertTrue(self.one(number)["cancel"])


if __name__ == "__main__":
	unittest.main()

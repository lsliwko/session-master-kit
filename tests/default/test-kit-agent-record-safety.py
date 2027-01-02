#!/usr/bin/env python3
"""Folder cleanup, the after-demo queue and the workflow record: a failed or late read never loses work. All data is made up."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit as tkit
HOME = os.path.realpath(tkit.temp_dir("records-"))
KIT = os.path.join(HOME, "session-master-kit")	# an installed copy: nothing is written into the source tree
shutil.copytree(ROOT / "session-master-kit", KIT, ignore=shutil.ignore_patterns("__pycache__", ".state"))
sys.path.insert(0, KIT)
os.environ.update(SESSION_MASTER_PROJECT_DIR=HOME, SESSION_MASTER_DIR=os.path.join(HOME, "state"),
                  MASTER_LEDGER_FILE=os.path.join(HOME, "ledger.jsonl"), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1", MASTER_NO_PLUGINS="1")
import master  # noqa: F401,E402  (loads the facade)
from smk.agents import briefs, demos, external, listening, mailbox, overview, registry, results, status_files as sf, unregistered, workdirs, workflows  # noqa: E402
from smk.base import platform_compat as PC  # noqa: E402
from smk.base.flat import submod  # noqa: E402
from smk.session import file_locks, home, inbox, locking, master_lock, processes, running  # noqa: E402
from smk.base import timefmt  # noqa: E402
from smk.base.errors import KitError  # noqa: E402

CACHE = os.path.join(HOME, "jobs")
home.TOOLING.update(agent_cache_dir=CACHE)
STATUS = Path(sf.status_dir())
STATUS.mkdir(parents=True, exist_ok=True)
os.makedirs(CACHE, exist_ok=True)
os.makedirs(home.STATE, exist_ok=True)
QUIET = contextlib.redirect_stdout(io.StringIO())


def row(job, **kw):
	"""A made-up registry row of JOB."""
	return dict(dict(kind="agent", agent=job, owner="owner", run_id=job + "-run", status=str(STATUS / (job + ".md")), what="fixture"), **kw)


class Ledger:
	"""Open questions without a ledger file."""

	def __init__(self, *questions):
		self.q_load = lambda: (None, list(questions), [])
		self.conversations = lambda: ({}, {})
		self.q_num = lambda _: 7

	def patch(self):
		return patch.object(workdirs, "_submod", side_effect=lambda k: self if k == "ledger" else submod(k))


class Cleanup(unittest.TestCase):
	def folder(self, job):
		f = Path(workdirs.make_work_dir(job)) / "draft.bin"
		f.write_bytes(b"needed")
		self.addCleanup(shutil.rmtree, f.parent, True)
		return f

	def archive(self, job, interleave=None, ledger=None, **kw):
		f = self.folder(job)
		running.write_procs([row(job, done=True, work_dir=str(f.parent), **kw)])
		with (ledger or Ledger()).patch(), patch.object(results, "finish_agent", side_effect=lambda *a, **k: interleave and interleave(f)), \
		     contextlib.redirect_stdout(io.StringIO()):
			overview.archive([job])
		return f

	def test_plain_archive_removes(self):
		self.assertFalse(self.archive("plain-job-one").exists())

	def test_new_run_during_archive_keeps_folder(self):
		def reuse(f):
			running.write_procs([row("reused-job", run_id="new-worker", work_dir=str(f.parent))])
		self.assertTrue(self.archive("reused-job", reuse).exists())

	def test_hold_added_during_archive_keeps_folder(self):
		ledger = Ledger()
		def ask(f):
			ledger.q_load = lambda: (None, ["Q7 Keep the folder of late-asked-job"], [])
		self.assertTrue(self.archive("late-asked-job", ask, ledger).exists())

	def test_hold_added_after_the_keep_list_was_read_keeps_folder(self):
		ledger, reads, real = Ledger(), [], workdirs.keep_jobs

		def read(**kw):
			found = real(**kw)
			if not reads:
				ledger.q_load = lambda: (None, ["Q7 Keep the folder of later-asked-job"], [])
			reads.append(1)
			return found
		with patch.object(workdirs, "keep_jobs", read):
			self.assertTrue(self.archive("later-asked-job", ledger=ledger).exists())

	def test_short_names_in_open_question_are_kept(self):
		for job in ("t1-x", "painter"):
			with self.subTest(job):
				self.assertTrue(self.archive(job, ledger=Ledger("Q7 Keep the folder of %s until review" % job)).exists())

	def test_a_question_keeps_a_folder_of_the_default_root(self):
		with patch.dict(home.TOOLING):
			home.TOOLING.pop("agent_cache_dir")
			self.assertFalse(self.archive("plain-two").exists())
			self.assertTrue(self.archive("painter-two", ledger=Ledger("Q7 Keep the folder of painter-two until review")).exists())

	def test_registered_report_name_holds_folder(self):
		report = STATUS / "pending-review.md"
		report.write_text("ready to install\nSTATUS: DONE\n")
		self.addCleanup(report.unlink)
		self.assertTrue(self.archive("customjob", status=str(report)).exists())

	@unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "needs file permissions")
	def test_unreadable_report_keeps_folder(self):
		report = STATUS / "held-back-job.md"
		report.write_text("ready to install\nSTATUS: DONE\n")
		report.chmod(0)
		try:
			self.assertTrue(self.archive("held-back-job").exists())
		finally:
			report.chmod(0o600)
			report.unlink()

	def test_unlisted_status_folder_fails_the_strict_keep_list(self):
		real = os.scandir

		def refuse(path="."):
			if os.path.realpath(path) == os.path.realpath(STATUS):
				raise PermissionError("no access")
			return real(path)
		with Ledger().patch(), patch.object(os, "scandir", refuse):
			with self.assertRaises(PermissionError):
				workdirs.keep_jobs(strict=True)
			workdirs.keep_jobs(strict=True, all_folders=False)

	def test_removal_prefix_is_reserved(self):
		with self.assertRaises(Exception):
			workdirs.check_job_name(workdirs.REMOVING + "12345-realjob")

	def test_purge_leaves_a_job_with_the_prefix(self):
		f = self.folder(workdirs.REMOVING + "12345-realjob")
		with patch.object(PC, "pid_alive", return_value=False):
			self.assertEqual(workdirs.purge_removals([CACHE]), 0)
		self.assertTrue(f.exists())

	def test_forced_collection_keeps_the_old_report(self):
		import hashlib
		copy = Path(HOME) / "copy"
		copy.mkdir(exist_ok=True)
		(copy / "old.md").write_text("STATUS: DONE\n")
		dst = STATUS / "old.md"
		dst.write_bytes(b"older")
		backup = STATUS / ("old.prev-%s.md" % hashlib.sha256(b"older").hexdigest()[:12])
		backup.write_bytes(b"")
		with self.assertRaises(FileExistsError):
			sf.collect_status("old", str(copy), str(copy / "old.md"), force=True)
		self.assertEqual(dst.read_bytes(), b"older")

	def test_archived_report_of_a_home_entry(self):
		moved = STATUS / "archive" / "2026-12" / "moved.md"
		moved.parent.mkdir(parents=True, exist_ok=True)
		moved.write_text("STATUS: FAILED\n")
		for status in (os.path.relpath(STATUS / "moved.md", home.REPO), str(STATUS / "moved.md")):
			with self.subTest(status):
				self.assertEqual(registry.agent_state(row("moved", done=True, status=status)), "FAILED")


class Queue(unittest.TestCase):
	def setUp(self):
		for p in (demos.AFTER_Q, demos.AFTER_DONE):
			with contextlib.suppress(OSError):
				os.unlink(p)
		os.makedirs(os.path.dirname(demos.AFTER_Q), exist_ok=True)

	def queued(self):
		return locking.read_json(demos.AFTER_Q, [])

	def test_read_error_keeps_the_queue(self):
		locking.write_json(demos.AFTER_Q, [dict(id=8, cmd="original")])
		sf_ = PC.state_files()
		real, real_open, failed = sf_._read_bytes, locking._open_retry, []

		def once(path):
			if path == demos.AFTER_Q and not failed:	# the first read fails, a later one would pass
				failed.append(path)
				raise OSError("queue read failed")
		with patch.object(sf_, "_read_bytes", lambda p: once(p) or real(p)), patch.object(locking, "_open_retry", lambda p, *a, **k: once(p) or real_open(p, *a, **k)), \
		     patch.object(demos, "_watcher_running", return_value=True), \
		     patch.object(demos, "busy_matches", return_value=[]), contextlib.redirect_stdout(io.StringIO()):
			for call in (lambda: demos.after_demo_add("new"), demos.after_demo_clear):
				failed.clear()
				with self.assertRaises(OSError):
					call()
		self.assertEqual([x["cmd"] for x in self.queued()], ["original"])

	def watch(self, cwd, alive=False, start="", pid_alive=False, polls=12):
		locking.write_json(demos.AFTER_Q, [dict(id=1, cmd="synthetic-command", pid=111, lstart="start", cwd=str(cwd))])
		count = iter(range(polls))
		with patch.object(demos, "_log"), patch.object(home, "config_changed", return_value=False), patch.object(processes, "alive", return_value=alive), \
		     patch.object(PC, "process_start", return_value=start), patch.object(PC, "pid_alive", return_value=pid_alive), \
		     patch.object(processes, "run_shell", return_value=0) as shell, patch.object(locking, "lock_un"):
			with contextlib.suppress(StopIteration):
				demos._watch_queue(None, lambda: next(count), 0, 1)
		return shell

	def test_missing_folder_is_a_failure(self):
		self.assertFalse(self.watch(os.path.join(HOME, "gone")).called)
		self.assertEqual(self.queued(), [])
		with open(demos.AFTER_DONE) as f:
			self.assertIn("working directory", f.read())

	def test_unknown_identity_waits(self):
		self.assertFalse(self.watch(HOME, alive=True, pid_alive=True).called)
		self.assertEqual(len(self.queued()), 1)

	def test_reused_pid_and_exit_proceed(self):
		self.assertTrue(self.watch(HOME, alive=True, start="other", pid_alive=True).called)
		self.assertTrue(self.watch(HOME).called)


def usage(mid, n):
	return dict(type="assistant", message=dict(id=mid, model="m", usage=dict(output_tokens=n)))


class Workflows(unittest.TestCase):
	def setUp(self):
		self.record = Path(workflows._path())
		self.record.unlink(missing_ok=True)
		for old in self.record.parent.glob("workflows.json.*"):
			old.unlink()

	def test_interleaved_messages_count_once(self):
		prov = home.P.get_provider("claude")
		agent = {}
		for key, n in (("first", 10), ("second", 7), ("first", 11)):
			workflows._count(prov, agent, usage(key, n))
		self.assertEqual(agent["tokens"]["m"], 18)

	def test_task_only_scan_keeps_a_booked_run(self):
		prov = home.P.get_provider("claude")
		session = Path(HOME) / "session"
		folder = Path(prov.workflow_dir(str(session))) / "wf_g"
		folder.mkdir(parents=True, exist_ok=True)
		(session / "workflows").mkdir(exist_ok=True)

		def append(mid, n):
			with (folder / "agent-a.jsonl").open("a") as f:
				f.write(json.dumps(usage(mid, n)) + "\n")
			(session / "workflows" / "wf_g.json").write_text(json.dumps(dict(status="completed", workflowName="build-T1")))
		append("one", 10)
		with patch.object(workflows, "_session_dirs", return_value={str(session): prov}):
			run, = workflows.scan()
		data = json.loads(self.record.read_text())
		data["runs"]["wf_g"]["booked"] = run["models"]
		self.record.write_text(json.dumps(data))
		append("two", 8)
		with patch.object(workflows, "_session_dirs", return_value={}):
			workflows.live_tasks()
			later = workflows.scan()
		self.assertEqual([r["models"] for r in later], [{"m": 18}])

	def test_damaged_record_is_backed_up(self):
		bad = '{"tasks":{"wf_old":7},"runs":{'
		self.record.write_text(bad)
		with contextlib.redirect_stderr(io.StringIO()):
			workflows.assign("wf_new", 9)
		self.assertEqual([p.read_text() for p in self.record.parent.glob("workflows.json.corrupt*")], [bad])

	def test_unreadable_record_is_not_replaced(self):
		self.record.write_text(json.dumps(dict(tasks=dict(wf_old=7))))
		sf_ = PC.state_files()
		real = sf_._read_bytes

		def fail(path):
			if path == str(self.record):
				fail.count += 1
				if fail.count == 1:	# the read fails once, a later one would pass
					raise OSError("read failed")
			return real(path)
		fail.count = 0
		with patch.object(sf_, "_read_bytes", fail), self.assertRaises(OSError):
			workflows.assign("wf_new", 10)
		self.assertEqual(json.loads(self.record.read_text())["tasks"], dict(wf_old=7))


class Runs(unittest.TestCase):
	"""Registration, completion and recovery of runs."""

	def setUp(self):
		running.write_procs([])
		Path(registry.LEDGER).write_bytes(b"")
		tkit.drop_ledger_database(ledger=registry.LEDGER)
		shutil.rmtree(external._directory(), True)
		self.ledger = submod("ledger")
		for obj, name, value in ((master_lock, "repo_sessions", []), (processes, "session_pid", 111), (processes, "proc_start_time", "parent"),
		                         (processes, "owner_state", "alive"), (processes, "identity_state", "alive"), (results, "_done_finish", None),
		                         (results.signals, "emit", None)):
			p = patch.object(obj, name, return_value=value)
			p.start()
			self.addCleanup(p.stop)
		quiet = contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())
		for q in quiet:
			q.__enter__()
			self.addCleanup(q.__exit__, None, None, None)
		self.ledger.t_add("synthetic", "first")
		self.ledger.t_add("synthetic", "second")

	def add(self, job, **kw):
		return registry.agent_add("owner", job, "example", str(STATUS / (job + ".md")), quiet=True, **kw)

	def claim(self, job):
		file_locks.lock_files(job, [job + ".py"], session_id="synthetic")
		self.addCleanup(file_locks.unlock_files, job, quiet=True)

	def held(self, job):
		return job + ".py" in file_locks.read_file_locks(prune=False)

	def test_live_external_worker_keeps_its_claim(self):
		self.add("live", run_id="external-1", tasks=[1], worker_pid=222, worker_start="birth")
		self.claim("live")
		results.agent_done("live", run_id="external-1", stats=False, tokens=1)
		self.assertTrue(self.held("live"))
		with patch.object(processes, "identity_state", return_value="dead"):
			results.agent_done("live", run_id="external-1", stats=False, tokens=1)
		self.assertFalse(self.held("live"))

	def test_the_status_sync_keeps_the_claims_of_a_live_external_worker(self):
		self.add("live", run_id="external-1", tasks=[1], worker_pid=222, worker_start="birth")
		self.claim("live")
		results.agent_done("live", run_id="external-1", stats=False, tokens=1)
		unregistered.sync_status_done()
		self.assertTrue(self.held("live"))
		with patch.object(processes, "identity_state", return_value="dead"):
			unregistered.sync_status_done()
		self.assertFalse(self.held("live"))

	def test_done_of_unknown_name_leaves_a_new_worker(self):
		real = results._done_tokens

		def gap(a):
			real(a)
			self.add("late", run_id="late-new", tasks=[2], worker_pid=333, worker_start="recent")
			self.claim("late")
		with patch.object(results, "_done_tokens", side_effect=gap), self.assertRaises(KitError):
			results.agent_done("late", stats=False, tokens=5)
		self.assertFalse(running.read_procs()[-1].get("done"))
		self.assertTrue(self.held("late"))

	def test_done_of_unknown_name_still_records(self):
		results.agent_done("nobody", stats=False, tokens=5)
		self.assertTrue(any(r.get("agent") == "nobody" for r in registry.agent_runs()))

	def test_run_id_of_another_job_is_refused_before_saving(self):
		registry.token_ledger_append("former", dict(tokens=40), run_id="used")
		with self.assertRaises(KitError):
			self.add("rejected", run_id="used", tasks=[1])
		self.assertEqual(running.read_procs(), [])

	def test_task_update_keeps_launch_mode(self):
		running.write_procs([row("update", agent_run=dict(provider="claude"), detached=True, mail_run="abc", tasks=[1])])
		running.read_procs()[0]["tasks"].append(99)
		self.assertEqual(running.read_procs()[0]["tasks"], [1])
		changed = self.add("update", tasks=[1, 2])
		self.assertEqual((changed.get("detached"), changed.get("mail_run")), (True, "abc"))
		self.assertEqual(running.read_procs()[-1]["tasks"], [1, 2])

	def test_refused_continuation_keeps_claims(self):
		first = self.add("another", tasks=[1])
		first.update(agent_id="native1", launcher_pid=888, launcher_lstart="still-here")
		running.write_procs([first])
		(STATUS / "another.md").write_text("STATUS: HANDOFF\n")
		self.claim("native1")
		with patch.object(briefs, "_recommend_brief", return_value=("claude", "mid")), patch.object(briefs, "_brief_launch_hint"), \
		     patch.object(overview, "load_warnings"), self.assertRaisesRegex(KitError, "previous launcher"):
			briefs.brief_continue("another", write=str(Path(HOME) / "more.md"))
		self.assertTrue(self.held("native1"))

	def test_dead_worker_receipt_does_not_block(self):
		args = dict(run_id="pending-worker", tasks=[2], worker_pid=222, worker_start="before")
		with patch.object(running, "write_procs", side_effect=OSError("interrupted write")), self.assertRaises(OSError):
			self.add("attach", **args)
		with patch.object(processes, "identity_state", return_value="dead"):
			self.assertEqual(len(external.recover(False)[1]), 1)
		self.assertTrue(os.listdir(external._directory()))
		self.add("attach", run_id="different", tasks=[2], worker_pid=444, worker_start="new")

	def test_register_only_fails_loudly(self):
		with patch.object(briefs, "_recommend_brief", return_value=("claude", "mid")), patch.object(briefs, "_brief_launch_hint"), \
		     patch.object(overview, "load_warnings"), patch.object(registry, "agent_add", side_effect=OSError("disk full")), self.assertRaises(KitError):
			briefs.brief("sample", tasks=[1], register_only=True)


class Reports(unittest.TestCase):
	"""What the master is told about ended runs."""

	def setUp(self):
		running.write_procs([])
		self.addCleanup(running.write_procs, [])

	def report(self, job, text, **kw):
		e = row(job, **kw)
		Path(e["status"]).write_text(text)
		self.addCleanup(os.unlink, e["status"])
		return e

	def test_bold_failure_is_forwarded_as_failure(self):
		running.write_procs([self.report("marked", "**STATUS: FAILED**\n")])
		with patch.object(processes, "ps_snapshot", contextlib.nullcontext), patch.object(master_lock, "read_lock", return_value={"name": "new"}), \
		     patch.object(processes, "owner_state", return_value="alive"), patch.object(inbox, "post", return_value=1) as sent:
			self.assertEqual(unregistered.forward_done_reports(decorated=True), 1)
		self.assertIn("AGENT marked FAILED", sent.call_args.args[1])

	def test_bold_done_cannot_be_continued(self):
		running.write_procs([self.report("finished", "**STATUS: DONE**\n")])
		with patch.object(briefs, "_recommend_brief", return_value=("claude", "mid")), patch.object(briefs, "_brief_launch_hint"), \
		     contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(KitError, "STATUS: DONE"):
			briefs.brief_continue("finished", register=False, write=str(Path(HOME) / "continued.md"))

	def test_start_with_offset(self):
		e = row("timed", added="2026-01-01 12:00:00+05:00")
		self.assertEqual(listening.added(e), timefmt.parse_local(e["added"]))

	def test_exit_code_raises_the_alarm(self):
		now = time.time()
		running.write_procs([self.report("broken", "STATUS: DONE\n", worker_pid=785, worker_exit=now, worker_rc=1, added=timefmt.format_local(now - 5))])
		with patch.object(processes, "session_pid", return_value=111):
			events = listening.Watch(False).events({})[0]
		self.assertEqual(events[-1].kind, "alarm")
		self.assertIn("FAILED", events[-1][0])

	def test_stranded_follow_up_messages(self):
		work = Path(HOME) / "held"
		box = mailbox.prepare(work)
		token = mailbox.run_of(box)
		name = mailbox.send(box, "reply")
		self.assertEqual(len(mailbox.carry(box, token)), 1)
		mailbox.prepare(work)	# the holder's own follow-up run
		self.assertTrue((box / "next" / name).exists())
		err = io.StringIO()
		with patch.object(PC, "pid_alive", return_value=False), patch.object(os, "getpid", return_value=os.getpid() + 1), \
		     contextlib.redirect_stderr(err):
			mailbox.prepare(work)
		self.assertTrue((box / "unconfirmed" / name).exists())
		self.assertIn("before sending again", err.getvalue())


if __name__ == "__main__":
	unittest.main()

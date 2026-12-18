#!/usr/bin/env python3
"""Unit tests of master_state.py (loaded in-process in a temp project): `_state_corrupt` / `_read_state_json` / `_write_state_json`
(missing, corrupt, wrong type, unreadable, backup once), `status_final` / `status_last` / `_looks_finished` / `_ends_with_report`
(edge lines), `unregistered_status_files`, `sync_status_done` and `forward_done_reports` (once per agent, idempotent, no duplicate
forward, owner = master skipped, old files skipped, failed post retried). Usage: python3 -I test-kit-master-state-units.py [KIT_ROOT]"""
import atexit
import importlib.util, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitmsu-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
	del os.environ[k]
HOLDER = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)	# the "session" process: a claim needs a live pid other than the test process itself
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(HOLDER.pid), MASTER_NO_CAFFEINE="1",
                  MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_LEDGER_FILE=os.path.join(PROJ, "ledger.jsonl"),
                  MASTER_QUESTIONS_FILE=os.path.join(PROJ, "q.md"), MASTER_TASKS_FILE=os.path.join(PROJ, "t.md"), MASTER_NO_INBOX_HINT="1")
M = tkit.load_path("kit_master_t139", os.path.join(PROJ, "session-master-kit", "master.py"), register=True)
SD = os.path.join(PROJ, "docs", "agent-status")
REPORT = ["DONE: a", "CHECKS: b", "JUDGEMENT CALLS: c", "RULES: d", "QUESTIONS: e", "COST: f"]


def tearDownModule():
	"""Remove the temp project and stop the holder process."""
	HOLDER.kill()
	HOLDER.wait()
	shutil.rmtree(TMP, ignore_errors=True)


def status(name, text, age=0):
	"""Write the status file NAME.md with TEXT (list of lines or str), set its age in seconds, return its absolute path."""
	os.makedirs(SD, exist_ok=True)
	p = os.path.join(SD, name + ".md")
	with open(p, "w", encoding="utf-8") as f:
		f.write(text if isinstance(text, str) else "\n".join(text) + "\n")
	if age:
		os.utime(p, (time.time() - age, time.time() - age))
	return p


def quiet(fn, *a, **kw):
	"""Call FN swallowing stdout, returning (result, stderr text)."""
	err = io.StringIO()
	with redirect_stdout(io.StringIO()), redirect_stderr(err):
		return fn(*a, **kw), err.getvalue()


class StateFiles(unittest.TestCase):
	"""_read_state_json and friends."""

	def setUp(self):
		"""Fresh state folder and warning memory."""
		shutil.rmtree(STATE, ignore_errors=True)
		os.makedirs(STATE)
		M._STATE_BACKED_UP.clear()
		M._STATE_UNREADABLE.clear()
		self.f = os.path.join(STATE, "x.json")

	def test_missing_corrupt_wrong_type(self):
		"""Missing gives an empty value without a backup; garbage gives empty + one backup + one warning; wrong type counts as corrupt."""
		self.assertEqual(M._read_state_json(self.f, list), [])
		self.assertEqual(M._read_state_json(self.f, dict), {})
		for junk in (b"", b"{", b"\xff\xfe", b"[1,", b"nul"):
			M._STATE_BACKED_UP.clear()
			with open(self.f, "wb") as fh:
				fh.write(junk)
			val, err = quiet(M._read_state_json, self.f, list)
			self.assertEqual(val, [], junk)
			self.assertIn("corrupt", err)
		backups = [n for n in os.listdir(STATE) if ".corrupt-" in n]
		self.assertTrue(backups)
		with open(self.f, "w") as fh:
			json.dump({"a": 1}, fh)
		M._STATE_BACKED_UP.clear()
		val, err = quiet(M._read_state_json, self.f, list)
		self.assertEqual(val, [])
		self.assertIn("not a JSON list", err)
		val, err = quiet(M._read_state_json, self.f, list)
		self.assertEqual(err, "", "a second read of the same corrupt file warned again")

	def test_write_atomic_and_refused_after_unreadable(self):
		"""A write replaces the file whole (no temp left); after an unreadable state the write is refused until a good read."""
		M._write_state_json(self.f, [1, 2])
		self.assertEqual(M._read_state_json(self.f, list), [1, 2])
		self.assertFalse([n for n in os.listdir(STATE) if ".tmp" in n])
		M._STATE_UNREADABLE.add(self.f)
		with self.assertRaises(OSError):
			M._write_state_json(self.f, [9])
		self.assertEqual(M._read_state_json(self.f, list), [1, 2], "refused write changed the file")
		M._write_state_json(self.f, [3])
		self.assertEqual(M._read_state_json(self.f, list), [3])

	def test_directory_instead_of_file_is_unreadable_not_corrupt(self):
		"""An OS error (path is a directory) returns empty, marks the file unreadable and creates no backup."""
		os.makedirs(self.f)
		val, err = quiet(M._read_state_json, self.f, list)
		self.assertEqual(val, [])
		self.assertIn(self.f, M._STATE_UNREADABLE)
		self.assertFalse([n for n in os.listdir(STATE) if ".corrupt-" in n])


class StatusLines(unittest.TestCase):
	"""status_final / status_last / _looks_finished / _ends_with_report."""

	def test_status_final_and_last(self):
		"""The latest STATUS controls completion; status_last falls back to the last log line."""
		a = status("u-a", ["work", "STATUS: DONE all good", "", "   "])
		self.assertEqual(M.status_final(a), "STATUS: DONE all good")
		self.assertEqual(M.status_final(status("u-b", ["STATUS: DONE", "Report follows", "CHECKS: pass"])), "STATUS: DONE")
		self.assertIsNone(M.status_final(status("u-c", ["status: done"])))
		self.assertEqual(M.status_final(status("u-d", ["x", "STATUS: FAILED boom"])), "STATUS: FAILED boom")
		self.assertEqual(M.status_final(status("u-e", ["STATUS: PARTIAL x"])), "STATUS: PARTIAL x")
		self.assertIsNone(M.status_final(status("u-f", "")))
		self.assertIsNone(M.status_final(os.path.join(SD, "nope.md")))
		self.assertIsNone(M.status_final(None))
		self.assertEqual(M.status_last(status("u-g", ["a", "STATUS: running", "last log"])), "STATUS: running")
		self.assertEqual(M.status_last(status("u-h", ["a", "last log"])), "last log")
		self.assertEqual(len(M.status_last(status("u-i", ["z" * 500]))), 140)
		self.assertEqual(M.status_last(os.path.join(SD, "nope.md")), "")

	def test_latest_status_over_trailing_text(self):
		"""A later working state or handoff wins even across more than one read block."""
		p = status("u-newer", "STATUS: DONE\nSTATUS: HANDOFF\n" + "report line\n" * 1600)
		self.assertIsNone(M.status_final(p))
		self.assertTrue(M.status_handoff(p))
		with open(p, "a", encoding="utf-8") as f:
			f.write('STATUS: RUNNING\nquoted text "STATUS: FAILED"\n> STATUS: PARTIAL\n')
		self.assertIsNone(M.status_final(p))
		self.assertFalse(M.status_handoff(p))
		self.assertEqual(M.status_last(p), "STATUS: RUNNING")
		self.assertIsNone(M.status_final(status("u-quoted", 'Status notes say "STATUS: DONE"\n')))

	def test_status_file_with_bytes_garbage(self):
		"""A status file with non-UTF-8 bytes still yields its last line (no exception)."""
		p = status("u-j", "")
		with open(p, "wb") as f:
			f.write(b"caf\xe9\nSTATUS: DONE \xff\n")
		self.assertTrue(M.status_final(p).startswith("STATUS: DONE"))

	def test_big_file_reads_only_tail(self):
		"""The final line of a multi-megabyte status file is found from its tail."""
		p = status("u-k", "")
		with open(p, "w") as f:
			f.write("log line\n" * 400000 + "STATUS: DONE big\n")
		self.assertEqual(M.status_final(p), "STATUS: DONE big")

	def test_looks_finished_and_report(self):
		"""_looks_finished: STATUS anywhere in the last line, trailing TOKENS lines ignored, a full 6-line report counts, a partial one does not."""
		self.assertTrue(M._looks_finished(status("v-a", ["x", "result; STATUS: DONE"])))
		self.assertTrue(M._looks_finished(status("v-b", ["x", "STATUS: FAILED y", "TOKENS: 5", "TOKENS: 6"])))
		self.assertTrue(M._looks_finished(status("v-c", ["log"] + REPORT)))
		self.assertFalse(M._looks_finished(status("v-d", ["log"] + REPORT[:5])))
		self.assertTrue(M._looks_finished(status("v-e", ["STATUS: DONE", "but more"])))
		self.assertFalse(M._looks_finished(status("v-f", "")))
		self.assertTrue(M._ends_with_report(REPORT))
		self.assertFalse(M._ends_with_report(REPORT[::-1]))
		self.assertFalse(M._ends_with_report(REPORT[:3] + REPORT[4:]))
		self.assertFalse(M._ends_with_report([]))
		self.assertTrue(M._ends_with_report(["**DONE**: x", "- CHECKS: y", "JUDGEMENT CALLS: z", "RULES: r", "QUESTIONS: q", "** COST **: c"]))

	def test_done_report_text(self):
		"""The final report is the 6 labelled lines (cut to 300 chars) without TOKENS lines; unlabelled files give the last N lines."""
		e = {"status": status("w-a", ["noise"] + [l + "x" * 400 for l in REPORT] + ["TOKENS: 9"])}
		lines = M.done_report_text(e).split("\n")
		self.assertEqual(len(lines), 6)
		self.assertTrue(all(len(l) <= 300 for l in lines))
		self.assertTrue(lines[0].startswith("DONE:"))
		e = {"status": status("w-b", ["l%d" % i for i in range(20)])}
		self.assertEqual(M.done_report_text(e, 3), "l17\nl18\nl19")


class Registry(unittest.TestCase):
	"""unregistered_status_files, sync_status_done, forward_done_reports."""

	def setUp(self):
		"""Fresh state, status folder and a claimed master named `boss`."""
		shutil.rmtree(STATE, ignore_errors=True)
		shutil.rmtree(SD, ignore_errors=True)
		os.makedirs(STATE)
		M._STATE_BACKED_UP.clear()
		M._STATE_UNREADABLE.clear()
		quiet(M.claim, "boss")

	def add(self, name, path, owner="other"):
		"""Register an agent NAME with status file PATH owned by OWNER."""
		quiet(M.agent_add, owner, name, "work", path, me=HOLDER.pid, quiet=True)

	def test_unregistered_files(self):
		"""Finished files, old files and registered running files are not listed; unregistered ones and done-without-STATUS ones are, with kinds."""
		status("r-fin", ["STATUS: DONE"])
		status("r-old", ["working"], age=3 * 86400)
		status("r-run", ["working"])
		status("r-unreg", ["working"], age=7200)
		status("r-nost", ["working"])
		self.add("run", os.path.join(SD, "r-run.md"))
		self.add("nost", os.path.join(SD, "r-nost.md"))
		procs = M.read_procs()
		for e in procs:
			if e["agent"] == "nost":
				e["done"] = True
		M.write_procs(procs)
		rows = {os.path.basename(p)[:-3]: (q, k) for p, t, q, k in M.unregistered_status_files()}
		self.assertEqual(sorted(rows), ["r-nost", "r-unreg"])
		self.assertEqual(rows["r-unreg"], (True, "UNREGISTERED"))
		self.assertEqual(rows["r-nost"], (False, "NO STATUS LINE"))

	def test_status_order(self):
		"""Equal timestamps sort by name even when directory enumeration is reversed."""
		from unittest.mock import patch
		paths = [os.path.join(SD, name + ".md") for name in ("z", "a", "new")]
		now = int(time.time()) - 60
		for name, path in zip(("z", "a", "new"), paths):
			status(name, ["working"])
			stamp = now + int(name == "new")
			os.utime(path, (stamp, stamp))
		with patch("glob.glob", return_value=paths):
			self.assertEqual([p for p, *_ in M.unregistered_status_files()], [paths[2], paths[1], paths[0]])

	def test_sync_status_done_idempotent(self):
		"""A final status closes the agent once even with a trailing report."""
		p1 = status("s-a", ["x", "STATUS: DONE ok"] + REPORT)
		p2 = status("s-b", ["STATUS: DONE a prior round", "STATUS: WORKING", "still working"])
		self.add("a", p1)
		self.add("b", p2)
		newly, _ = quiet(M.sync_status_done)
		self.assertEqual([e["agent"] for e in newly], ["a"])
		byname = {e["agent"]: e for e in M.read_procs()}
		self.assertTrue(byname["a"]["done"])
		self.assertEqual(byname["a"]["final"], "STATUS: DONE ok")
		self.assertEqual(byname["a"]["done_by"], "status file")
		self.assertFalse(byname["b"].get("done"))
		self.assertEqual(quiet(M.sync_status_done)[0], [])

	def test_native_stop_records_only_matching_agent(self):
		"""A potentially blockable native stop records evidence without closing an agent."""
		from unittest.mock import patch
		for owner_pid, job, agent_id in ((HOLDER.pid, "native", "native-1"), (os.getpid(), "other", "native-2")):
			quiet(M.agent_add, "other", job, "work", status(job, ["working"]),
			      agent_id=agent_id, me=owner_pid, by="agent-hook", quiet=True)
		for agent_id in ("native-1", "native-2", "unknown"):
			payload = json.dumps(dict(hook_event_name="SubagentStop", agent_id=agent_id, stop_hook_active=False))
			with patch.object(sys, "stdin", io.StringIO(payload)), patch.object(M, "session_pid", return_value=HOLDER.pid):
				quiet(M.event_hook)
		entries = {entry["agent"]: entry for entry in M.read_procs()}
		self.assertIn("native_stop", entries["native"])
		self.assertNotIn("native_stop", entries["other"])
		self.assertFalse(any(entry.get("done") for entry in entries.values()))

	def test_forward_reports_once_and_skips(self):
		"""One inbox post per finished agent, a second call posts nothing; the master's own agent, an old file and an agent closed by agent-done are skipped."""
		self.add("a", status("f-a", ["x"] + REPORT + ["STATUS: DONE"]), owner="other")
		self.add("own", status("f-own", ["STATUS: DONE"]), owner="boss")
		self.add("old", status("f-old", ["STATUS: DONE"], age=10 * 3600), owner="other")
		self.add("closed", status("f-closed", ["STATUS: DONE"]), owner="other")
		procs = M.read_procs()
		for e in procs:
			if e["agent"] == "closed":
				e["done"] = True
		M.write_procs(procs)
		n, _ = quiet(M.forward_done_reports)
		self.assertEqual(n, 1)
		posts, _cur = M.read_inbox()
		agent_posts = [p for p in posts if "AGENT a" in p["text"]]
		self.assertEqual(len(agent_posts), 1)
		self.assertIn("DONE: a", agent_posts[0]["text"])
		self.assertEqual(quiet(M.forward_done_reports)[0], 0)
		quiet(M.sync_status_done)
		self.assertEqual(len([p for p in M.read_inbox()[0] if "AGENT a" in p["text"]]), 1, "sync_status_done forwarded a second time")
		marked = {e["agent"]: bool(e.get("reported")) for e in M.read_procs()}
		self.assertTrue(marked["a"] and marked["own"])
		self.assertFalse(marked["old"] or marked["closed"])

	def test_forward_without_live_master(self):
		"""With no live named master nothing is posted and nothing crashes."""
		self.add("a", status("g-a", ["STATUS: DONE"]), owner="other")
		lock = os.path.join(STATE, "master.json")
		if os.path.exists(lock):
			os.remove(lock)
		n, err = quiet(M.forward_done_reports)
		self.assertEqual(n, 0)
		self.assertNotIn("Traceback", err)


class WorkSweep(unittest.TestCase):
	"""Exercise sweep decisions and deletion with real registry entries in the temp project."""

	def setUp(self):
		"""Create one completed job with a closed linked task and a work folder."""
		shutil.rmtree(STATE, ignore_errors=True)
		self.root = Path(tempfile.mkdtemp(dir=TMP)).resolve()
		self.work = self.root / "follow-up"
		self.work.mkdir()
		self.sweep = M._submod("work_sweep")
		mocks = ExitStack()
		self.addCleanup(mocks.close)
		mocks.enter_context(patch.dict(M.TOOLING, {"agent_cache_dir": str(self.root)}))
		mocks.enter_context(patch.object(M, "t_load", return_value=([], [])))
		self.status = Path(status("sweep-follow-up", ""))
		self.add()
		self.prior_report = b"previous report\r\nSTATUS: DONE\r\n"
		self.status.write_bytes(self.prior_report)
		quiet(M.finish_agent, "follow-up", "agent-done")

	def add(self):
		"""Register the job with the owning session under the normal registry lock."""
		return quiet(M.agent_add, "boss", "follow-up", "work", str(self.status), me=HOLDER.pid, tasks=[1], quiet=True)

	def test_reregistration_protects_finished_jobs_folder(self):
		"""Re-registering with the old report survives both a previously collected sweep and the next loop sweep."""
		ctx = self.sweep.Context()
		items, _ = self.sweep.collect(ctx)
		self.assertTrue(items[0]["ok"])
		old_run = M.read_procs()[0]["run_id"]
		self.add()
		entry, = M.read_procs()
		self.assertNotEqual(entry["run_id"], old_run)
		self.assertEqual(M.agent_state(entry), "RUNNING")
		self.assertEqual(quiet(M.sync_status_done)[0], [])
		self.assertTrue(self.status.read_bytes().startswith(self.prior_report))
		self.assertEqual(self.sweep.apply(ctx, items)[:3], (0, 0, 0))
		self.assertIsNone(self.sweep.loop_step())
		self.assertTrue(self.work.is_dir())
		self.status.write_bytes(b"new report\r\nSTATUS: DONE\r\n")
		self.assertIn("removed 1 folder(s)", self.sweep.loop_step())
		self.assertFalse(self.work.exists())

	def test_live_worker_protects_finished_jobs_folder(self):
		"""A worker that outlives its final report still protects the work folder."""
		entry, = M.read_procs()
		entry.update(worker_pid=HOLDER.pid, worker_lstart=M.proc_start_time(HOLDER.pid))
		M.write_procs([entry])
		self.assertEqual(M.agent_state(entry), "DONE")
		self.assertIsNone(self.sweep.loop_step())
		self.assertTrue(self.work.is_dir())


if __name__ == "__main__":
	unittest.main(verbosity=2)

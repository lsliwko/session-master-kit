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
# Maintenance rejects symlinked status paths. On macOS /var points to /private/var.
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitmsu-"))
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
		p1 = status("s-a", ["x"])
		p2 = status("s-b", ["STATUS: DONE a prior round", "STATUS: WORKING", "still working"])
		self.add("a", p1)
		self.add("b", p2)
		status("s-a", ["x", "STATUS: DONE ok"] + REPORT)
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
		# Only reports produced after registration belong to the current run.
		for name in ("a", "own", "old", "closed"):
			self.add(name, status("f-" + name, ["working"]), owner="boss" if name == "own" else "other")
		status("f-a", ["x"] + REPORT + ["STATUS: DONE"])
		status("f-own", ["STATUS: DONE"])
		status("f-old", ["STATUS: DONE"], age=10 * 3600)
		status("f-closed", ["STATUS: DONE"])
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


class LoopSubscriptions(unittest.TestCase):
	"""Check registration, source discovery and delivery with a simulated clock."""

	def test_required_interval(self):
		"""A registration error identifies the API and leaves no active commands or callbacks."""
		from smk.pluginhost import loader
		p = Path(TMP, "missing_interval.py")
		p.write_text('def register(api):\n api.on("loop_tick", print, interval_seconds=1)\n api.on("loop_tick", print)\n')
		rec = loader._new_plugin_rec("missing_interval", str(p))
		loader._load_plugin(rec)
		self.assertEqual(rec["state"], "failed")
		self.assertIn("interval_seconds", rec["error"])
		self.assertFalse(rec["events"])
		with patch.object(loader, "_PLUGINS", [rec]):
			self.assertEqual(loader.loop_intervals(), [])
		api = loader.PluginAPI(loader._new_plugin_rec("ok", ""))
		for bad in (False, True, 0, -1, 2.0, "3", 2**53):
			with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "interval_seconds"):
				api.on("loop_tick", print, interval_seconds=bad)
		with self.assertRaises(ValueError):
			api.on("t_add", print, interval_seconds=10)

	def test_independent_intervals(self):
		"""Each callback honors hot edits and its own start time, including after an exception."""
		from smk.pluginhost import loader
		rec = loader._new_plugin_rec("clock", "")
		rec["state"] = "loaded"
		api = loader.PluginAPI(rec)
		calls = []
		def unstable(data):
			"""Record an attempt before raising."""
			calls.append("fail")
			raise RuntimeError
		api.on("loop_tick", unstable, interval_seconds=60)
		api.on("loop_tick", lambda data: calls.append("a"), interval_seconds=10)
		api.on("loop_tick", lambda data: calls.append("b"), interval_seconds=20)
		api.on("t_add", lambda data: calls.append("event"))
		edits = {}
		with patch.object(loader, "_PLUGINS", [rec]), patch.object(loader.time, "monotonic") as clock, \
		     patch.object(loader.home.P, "saved_settings", return_value={"task_loop_nudges": edits}) as read, \
		     patch.object(loader, "_plugin_error_log"), redirect_stderr(io.StringIO()):
			rows = loader.loop_intervals()
			self.assertEqual(rows[0], dict(id="plugin:clock:unstable", plugin="clock", text="Unstable", seconds=60))
			self.assertNotEqual(rows[1]["id"], rows[2]["id"])
			rows[2]["seconds"] = 1
			self.assertEqual(loader.loop_intervals()[2]["seconds"], 20)
			def tick(at):
				"""Advance a monotonic clock independently of the event's timestamp."""
				clock.return_value = at
				loader.plugin_event("loop_tick", now=123)
			tick(0)
			tick(9)
			tick(10)
			self.assertEqual(calls, ["fail", "a", "b", "a"])
			edits[rows[1]["id"]] = {"enabled": False}
			edits[rows[2]["id"]] = {"seconds": 15}
			tick(15)
			tick(20)
			self.assertEqual(calls[4:], ["b"])
			edits.clear()
			tick(60)
			loader.plugin_event("t_add")
			loader.plugin_event("t_add")
			self.assertEqual(calls[5:], ["fail", "a", "b", "event", "event"])
			self.assertEqual(read.call_count, 6)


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
		mocks.enter_context(patch.object(M, "t_load", return_value=("", [], ["### T1 | closed"])))
		self.status = Path(status("sweep-follow-up", ""))
		self.add()
		self.prior_report = b"previous report\r\nSTATUS: DONE\r\n"
		self.status.write_bytes(self.prior_report)
		quiet(M.finish_agent, "follow-up", "agent-done")

	def add(self):
		"""Register the job with the owning session under the normal registry lock."""
		return quiet(M.agent_add, "boss", "follow-up", "work", str(self.status), me=HOLDER.pid, tasks=[1], quiet=True)

	def test_bracketed_status(self):
		"""Both the brief and a direct registration accept wrapped status paths."""
		from smk.agents import status_files
		path = self.status.as_posix()
		self.assertEqual(status_files.status_res()[0].search("STATUS FILE: {" + path + "}")[1], path)
		quiet(M.agent_add, "boss", "follow-up", "work", " ( `" + path + "` ). ", me=HOLDER.pid, quiet=True)
		self.assertEqual(M.read_procs()[0]["status"], path)
		self.status.write_text("STATUS: DONE\n", encoding="utf-8")
		self.assertEqual(M.agent_state(M.read_procs()[0]), "DONE")

	def test_invalid_status_registration(self):
		"""Invalid reports cannot replace a registry entry. Missing reports may be registered before work starts."""
		from smk.base.errors import KitError
		before = M.read_procs()
		directory = self.status.parent / "directory.md"
		directory.mkdir()
		self.addCleanup(directory.rmdir)
		for path in ("", "docs/agent-status/wrong.txt", "docs/agent-status/wrong.md.bak", "../outside.md",
		             os.path.join(TMP, "outside.md"), "docs/agent-status/invalid\0.md", str(directory)):
			with self.subTest(path=path), self.assertRaises(KitError):
				quiet(M.agent_add, "boss", "follow-up", "work", path, me=HOLDER.pid, quiet=True)
			self.assertEqual(M.read_procs(), before)
		path = "docs/agent-status/new report.md"
		quiet(M.agent_add, "boss", "new", "work", "[ `" + path + "` ];", me=HOLDER.pid, quiet=True)
		self.assertEqual(M.read_procs()[-1]["status"], path)
		self.assertEqual(M.agent_state(M.read_procs()[-1]), "UNKNOWN")
		with patch.dict(M.TOOLING, status_dir=str(self.root)):
			path = (self.root / "external.md").as_posix()
			quiet(M.agent_add, "boss", "external", "work", "(" + path + ")", me=HOLDER.pid, quiet=True)
			self.assertEqual(M.read_procs()[-1]["status"], path)

	def test_loop_event(self):
		"""The host accepts the event and a disabled maintenance schedule still emits it."""
		from smk.base import signals
		from smk.pluginhost import loader
		self.assertIn("loop_tick", loader.PLUGIN_EVENTS)
		with patch.dict(M.CONFIG, maintenance={"enabled": False}), patch.object(signals, "emit") as emit:
			M._submod("maintenance").loop_step(now=123)
			emit.assert_called_once_with("loop_tick", now=123)

	def test_completion(self):
		"""Repair bracketed paths only on apply and retain failures, fresh reports and live workers."""
		maintenance = M._submod("maintenance")
		with patch.object(M.PC, "list_processes", return_value=[dict(cmd="unrelated")]):
			rows = []
			for name, marker in (("repair", "DONE"), ("failed", "FAILED"), ("recent", "DONE"),
			                     ("blocked", "BLOCKED"), ("live", "DONE"), ("kept", "PARTIAL"), ("quiet", "")):
				path = status(name, "STATUS: " + marker if marker else "started", age=0 if name == "recent" else 100000)
				rows.append(dict(kind="agent", agent=name, status="(" + path + ")" if name == "repair" else path,
				                 pid=HOLDER.pid, lstart=M.proc_start_time(HOLDER.pid),
				                 worker_pid=os.getpid() if name == "live" else None, ended="old" if name == "quiet" else None))
			M.write_procs(rows)
			with patch.dict(M.CONFIG, maintenance={"agents": {"keep": ["kept"]}}):
				actions, warnings = maintenance.part_agents({}, True, time.time())
				self.assertFalse(warnings)
				self.assertEqual(len(actions), 4, actions)
				self.assertEqual(rows, M.read_procs())
				with patch("smk.session.inbox.post") as post:
					maintenance.part_agents({}, False, time.time())
					self.assertEqual(maintenance.part_agents({}, False, time.time()), ([], []))
					self.assertEqual(post.call_count, 2)
			new = M.read_procs()
			self.assertTrue(new[0]["done"])
			self.assertEqual(new[0]["status"], rows[0]["status"][1:-1])
			self.assertEqual(new[1]["held"], "failed")
			self.assertEqual(new[2:6], rows[2:6])
			self.assertEqual(new[6]["held"], "quiet")

	def test_completion_activity(self):
		"""Only job-specific process identities and command paths indicate activity."""
		from smk.session import processes
		from smk.upkeep import agent_completion
		entry = dict(pid=HOLDER.pid, lstart="owner-start", work_dir=str(self.work),
		             status=str(self.status), brief_path=str(self.root / "brief.md"))
		with patch.object(processes, "owner_state") as state:
			self.assertFalse(agent_completion.active(entry, "unrelated"))
			state.assert_not_called()
			for path in (entry["work_dir"], entry["status"], entry["brief_path"]):
				self.assertTrue(agent_completion.active(entry, 'worker "' + path + '"'))
			state.assert_not_called()
			for prefix in ("worker_", "launcher_"):
				job = dict(entry, **{prefix + "pid": 123, prefix + "lstart": "job-start"})
				for identity in ("alive", "unknown", "dead"):
					with self.subTest(prefix=prefix, identity=identity):
						state.reset_mock()
						state.return_value = identity
						self.assertEqual(agent_completion.active(job, "unrelated"), identity != "dead")
						state.assert_called_once_with(dict(pid=123, lstart="job-start"))

	def test_handoff_chain(self):
		"""An explicit successor protects the archived predecessor until its last branch finishes."""
		self.status.write_text("STATUS: HANDOFF\n")
		os.utime(self.status, (1, 1))
		child = dict(kind="agent", agent="child", status=status("child", ""), continues=[str(self.status)])
		M.write_procs([dict(kind="agent", agent="follow-up", status=str(self.status),
		                    pid=HOLDER.pid, lstart=M.proc_start_time(HOLDER.pid)), child])
		with patch.object(M.PC, "list_processes", return_value=[dict(cmd="unrelated")]):
			M._submod("maintenance").part_agents({}, False, time.time())
			self.assertEqual(M.read_procs()[0]["held"], "handoff")
			self.sweep.run(out=lambda line: None)
			self.assertTrue(self.work.exists())
			Path(child["status"]).write_text("STATUS: DONE\n")
			self.sweep.run(out=lambda line: None)
			self.assertFalse(self.work.exists())
			self.assertNotIn("held", M.read_procs()[0])

	def test_completion_scope(self):
		"""Check only matching copies and work folders at completion, including dated aliases."""
		other = self.root / "other"
		other.mkdir()
		ctx = self.sweep.Context()
		ctx.agents["other"] = [dict(agent="other", work_dir=str(other))]
		ctx.copies = {"follow-up-20250101": dict(path=str(self.work)), "other": dict(path=str(other))}
		with patch.object(self.sweep, "Context", return_value=ctx), patch.object(self.sweep, "decide", return_value=(False, "kept")) as decide:
			self.sweep.complete("follow-up", out=lambda line: None)
			self.assertEqual([c.args[1:3] for c in decide.call_args_list], [("copy", "follow-up-20250101"), ("work", "follow-up")])
			decide.reset_mock()
			self.sweep.collect(ctx)
			self.assertEqual(decide.call_count, 4)

	def test_artifacts(self):
		"""A content match can release unique work. Cache cleanup is explicit and scoped."""
		source = Path(PROJ, "sources")
		source.mkdir()
		tool = self.work / "one.py"
		tool.write_bytes(b"unique")
		(source / "other.py").write_bytes(b"missed")
		cache = self.work / "nested" / "build"
		cache.mkdir(parents=True)
		(cache / "x").write_bytes(b"data")
		lines = []
		cfg = dict(source_roots=["sources"], disposable=["nested/build"])
		with patch.dict(M.CONFIG, work_sweep=cfg):
			self.assertEqual(self.sweep.cli(["--audit"], out=lines.append), 0)
			self.assertIn("UNARCHIVED follow-up/one.py", lines)
			self.sweep.run(out=lines.append)
			self.assertTrue(tool.exists())
			self.assertEqual(self.sweep.cli(["--disposable", "--dry-run"], out=lines.append), 0)
			self.assertTrue(cache.exists())
			self.assertEqual(self.sweep.cli(["--disposable"], out=lines.append), 0)
			self.assertFalse(cache.exists())
			self.assertTrue(tool.exists())
			cfg["disposable"] = ["../outside"]
			self.assertEqual(self.sweep.cli(["--disposable"], out=lines.append), 1)
			(source / "other.py").write_bytes(tool.read_bytes())
			self.sweep.cli(["--audit"], out=lines.append)
			self.assertTrue(any("MATCH follow-up/one.py" in line for line in lines), lines)
			self.sweep.run(out=lines.append)
			self.assertFalse(self.work.exists(), lines)

	def test_dedupe(self):
		"""Dry measurement writes nothing and an unavailable clone never removes a duplicate."""
		for name in ("alpha", "beta"):
			(self.work / name).write_bytes(b"same")
		lines = []
		with patch.object(M.PC, "clone_file", return_value=False) as clone:
			self.sweep.cli(["--dedupe", "--dry-run"], out=lines.append)
			clone.assert_not_called()
			self.assertIn("1 duplicate file(s), 4 logical bytes", lines[-1])
			self.sweep.cli(["--dedupe"], out=lines.append)
			clone.assert_called_once()
			self.assertEqual(sorted(p.name for p in self.work.iterdir()), ["alpha", "beta"])

	def test_sweep_rechecks_question_references(self):
		"""A new question protects its job without a boundary search for every unrelated name."""
		from smk.agents import workdirs
		ctx = self.sweep.Context()
		items, _ = self.sweep.collect(ctx)
		self.assertTrue(items[0]["ok"])
		ledger = M._submod("ledger")
		block = "### Q1 | Check /follow-up/, build.v2-job and longer-name-here\n"
		unrelated = ["unrelated-job-%d" % n for n in range(64)]
		with patch.object(ledger, "q_load", return_value=("", [block], [])), \
		     patch.object(workdirs.re, "search", wraps=workdirs.re.search) as search:
			keep = M.keep_jobs(known_jobs=unrelated + ["build.v2-job", "longer-name"], strict=True)
			self.assertIn("open Q1", keep["build.v2-job"])
			self.assertNotIn("longer-name", keep)
			self.assertLess(sum(c.args[1] == block for c in search.call_args_list), len(unrelated))
			self.assertEqual(self.sweep.apply(ctx, items)[:3], (0, 0, 0))
		self.assertTrue(self.work.is_dir())

	def test_sweep_probes_new_process_once(self):
		"""A process registered after collection still protects the folder at the final check."""
		ctx = self.sweep.Context()
		items, _ = self.sweep.collect(ctx)
		self.assertTrue(items[0]["ok"])
		proc = dict(kind="proc", pid=HOLDER.pid, log=str(self.work / "run.log"))
		M.write_procs(M.read_procs() + [proc])
		with patch.object(M, "proc_alive", return_value=True) as alive:
			self.assertEqual(self.sweep.apply(ctx, items)[:3], (0, 0, 0))
			alive.assert_called_once_with(proc)
		self.assertTrue(self.work.is_dir())

	def test_many_finished_agents(self):
		"""Remember finished runs between sweeps, including agent-done, and retry retained work only when due."""
		now = 100000
		rows = M.read_procs() + [dict(kind="agent", agent="old-%d" % i, done=True) for i in range(500)]
		M.write_procs(rows)
		with patch.object(M, "t_load", return_value=("", ["### T1 | open"], [])):
			self.assertIsNone(self.sweep.loop_step(now=now))
			self.assertTrue(self.work.is_dir())
		with patch.object(self.sweep, "collect", wraps=self.sweep.collect) as collect:
			self.assertIsNone(self.sweep.loop_step(now=now + 1))
			collect.assert_not_called()
			rows.append(dict(kind="agent", agent="explicit", done=True))
			M.write_procs(rows)
			self.sweep.complete("explicit", out=lambda line: None)
			collect.reset_mock()
			self.assertIsNone(self.sweep.loop_step(now=now + 2))
			collect.assert_not_called()
		new = self.root / "new"
		rows.append(dict(kind="agent", agent="new", done=True))
		for tick, run in enumerate(("first", "second"), 3):
			rows[-1]["run_id"] = run
			M.write_procs(rows)
			new.mkdir()
			self.assertIn("removed 1 folder(s)", self.sweep.loop_step(now=now + tick))
			self.assertFalse(new.exists())
			self.assertTrue(self.work.is_dir())
		self.assertIn("removed 1 folder(s)", self.sweep.loop_step(now=now + 86400))
		self.assertFalse(self.work.exists())

	def test_name_only_sweep_state(self):
		"""Adopt old notices without sweeping early or hiding the next run under the same name."""
		self.sweep._write_state({"last": 100000, "noticed": ["follow-up"]})
		self.assertIsNone(self.sweep.loop_step(now=100001))
		self.assertTrue(self.work.is_dir())
		self.add()
		self.status.write_bytes(b"another report\nSTATUS: DONE\n")
		self.assertIn("removed 1 folder(s)", self.sweep.loop_step(now=100002))
		self.assertFalse(self.work.exists())

	def test_reregistration_protects_finished_jobs_folder(self):
		"""Re-registering with the old report survives both a previously collected sweep and the next loop sweep."""
		ctx = self.sweep.Context()
		items, _ = self.sweep.collect(ctx)
		self.assertTrue(items[0]["ok"])
		old_run = M.read_procs()[0]["run_id"]
		self.add()
		entry, = M.read_procs()
		self.assertNotEqual(entry["run_id"], old_run)
		self.assertEqual(M.agent_state(entry), "UNKNOWN")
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
		self.assertEqual(M.agent_state(entry), "FINISHING")
		self.assertIsNone(self.sweep.loop_step())
		self.assertTrue(self.work.is_dir())


if __name__ == "__main__":
	unittest.main(verbosity=2)

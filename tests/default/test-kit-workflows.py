#!/usr/bin/env python3
"""Workflow runs of the master's session: reading, task links, token booking, listings and reminders. All data is made up."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit as tkit
HOME = os.path.realpath(tkit.temp_dir("workflows-"))
KIT = os.path.join(HOME, "session-master-kit")	# an installed copy: nothing is written into the source tree
shutil.copytree(ROOT / "session-master-kit", KIT, ignore=shutil.ignore_patterns("__pycache__", ".state"))
sys.path.insert(0, KIT)
os.environ.update(SESSION_MASTER_PROJECT_DIR=HOME, SESSION_MASTER_DIR=os.path.join(HOME, "state"),
                  MASTER_LEDGER_FILE=os.path.join(HOME, "ledger.jsonl"), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
import dashboard as D  # noqa: F401  (loads the facade)
from smk.dashboard import api_panels, shared, snapshot, snapshot_live, snapshot_parts, task_tokens  # noqa: F401
from smk.agents import overview, workflows
from smk.base.flat import submod
from smk.cli import agent_commands, helptext, table
from smk.session import home

for title in ("one", "two"):
	subprocess.run([sys.executable, "-B", os.path.join(KIT, "master.py"), "t-add", "--title", title, "text"], check=True,
	               stdout=subprocess.DEVNULL, cwd=HOME)
tp = tkit.load_path("task_progress_under_test", ROOT / "examples/plugins/task_progress.py")


def usage(mid, out, model="model-a", effort="high", read=1000, **extra):
	"""One assistant record of an agent transcript: fresh tokens are 10 + 5 + OUT."""
	return dict(type="assistant", effort=effort, message=dict(id=mid, model=model, usage=dict(
		input_tokens=10, cache_creation_input_tokens=5, output_tokens=out, cache_read_input_tokens=read)), **extra)


class RunCase(unittest.TestCase):
	"""A disposable transcript folder, session records and run record."""

	def setUp(self):
		"""Set up a temporary transcript folder, a fake master lock and an empty workflow record."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		env = patch.dict(os.environ, CLAUDE_TRANSCRIPTS_DIR=str(self.root / "projects"),
		                 SESSION_MASTER_CLAUDE_SESSIONS_DIR=str(self.root / "sessions"))
		env.start()
		self.addCleanup(env.stop)
		self.lock = dict(name="lead", session_id="sess")
		self.blocked = None
		fake = SimpleNamespace(read_lock=lambda: self.lock, master_blocks=lambda pid: self.blocked)
		for module in (workflows, agent_commands):
			p = patch.object(module, "master_lock", fake)
			p.start()
			self.addCleanup(p.stop)
		self.record = Path(home.STATE) / "workflows.json"
		self.record.parent.mkdir(exist_ok=True)
		self.record.unlink(missing_ok=True)
		self.session(os.getpid())

	def session(self, pid, sid="sess"):
		"""Write the host's session file for one process id."""
		(self.root / "sessions").mkdir(exist_ok=True)
		(self.root / "sessions" / (sid + ".json")).write_text(json.dumps(dict(pid=pid, sessionId=sid)))

	def folder(self, sid="sess"):
		"""Return the transcript folder of a session."""
		return self.root / "projects" / sid

	def write(self, path, *rows, mode="w"):
		"""Write or append rows to a file, as JSON lines unless a row is already text."""
		path.parent.mkdir(parents=True, exist_ok=True)
		with open(path, mode) as f:
			f.write("".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in rows))

	def run_dir(self, run="wf_a", sid="sess"):
		"""Return the folder of one workflow run."""
		return self.folder(sid) / "subagents" / "workflows" / run

	def make(self, run="wf_a", sid="sess", name="build-T1", agents=("x1",), meta=""):
		"""Create a workflow run with agent transcripts, a journal and a script."""
		for aid in agents:
			self.write(self.run_dir(run, sid) / ("agent-%s.jsonl" % aid), usage("m1", 100))
		self.write(self.run_dir(run, sid) / "journal.jsonl", dict(type="launched"),
		           *[dict(type="started", agentId=a, label="label " + a, phase="Build") for a in agents])
		if name:
			self.write(self.folder(sid) / "workflows" / "scripts" / ("%s-%s.js" % (name, run)), meta or "//\n")

	def end(self, run="wf_a", sid="sess", status="completed", **extra):
		"""Write the end record of a run."""
		self.write(self.folder(sid) / "workflows" / (run + ".json"), dict(status=status, **extra))

	def one(self, **kw):
		"""Scan and return the only run."""
		(row,) = workflows.scan(**kw)
		return row


class Reading(RunCase):

	"""Reading workflow runs from the host's transcript files."""
	def test_agents_tokens_and_states(self):
		"""A run's agents show their label, phase, model, effort, state and token sums despite bad lines."""
		self.make(agents=("x1", "x2"))
		x1 = self.run_dir() / "agent-x1.jsonl"
		self.write(x1, usage("m1", 100), usage("m1", 200), usage("m2", 1, model="model-b", effort="low"),
		           usage("m3", 7, model="<synthetic>"), dict(type="user", message=dict(usage=dict(output_tokens=999))),
		           dict(type="assistant", message=dict(usage="odd")), "not json\n", "[1]\n", "[" * 100000 + "\n")
		self.write(self.run_dir() / "journal.jsonl", dict(type="result", agentId="x1"), dict(type="result", agentId="../bad"), mode="a")
		self.write(self.run_dir() / "agent-x2.meta.json", dict(description="from meta", workflowPhase="Check", model="m-meta"))
		row = self.one()
		a, b = row["agents"]
		self.assertEqual((a["label"], a["phase"], a["model"], a["effort"], a["state"]), ("label x1", "Build", "model-b", "low", "DONE"))
		self.assertEqual(a["tokens"], 215 + 16)
		self.assertEqual(row["models"], {"model-a": 215 + 115, "model-b": 16})
		self.assertEqual(row["tokens"], 215 + 16 + 115)
		self.assertEqual((b["state"], b["tokens"], row["ended"], row["current"], row["behind"]), ("RUNNING", 115, False, True, False))

	def test_unknown_layout(self):
		"""Files of an unknown layout give a run with unknown fields instead of an error."""
		self.write(self.run_dir() / "agent-z.jsonl", "{half")
		self.write(self.run_dir() / "agent-z.meta.json", "nope")
		self.write(self.run_dir() / "journal.jsonl", dict(type="new-kind", agentId="z"), dict(type="started", agentId=5))
		row = self.one()
		self.assertEqual(row["name"], "wf_a")
		self.assertIsNone(row["task"])
		(a,) = row["agents"]
		self.assertEqual((a["label"], a["phase"], a["model"], a["effort"], a["tokens"], a["state"]), ("?",) * 4 + (None, "RUNNING"))

	def test_a_run_without_script_or_record_shows_its_id(self):
		"""A run with neither a script nor a record is listed under its run id."""
		self.make(name=None)
		self.assertIn("no task (master.py workflow wf_a N) workflow wf_a wf_a RUNNING", workflows.lines()[0])

	def test_journal_label_wins_over_meta(self):
		"""The label from the journal takes precedence over the one from the meta file."""
		self.make()
		self.write(self.run_dir() / "agent-x1.meta.json", dict(description="from meta"))
		self.assertEqual(self.one()["agents"][0]["label"], "label x1")

	def test_meta_fills_unknown_fields(self):
		"""The meta file supplies label, phase and model when nothing else does."""
		self.write(self.run_dir() / "agent-z.jsonl", dict(type="user"))
		self.write(self.run_dir() / "agent-z.meta.json", dict(description="from meta", workflowPhase="Check", model="m-meta"))
		(a,) = self.one()["agents"]
		self.assertEqual((a["label"], a["phase"], a["model"]), ("from meta", "Check", "m-meta"))

	def test_a_host_without_workflow_runs_answers_none(self):
		"""A provider without workflow support answers None to all workflow calls."""
		other = workflows.host_providers.get_provider("opencode")
		self.assertEqual((other.workflow_dir("x"), other.workflow_usage(usage("m", 1)), other.session_alive("x")), (None, None, None))

	def test_only_what_grew_is_read_and_half_lines_wait(self):
		"""A later scan reads only new bytes and counts a line only once it is complete."""
		self.make()
		path = self.run_dir() / "agent-x1.jsonl"
		self.assertEqual(self.one()["tokens"], 115)
		seen = []
		real = workflows._count
		with patch.object(workflows, "_count", side_effect=lambda p, a, r: (seen.append(r), real(p, a, r))):
			self.write(path, json.dumps(usage("m2", 1))[:30], mode="a")
			self.assertEqual(self.one()["tokens"], 115)
			self.write(path, json.dumps(usage("m2", 1))[30:] + "\n", mode="a")
			self.assertEqual(self.one()["tokens"], 131)
		self.assertEqual(len(seen), 1)

	def test_bounded_per_round_and_long_lines(self):
		"""Reading is limited per round, and later rounds catch up past long lines."""
		self.make()
		path = self.run_dir() / "agent-x1.jsonl"
		self.write(path, usage("m1", 100), dict(type="user", text="y" * 900), usage("m2", 1))
		with patch.object(workflows, "CHUNK", 400), patch.object(workflows, "BUDGET", 700):
			first = self.one()
			self.assertTrue(first["behind"])
			for _ in range(8):
				last = self.one()
		self.assertEqual((last["tokens"], last["behind"]), (131, False))

	def test_rest_of_a_dropped_line_is_no_record(self):
		"""The tail of a line dropped as too long is not counted as a record."""
		self.make()
		self.write(self.run_dir() / "agent-x1.jsonl", "y" * 400 + json.dumps(usage("m9", 1)) + "\n", mode="a")
		with patch.object(workflows, "CHUNK", 400):
			for _ in range(5):
				row = self.one()
		self.assertEqual(row["tokens"], 115)

	def test_record_keeps_task_and_run(self):
		"""The saved record keeps a run's task and entry after its script and folder are gone."""
		self.make()
		self.one()
		for script in (self.folder() / "workflows" / "scripts").glob("*"):
			script.unlink()
		self.assertEqual(self.one()["task"], 1)
		shutil.rmtree(self.run_dir())
		self.assertEqual(workflows.scan(), [])
		self.assertIn("wf_a", json.loads(self.record.read_text())["runs"])

	def test_budget_used_up(self):
		"""A run not fully read within the budget is marked as behind."""
		self.make(agents=("x1", "x2"))
		with patch.object(workflows, "BUDGET", 1):
			row = self.one()
		self.assertTrue(row["behind"])

	def test_values_of_unexpected_type_and_length(self):
		"""Invalid token counts and overlong labels from transcripts are cleaned."""
		self.make()
		odd = usage("m2", 1)
		odd["message"]["usage"].update(input_tokens="9", cache_creation_input_tokens=-4)
		self.write(self.run_dir() / "agent-x1.jsonl", odd, mode="a")
		self.write(self.run_dir() / "journal.jsonl", dict(type="started", agentId="x1", label="a\n  b" + "c" * 200), mode="a")
		(a,) = self.one()["agents"]
		self.assertEqual((a["tokens"], a["label"]), (115 + 1, "a b" + "c" * 77))

	def test_meta_and_end_record_are_read_once(self):
		"""An unchanged meta file and end record are not loaded a second time."""
		self.make()
		self.write(self.run_dir() / "agent-x1.meta.json", dict(description="d"))
		self.end()
		self.one()
		with patch.object(workflows, "_load", side_effect=AssertionError("read again")):
			self.assertTrue(self.one()["ended"])

	def test_task_from_name_and_meta(self):
		"""The task number comes from the run name or the script's description, not from other text."""
		cases = [("t2-gate", "", 2), ("gate_T2", "", 2), ("plain", "export const meta = {\n  name: 'p',\n  description: 'x (T2)',\n}\n", 2),
		         ("plain", "const meta = { name: 'p', phases: [{ title: 'a' }], description: 'T2' };\nconst x = 'T9'\n", 2),
		         ("plain", "const meta = {\n  name: 'p',\n}\nprompt('T9')\n", None), ("aT2b", "", None), ("plain", "say('T9')\n", None)]
		for name, meta, task in cases:
			with self.subTest(name=name, meta=meta):
				self.record.unlink(missing_ok=True)
				for old in (self.root / "projects").rglob("*.js"):
					old.unlink()
				self.make(name=name, meta=meta)
				row = self.one()
				self.assertEqual((row["task"], row["name"]), (task, name))

	def test_task_from_record_and_from_command(self):
		"""The end record supplies name and task, and a manual assignment overrides the task."""
		self.make(name=None)
		self.end(workflowName="nightly", summary="for T2")
		self.assertEqual((self.one()["name"], self.one()["task"]), ("nightly", 2))
		workflows.assign("wf_a", 1)
		self.assertEqual(self.one()["task"], 1)

	def test_end_of_a_run(self):
		"""Only a final end record ends a run, and new writing makes it live again."""
		self.make()
		self.assertFalse(self.one()["ended"])
		self.end(status="running")
		self.assertFalse(self.one()["ended"])
		self.end(status="paused")
		os.utime(self.folder() / "workflows" / "wf_a.json", (time.time() + 2, time.time() + 2))
		self.assertFalse(self.one()["ended"])
		self.end()
		os.utime(self.folder() / "workflows" / "wf_a.json", (time.time() + 4, time.time() + 4))
		row = self.one()
		self.assertEqual((row["ended"], row["agents"][0]["state"]), (True, "STOPPED"))
		later = time.time() + 60	# resumed: the run writes again
		os.utime(self.run_dir() / "journal.jsonl", (later, later))
		self.assertFalse(self.one()["ended"])

	def test_session_gone_and_quiet_run(self):
		"""A run ends when it stays quiet too long or its session process is gone."""
		self.assertEqual(workflows.QUIET_SECONDS, 3600)
		self.make()
		now = time.time()
		self.assertFalse(self.one(now=now + 3500)["ended"])
		row = self.one(now=now + 3700)	# the session is alive: the run stopped without a record
		self.assertEqual((row["ended"], row["recorded"], row["agents"][0]["state"]), (True, False, "STOPPED"))
		later = now + 3650	# it writes again
		os.utime(self.run_dir() / "agent-x1.jsonl", (later, later))
		self.assertFalse(self.one(now=now + 3700)["ended"])
		(self.root / "sessions" / "sess.json").unlink()
		self.assertFalse(self.one()["ended"])
		self.session(2 ** 22 + 12345)
		self.assertTrue(self.one()["ended"])
		with patch.object(shared.PC, "pid_alive", return_value=None):
			self.assertFalse(self.one()["ended"])	# cannot tell: not gone

	def test_status_says_when_there_is_no_record(self):
		"""The listing says when a run ended without an end record."""
		self.make()
		old = time.time() - 4000
		for path in self.run_dir().glob("*"):
			os.utime(path, (old, old))
		self.assertIn(" wf_a ENDED, no record: ", workflows.lines(True)[0])
		(row,) = workflows.proc_rows(workflows.safe_scan())
		self.assertTrue(row["what"].endswith(", ended, no record"))
		self.end()
		self.assertIn(" wf_a ENDED: ", workflows.lines(True)[0])
		(row,) = workflows.proc_rows(workflows.safe_scan())
		self.assertNotIn("no record", row["what"])

	def test_record_a_little_older_than_the_files(self):
		"""An end record slightly older than the last file writes still ends the run."""
		self.make()
		self.end()
		later = time.time() + 1
		os.utime(self.folder() / "workflows" / "wf_a.json", (later, later))
		os.utime(self.run_dir() / "journal.jsonl", (later + 0.5, later + 0.5))
		self.assertTrue(self.one()["ended"])

	def test_record_without_a_status(self):
		"""An end record without a status does not end the run."""
		self.make()
		self.write(self.folder() / "workflows" / "wf_a.json", dict(summary="x"))
		self.assertFalse(self.one()["ended"])

	def test_one_unreadable_run_hides_no_other(self):
		"""A run that cannot be read does not hide the other runs."""
		self.make()
		self.make(run="wf_b")
		(self.run_dir("wf_b") / "agent-dead.jsonl").symlink_to(self.root / "none")
		self.assertEqual([r["run"] for r in workflows.scan()], ["wf_a"])
		self.assertEqual(workflows.live_tasks(), {1})

	def test_a_lone_surrogate_can_be_printed(self):
		"""A lone surrogate in a label is replaced so that the output can be encoded."""
		self.make()
		self.write(self.run_dir() / "journal.jsonl", dict(type="started", agentId="x1", label="a\ud800b"), mode="a")
		"\n".join(workflows.lines()).encode("utf-8")
		workflows.proc_rows(workflows.safe_scan())[0]["what"].encode("utf-8")
		self.assertEqual(self.one()["agents"][0]["label"], "a?b")

	def test_control_characters_do_not_reach_the_terminal(self):
		"""Control characters in a label are not printed to the terminal."""
		self.make()
		self.write(self.run_dir() / "journal.jsonl", dict(type="started", agentId="x1", label="a\x1b[2Jb"), mode="a")
		self.assertNotIn("\x1b", "".join(workflows.lines()))

	def test_rest_of_a_dropped_line_written_in_two_parts(self):
		"""A dropped long line that arrives in several writes is still not counted."""
		self.make()
		path = self.run_dir() / "agent-x1.jsonl"
		with patch.object(workflows, "CHUNK", 400):
			self.one()
			self.write(path, "y" * 400, mode="a")
			self.one()
			self.write(path, json.dumps(usage("m9", 1)), mode="a")
			self.one()
			self.write(path, "\n", mode="a")
			self.assertEqual(self.one()["tokens"], 115)

	def test_a_half_written_last_line_does_not_hold_the_run(self):
		"""An unfinished last line does not leave the run marked as behind."""
		self.make()
		self.write(self.run_dir() / "agent-x1.jsonl", "{half", mode="a")
		self.one()
		self.assertFalse(self.one()["behind"])

	def test_deeply_nested_record(self):
		"""A deeply nested end record is ignored without crashing."""
		self.make()
		self.write(self.folder() / "workflows" / "wf_a.json", "[" * 1000000)
		self.assertFalse(self.one()["ended"])

	def test_an_agent_that_starts_again_runs(self):
		"""An agent started again after its result is shown as running."""
		self.make()
		journal = self.run_dir() / "journal.jsonl"
		self.write(journal, dict(type="result", agentId="x1"), mode="a")
		self.assertEqual(self.one()["agents"][0]["state"], "DONE")
		self.write(journal, dict(type="started", agentId="x1"), mode="a")
		self.assertEqual(self.one()["agents"][0]["state"], "RUNNING")

	def test_effort_of_another_type_is_no_effort(self):
		"""An effort value that is not text is ignored."""
		self.make()
		self.write(self.run_dir() / "agent-x1.jsonl", usage("m2", 1, effort=5), mode="a")
		self.assertEqual(self.one()["agents"][0]["effort"], "high")

	def test_long_meta_block(self):
		"""The task is found in the description of a long meta block."""
		self.make(name="plain", meta="const meta = {\n  name: 'p',\n  note: '%s',\n  description: 'T2',\n}\n" % ("n" * 500))
		self.assertEqual(self.one()["task"], 2)

	def test_a_session_id_that_is_a_path_is_not_followed(self):
		"""A session id that looks like a path does not lead the scan to another folder."""
		self.make(sid="other")
		self.lock = dict(session_id="x/../other")
		(self.root / "projects" / "x").mkdir()
		self.assertEqual(workflows.scan(), [])

	def test_runs_of_every_registered_project(self):
		"""Runs from the transcript folders of all registered projects are listed."""
		claude = shared.P.get_provider("claude")
		self.make()
		self.make(run="wf_b", sid="sess")
		shutil.move(str(self.run_dir("wf_b")), str(self.root / "b" / "sess" / "subagents" / "workflows" / "wf_b"))
		projects = SimpleNamespace(rows={"home": {}, "b": {}}, folder=lambda k: k)
		folders = {"home": str(self.root / "projects"), "b": str(self.root / "b")}
		with patch.object(home, "PROJECTS", projects), patch.object(type(claude), "transcript_dir", lambda s, d: folders[d]):
			self.assertEqual([r["run"] for r in workflows.scan()], ["wf_a", "wf_b"])

	def test_state_is_read_and_written_under_its_lock(self):
		"""The workflow record is written only while its file lock is held."""
		sf = shared.PC.state_files()
		real_lock, real_write, held, writes = sf.locked, sf.write_file, [], []

		@contextlib.contextmanager
		def locked(path, *a, **kw):
			"""Take the real lock and note the path as held."""
			with real_lock(path, *a, **kw) as handle:
				held.append(path)
				try:
					yield handle
				finally:
					held.pop()

		def write_file(path, *a, **kw):
			"""Note whether the record is written under its lock, then write it."""
			if path == str(self.record):
				writes.append(path in [str(h) for h in held])
			return real_write(path, *a, **kw)

		self.make(run="wf_lock", name="build-T1")
		self.end("wf_lock")
		proxy = SimpleNamespace(locked=locked, write_file=write_file, read_json=sf.read_json, HOOK_WAIT=sf.HOOK_WAIT)
		with patch.object(workflows, "PC", SimpleNamespace(state_files=lambda: proxy)):
			workflows.scan()
			workflows.assign("wf_lock", 1)
			workflows.book()
		self.assertEqual(writes, [True] * 3)

	def test_ended_run_without_a_task_of_an_earlier_session(self):
		"""An ended run without a task from an earlier session is reported for one day, then dropped."""
		self.make(run="wf_p", name="plain")
		self.end("wf_p")
		self.one()
		self.lock = {}
		want = "workflow wf_p ended without a task: 115 tokens not booked, name it with `master.py workflow wf_p N`"
		self.assertEqual(workflows.lines(), [want])
		self.assertEqual(workflows.lines(True), [want])
		now = time.time()
		self.assertEqual(len(workflows.scan(now=now + 86000)), 1)
		self.assertEqual(workflows.scan(now=now + 87000), [])
		self.assertEqual(workflows.scan(), [])

	def test_the_day_counts_from_the_last_end(self):
		"""The one-day limit starts at the run's last end, not at its first."""
		self.make(run="wf_p", name="plain")
		self.end("wf_p", status="running")
		self.session(2 ** 22 + 12345)
		self.lock = dict(session_id="sess")
		self.one()
		self.lock = {}
		now = time.time()
		self.assertEqual(len(workflows.scan(now=now)), 1)
		self.session(os.getpid())
		self.assertFalse(self.one(now=now)["ended"])	# resumed
		self.session(2 ** 22 + 12345)
		self.assertEqual(len(workflows.scan(now=now + 90000)), 1)

	def test_a_named_run_of_an_earlier_session_is_kept(self):
		"""A run given a task by name is still kept after the day has passed."""
		self.make(run="wf_p", name="plain")
		self.end("wf_p")
		self.one()
		self.lock = {}
		workflows.assign("wf_p", 1)
		now = time.time()
		workflows.scan(now=now)
		self.assertEqual(len(workflows.scan(now=now + 90000)), 1)

	def test_unnamed_run_of_the_current_session_stays(self):
		"""An ended run of the current session without a task is never dropped as old."""
		self.make(run="wf_p", name="plain")
		self.end("wf_p")
		now = time.time()
		self.one(now=now)
		self.assertEqual(len(workflows.scan(now=now + workflows.ORPHAN_SECONDS + 60)), 1)

	def test_live_unnamed_run_of_an_earlier_session(self):
		"""A still running run of an earlier session is not reported as ended without a task."""
		self.make(run="wf_p", name="plain")
		self.one()
		self.lock = {}	# now a run of an earlier session, still writing
		(line, *_) = workflows.lines()
		self.assertIn("wf_p RUNNING", line)
		self.assertNotIn("ended without a task", line)

	def test_a_run_failing_with_another_error_hides_no_other(self):
		"""An unexpected error while reading one run leaves the other runs listed."""
		self.make()
		self.make(run="wf_b")
		real = workflows._read_agents

		def read(prov, run_dir, rec, budget):
			"""Fail for the second run and read the others."""
			if run_dir.endswith("wf_b"):
				raise TypeError("odd")
			real(prov, run_dir, rec, budget)

		with patch.object(workflows, "_read_agents", read):
			self.assertEqual([r["run"] for r in workflows.scan()], ["wf_a"])

	def test_grown_run_of_an_earlier_session_is_kept(self):
		"""A booked run of an earlier session is kept when it grew after booking."""
		self.make(run="wf_g")
		self.end("wf_g")
		workflows.book()
		self.lock = {}
		self.write(self.run_dir("wf_g") / "agent-x1.jsonl", usage("m5", 5), mode="a")
		self.end("wf_g")
		later = time.time() + 3
		os.utime(self.folder() / "workflows" / "wf_g.json", (later, later))
		self.assertEqual(len(workflows.scan()), 1)

	def test_live_booked_run_of_an_earlier_session_is_kept(self):
		"""A booked run of an earlier session is kept while it runs again."""
		self.make(run="wf_l")
		self.end("wf_l")
		workflows.book()
		self.lock = {}
		self.end("wf_l", status="running")
		later = time.time() + 3
		os.utime(self.folder() / "workflows" / "wf_l.json", (later, later))
		self.assertEqual(len(workflows.scan()), 1)

	def test_session_alive(self):
		"""The provider reports a session as alive, gone or unknown from its session files."""
		claude = shared.P.get_provider("claude")
		self.assertIs(claude.session_alive("sess"), True)
		self.assertIsNone(claude.session_alive("other"))
		self.session(2 ** 22 + 12345)
		self.assertIs(claude.session_alive("sess"), False)
		os.environ["SESSION_MASTER_CLAUDE_SESSIONS_DIR"] = str(self.root / "none")
		self.assertIsNone(claude.session_alive("sess"))

	def test_only_master_session_and_followed_runs(self):
		"""With a master lock only its session's runs and already followed runs are listed."""
		self.make()
		self.make(run="wf_o", sid="other")
		self.make(run="not-a-run")
		self.assertEqual([r["run"] for r in workflows.scan()], ["wf_a"])
		self.lock = dict(session_id="other")
		self.assertEqual({r["run"]: r["current"] for r in workflows.scan()}, {"wf_a": False, "wf_o": True})
		self.lock = {}
		self.assertEqual(len(workflows.scan()), 2)
		for path in self.run_dir().glob("*"):
			path.unlink()
		self.run_dir().rmdir()
		self.assertEqual([r["run"] for r in workflows.scan()], ["wf_o"])
		self.assertNotIn("wf_a", json.loads(self.record.read_text())["runs"])

	def test_nothing_without_runs_and_failures_are_silent(self):
		"""No runs write no record, and a failing scan gives empty results."""
		self.assertEqual(workflows.scan(), [])
		self.assertFalse(self.record.exists())
		self.make()
		with patch.object(workflows, "scan", side_effect=ValueError("odd")):
			self.assertEqual((workflows.lines(), workflows.safe_scan(), workflows.live_tasks()), ([], [], set()))

	def test_live_tasks_read_no_agent_file(self):
		"""Finding the tasks with live runs does not read agent transcripts."""
		self.make()
		self.make(run="wf_b", name="build-T2")
		self.make(run="wf_c", name="plain")
		self.end(run="wf_b")
		with patch.object(workflows, "_read_agents", side_effect=AssertionError):
			self.assertEqual(workflows.live_tasks(), {1})


class Booking(RunCase):

	"""Booking of the tokens of ended workflow runs to their tasks."""
	def events(self):
		"""Return the ledger token events of the current run."""
		return [(e["id"], e["tokens"], e.get("model"), e["agent"]) for e in submod("ledger").ledger_events(False)
		        if e.get("event") == "tokens" and e.get("agent", "").startswith(self.run)]

	def start(self, run, **kw):
		"""Create a run that used two models and remember its id."""
		self.run = run
		self.make(run=run, **kw)
		self.write(self.run_dir(run) / "agent-x1.jsonl", usage("m2", 1, model="model-b"), mode="a")

	def test_booked_once_and_growth_later(self):
		"""An ended run is booked once per model, and later growth is added once."""
		self.start("wf_once")
		workflows.book()
		self.assertEqual(self.events(), [])
		self.end("wf_once")
		workflows.book()
		workflows.book()
		want = [(1, 115, "model-a", "wf_once"), (1, 16, "model-b", "wf_once")]
		self.assertEqual(self.events(), want)
		self.record.unlink()
		workflows.book()
		self.assertEqual(self.events(), want)
		self.write(self.run_dir("wf_once") / "agent-x1.jsonl", usage("m3", 5), mode="a")
		self.end("wf_once")
		os.utime(self.folder() / "workflows" / "wf_once.json", (time.time() + 9, time.time() + 9))
		workflows.book()
		self.assertEqual(self.events(), want + [(1, 20, "model-a", "wf_once")])
		kinds = {e.get("agent_kind") for e in submod("ledger").ledger_events(False) if e.get("agent") == "wf_once"}
		self.assertEqual(kinds, {"workflow"})

	def test_unknown_model_is_booked_without_a_name(self):
		"""Tokens of a model that is not named are booked without a model."""
		self.start("wf_nom")
		self.write(self.run_dir("wf_nom") / "agent-x1.jsonl", dict(type="assistant", message=dict(id="m9", usage=dict(output_tokens=3))), mode="a")
		self.end("wf_nom")
		workflows.book()
		self.assertIn((1, 3, None, "wf_nom"), self.events())

	def test_booked_run_of_an_earlier_session_is_dropped(self):
		"""A booked run of an earlier session is no longer listed."""
		self.start("wf_drop")
		self.end("wf_drop")
		workflows.book()
		self.assertEqual(len(workflows.scan()), 1)
		self.lock = {}
		self.assertEqual(workflows.scan(), [])

	def test_not_master_no_task_unknown_task_unread(self):
		"""Nothing is booked for a partly read run, a non-master session or an unknown task."""
		self.start("wf_no")
		self.end("wf_no")
		with patch.object(workflows, "BUDGET", 1):
			workflows.book()
		self.assertEqual(self.events(), [])
		self.blocked = "other"
		workflows.book()
		self.assertEqual(self.events(), [])
		self.blocked = None
		workflows.assign("wf_no", 999)
		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			workflows.book()
		self.assertEqual((self.events(), err.getvalue()), ([], ""))

	def test_a_partly_read_run_waits(self):
		"""A run that is not yet fully read is booked only after the rest is read."""
		self.start("wf_part")
		self.end("wf_part")
		with patch.object(workflows, "CHUNK", len(json.dumps(usage("m1", 100))) + 5):
			workflows.book()
			self.assertEqual(self.events(), [])
			workflows.book()
		self.assertEqual(len(self.events()), 2)

	def test_refused_write_is_tried_again(self):
		"""A booking the ledger did not store is repeated in the next round."""
		self.start("wf_ref")
		self.end("wf_ref")
		with patch.object(submod("ledger"), "task_tokens_add"):
			workflows.book()
		workflows.book()
		self.assertEqual(len(self.events()), 2)

	def test_growth_is_not_lost_with_the_record(self):
		"""Losing the workflow record does not lose or double the tokens added afterwards."""
		self.start("wf_lost")
		self.end("wf_lost")
		workflows.book()
		self.record.unlink()
		self.write(self.run_dir("wf_lost") / "agent-x1.jsonl", usage("m3", 5), mode="a")
		self.end("wf_lost")
		later = time.time() + 3
		os.utime(self.folder() / "workflows" / "wf_lost.json", (later, later))
		workflows.book()
		self.assertEqual(sum(t for _, t, m, _ in self.events() if m == "model-a"), 135)
		workflows.book()
		self.assertEqual(len(self.events()), 3)
		self.write(self.run_dir("wf_lost") / "agent-x1.jsonl", usage("m4", 5), mode="a")
		self.end("wf_lost")
		later += 3
		os.utime(self.folder() / "workflows" / "wf_lost.json", (later, later))
		workflows.book()
		self.assertEqual(sum(t for _, t, m, _ in self.events() if m == "model-a"), 155)

	def test_a_model_name_that_starts_another_keeps_its_own_tokens(self):
		"""A model whose name begins another model's name is counted separately."""
		self.run = "wf_pre"
		self.make(run="wf_pre")
		path = self.run_dir("wf_pre") / "agent-x1.jsonl"
		self.write(path, usage("m1", 100, model="m-a-fast"))
		self.end("wf_pre")
		workflows.book()
		self.write(path, usage("m2", 1, model="m-a"), mode="a")
		self.end("wf_pre")
		later = time.time() + 3
		os.utime(self.folder() / "workflows" / "wf_pre.json", (later, later))
		workflows.book()
		self.assertEqual(sorted((m, t) for _, t, m, _ in self.events()), [("m-a", 16), ("m-a-fast", 115)])

	def test_quiet_end_and_resume_book_only_the_growth(self):
		"""A run that went quiet and resumed is booked only for its new tokens."""
		self.start("wf_quiet")
		old = time.time() - 4000
		for path in self.run_dir("wf_quiet").glob("*"):
			os.utime(path, (old, old))
		workflows.book()
		self.write(self.run_dir("wf_quiet") / "agent-x1.jsonl", usage("m3", 5), mode="a")
		workflows.book()	# running again: nothing
		self.assertEqual(sum(t for _, t, m, _ in self.events() if m == "model-a"), 115)
		for path in self.run_dir("wf_quiet").glob("*"):
			os.utime(path, (old, old))
		workflows.book()
		self.assertEqual(sum(t for _, t, m, _ in self.events() if m == "model-a"), 135)

	def test_a_closed_task_gets_its_tokens(self):
		"""Tokens of a run are booked to its task even after that task is closed."""
		self.start("wf_done", name="build-T3")
		subprocess.run([sys.executable, "-B", os.path.join(KIT, "master.py"), "t-add", "--title", "three", "text"], check=True,
		               stdout=subprocess.DEVNULL, cwd=HOME)
		ledger = submod("ledger")
		_, opened, _ = ledger.t_load()
		number = max(ledger.t_num(b) for b in opened)
		workflows.assign("wf_done", number)
		subprocess.run([sys.executable, "-B", os.path.join(KIT, "master.py"), "t-done", str(number), "finished"], check=True,
		               stdout=subprocess.DEVNULL, cwd=HOME)
		self.assertNotIn(number, [ledger.t_num(b) for b in ledger.t_load()[1]])
		self.end("wf_done")
		workflows.book()
		self.assertEqual({e[0] for e in self.events()}, {number})

	def test_booking_prints_nothing_on_stdout(self):
		"""Booking during the watchdog check writes nothing to standard output."""
		self.start("wf_mute")
		self.end("wf_mute")
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			overview.watchdog_lines()
		self.assertEqual(len(self.events()), 2)
		self.assertEqual(out.getvalue(), "")

	def test_a_write_the_ledger_refuses_is_said_by_the_ledger(self):
		"""A write refused by the ledger is reported once, by the ledger only."""
		self.start("wf_mode")
		self.end("wf_mode")
		err = io.StringIO()
		with patch.object(sys.modules["smk.ledger.places"], "ledger_mode", return_value=False), contextlib.redirect_stderr(err):
			workflows.book()
		self.assertIn("task tokens need the ledger", err.getvalue())
		self.assertNotIn("workflow tokens not booked", err.getvalue())

	def test_failure_is_a_warning(self):
		"""A failing scan during booking prints a warning."""
		err = io.StringIO()
		with patch.object(workflows, "scan", side_effect=ValueError("odd")), contextlib.redirect_stderr(err):
			workflows.book()
		self.assertIn("workflow tokens not booked (odd)", err.getvalue())


class Views(RunCase):

	"""Workflow runs in the terminal views and commands."""
	def test_lines(self):
		"""The listing shows each run with its task, counts and agents, and hides ended runs by default."""
		self.make(agents=("x1", "x2"))
		self.write(self.run_dir() / "journal.jsonl", dict(type="result", agentId="x2"), mode="a")
		self.make(run="wf_n", name="plain")
		out = workflows.lines()
		self.assertIn("T1 workflow build-T1 wf_a RUNNING: 1 running, 1 done, 230 tokens", out)
		self.assertIn("    label x1 [Build] model-a effort high, 115 tokens, running", out)
		self.assertIn("no task (master.py workflow wf_n N) workflow plain wf_n RUNNING: 1 running, 0 done, 115 tokens", out)
		self.end()
		self.end("wf_n")
		self.assertEqual([x.split()[0] for x in workflows.lines() if not x.startswith(" ")], ["no"])
		self.assertEqual(len([x for x in workflows.lines(True) if not x.startswith(" ")]), 2)
		self.lock = {}
		self.assertEqual([x.split()[1] for x in workflows.lines()], ["wf_n"])

	def test_live_workers(self):
		"""A task's live workers are the running agents, or the run itself between phases."""
		self.make(agents=("x1", "x2"))
		own = [dict(agent="job")]
		entry = lambda name: dict(agent=name, run_id="wf_a", state="RUNNING", wait=None)
		self.assertEqual(workflows.live_workers(1, own, workflows.safe_scan()), own + [entry("wf_a/x1"), entry("wf_a/x2")])
		self.assertEqual(workflows.live_workers(2, own, workflows.safe_scan()), own)
		self.write(self.run_dir() / "journal.jsonl", dict(type="result", agentId="x1"), dict(type="result", agentId="x2"), mode="a")
		self.assertEqual(workflows.live_workers(1, [], workflows.safe_scan()), [entry("wf_a")])	# between two phases
		self.end()
		self.assertEqual(workflows.live_workers(1, [], workflows.safe_scan()), [])

	def test_proc_rows(self):
		"""Process rows of runs carry agent details and the task, or say there is none."""
		self.make()
		self.make(run="wf_n", name="plain")
		rows = {r["run_id"]: r for r in workflows.proc_rows(workflows.safe_scan())}
		self.assertEqual(rows["wf_a"], dict(kind="agent", source="workflow", name="wf_a/x1", owner="", devices=[], status="",
		                 state="RUNNING", model="model-a", effort="high", run_id="wf_a", tasks=[1],
		                 what="workflow build-T1, label x1 [Build], 115 tokens"))
		self.assertNotIn("tasks", rows["wf_n"])
		self.assertTrue(rows["wf_n"]["what"].endswith(", no task"))
		self.end()
		self.assertEqual(len(workflows.proc_rows(workflows.safe_scan())), 2)
		self.lock = {}
		self.assertEqual([r["run_id"] for r in workflows.proc_rows(workflows.safe_scan())], ["wf_n"])

	def printed(self, fn, *args, **kw):
		"""Call a function and return what it printed."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			fn(*args, **kw)
		return out.getvalue()

	def test_status_all_and_procs(self):
		"""The status and process listings include workflow lines and book tokens."""
		with patch.object(workflows, "lines", return_value=["RUNLINE"]) as lines, patch.object(workflows, "book") as book:
			text = self.printed(overview.status_all, full=True)
			self.assertIn("RUNLINE", text)
			self.assertNotIn("no running agents", text)
			lines.assert_called_once_with(True)
			book.assert_called_once_with()
			lines.reset_mock()
			self.assertIn("RUNLINE", self.printed(overview.procs_list, show_all=True))
			lines.assert_called_once_with(True)
		with patch.object(workflows, "lines", return_value=[]):
			self.assertIn("no running agents", self.printed(overview.status_all))

	def test_watchdog_books_only_when_marking(self):
		"""The watchdog books tokens only when it is allowed to mark."""
		with patch.object(workflows, "book") as book:
			overview.watchdog_lines(mark=False)
			book.assert_not_called()
			overview.watchdog_lines()
			book.assert_called_once_with()

	def test_command(self):
		"""The workflow command lists runs and assigns a task, rejecting bad input and non-master sessions."""
		self.make(run="wf_cmd", name="plain")
		self.assertIn("wf_cmd", self.printed(agent_commands.cmd_workflow, "workflow", []))
		for args in (["wf_cmd"], ["wf_cmd", "T999"], ["wf_cmd", "1,2"], ["wf_gone", "1"]):
			with self.subTest(args=args), self.assertRaises(SystemExit):
				agent_commands.cmd_workflow("workflow", args)
		self.blocked = "lead"
		with self.assertRaises(SystemExit):
			agent_commands.cmd_workflow("workflow", ["wf_cmd", "1"])
		self.blocked = None
		with self.assertRaises(SystemExit):
			agent_commands.cmd_workflow("workflow", ["wf_cmd", "1", "x"])
		self.blocked = "lead"
		self.assertIsNone(self.one()["task"])
		self.blocked = None
		self.assertEqual(self.printed(agent_commands.cmd_workflow, "workflow", ["wf_cmd", "T2"]), "wf_cmd -> T2\n")
		self.assertEqual(self.one()["task"], 2)
		self.lock = {}
		self.record.unlink()
		self.assertEqual(self.printed(agent_commands.cmd_workflow, "workflow", []), "no workflow runs\n")
		row = next(c for c in table.COMMANDS.values() if c.name == "workflow") if hasattr(table.COMMANDS, "values") \
			else next(c for c in table.COMMANDS if c.name == "workflow")
		self.assertIs(row.handler, agent_commands.cmd_workflow)
		self.assertIn("workflow [RUN N]", helptext.HELP["workflow"])


class Dashboard(RunCase):

	"""Workflow runs on the dashboard and in the task loop."""
	def test_rows_under_their_task(self):
		"""Live agents of runs are listed before a limited number of finished ones, under their task."""
		rows = [dict(kind="agent", name="wf_a/done%d" % i, state="DONE", run_id="wf_a", tasks=[1]) for i in range(3)]
		rows += [dict(kind="agent", name="wf_a/live", state="RUNNING", run_id="wf_a", tasks=[1]),
		         dict(kind="agent", name="wf_b/live", state="RUNNING", run_id="wf_b")]
		self.make(agents=("live",))
		for projects in (None, SimpleNamespace(rows={"home": {}}, folder=lambda k: HOME)):
			with patch.object(workflows, "proc_rows", return_value=[dict(r) for r in rows]), \
			     patch.object(task_tokens, "FINISHED_PROCS_MAX", 2):
				data = snapshot_live._collect_live()
			shown = [p["name"] for p in data["procs"] if p["name"].startswith("wf_")]
			self.assertEqual(shown, ["wf_a/live", "wf_b/live", "wf_a/done0", "wf_a/done1"])
			tasks = {t["id"]: t["live_workers"] for t in data["tasks_detail"]}
			self.assertEqual(tasks[1], [dict(agent="wf_a/live", run_id="wf_a", state="RUNNING", wait=None)])
			self.assertEqual(tasks[2], [])

	def test_row_has_the_project_of_its_task(self):
		"""A run's process row gets the project of its task, open or recently done."""
		rows = [dict(kind="agent", name="wf_%d/a" % n, state="RUNNING", run_id="wf_%d" % n, tasks=[n]) for n in (1, 2)]
		items = lambda n: [dict(id=n, project_id="p%d" % n, state="idle", blockers=[], waiting_questions=[], answered_questions=[])]
		with patch.object(shared.M, "PROJECTS", SimpleNamespace(rows={"home": {}}, folder=lambda k: HOME)), \
		     patch.object(workflows, "proc_rows", return_value=rows), patch.object(shared.M, "entry_key", create=True), \
		     patch.object(snapshot_live.tasks, "_collect_tasks_detail", return_value=([], items(1))), \
		     patch.object(snapshot_live.tasks, "_collect_recent_done_tasks", return_value=items(2)):
			data = snapshot_live._collect_live()
		self.assertEqual({p["name"]: p["project_id"] for p in data["procs"] if p["name"].startswith("wf_")},
		                 {"wf_1/a": "p1", "wf_2/a": "p2"})

	def test_task_dialog_shows_the_run(self):
		"""The task dialog shows the live agents of a run."""
		self.make()
		from smk.dashboard import task_dialog
		item, is_open, _ = task_dialog.read(1, False)
		self.assertTrue(is_open)
		self.assertEqual(item["live_workers"], [dict(agent="wf_a/x1", run_id="wf_a", state="RUNNING", wait=None)])


class Reminders(unittest.TestCase):
	"""A task with a live run."""

	def meta(self, **kw):
		"""Return task metadata for a task with a live workflow, with overrides."""
		return dict(dict(open=True, title="one", ledger_status="", workflow=True), **kw)

	def test_titles_carry_the_flag(self):
		"""Only titles of tasks with a live run carry the workflow flag."""
		with patch.object(workflows, "live_tasks", return_value={1, 77}):
			titles = tp._load_ledger_titles(HOME, shared.M)
		self.assertIs(titles[1]["workflow"], True)
		self.assertNotIn("workflow", titles[2])
		self.assertNotIn(77, titles)
		with patch.object(workflows, "live_tasks", side_effect=OSError):
			self.assertIn(1, tp._load_ledger_titles(HOME, shared.M))

	def test_no_start_stall_or_unclosed(self):
		"""A task with a live workflow is not reported as pending, stalled or unclosed."""
		rows = [dict(task_id=2, state="in_progress", updated_at=1), dict(task_id=3, state="done")]
		titles = {1: self.meta(), 2: self.meta(), 3: self.meta()}
		self.assertEqual(tp._loop_tasks(titles, rows, 100000), dict(pending=[], stalled=[], unclosed=[]))
		for m in titles.values():
			del m["workflow"]
		self.assertEqual(tp._loop_tasks(titles, rows, 100000), dict(pending=[1], stalled=[2], unclosed=[3]))

	def test_no_agents_done_and_no_repair(self):
		"""A live workflow keeps its task from being marked done or resumed by the loop."""
		agents = [dict(kind="agent", agent="job", tasks=[1])]
		row = dict(task_id=1, state="in_progress", origin="agent", owner_run="r")
		with patch.object(tp, "_facts", return_value=dict(state="DONE", active=False, line="x")):
			self.assertEqual(tp._agents_done_tasks({1: self.meta()}, [], agents, HOME), [])
			self.assertEqual(tp._agents_done_tasks({1: self.meta(workflow=False)}, [], agents, HOME), [1])
		done = dict(open=False, closed_revision=1, ledger_status="", workflow=True)
		self.assertEqual(tp._repair(row, [], HOME, done)[1], "done")
		resumed = dict(row, origin="pause", state="idle", updated_at=1)
		self.assertIsNone(tp._repair(resumed, [], HOME, self.meta(resumed_at=5)))
		self.assertEqual(tp._repair(resumed, [], HOME, self.meta(resumed_at=5, workflow=False))[0], "resume")

	def test_no_missing_owner_and_no_ready(self):
		"""A task with a live workflow gets no missing-owner or ready-to-start message."""
		def messages(flag, wait=None):
			"""Return the dependency messages for one task with or without the workflow flag."""
			activity = dict(titles={1: self.meta(workflow=flag)}, rows={1: dict(state="idle" if wait else "blocked")}, agents=[],
			                busy=set(), unusable={}, waits={1: wait} if wait else {})
			return [m[1] for m in tp._dependency_messages(activity, SimpleNamespace(_epoch=lambda x: None), ()) if m[1]]
		with patch.object(tp, "_wait_history", return_value=({}, {}, {}, {})):
			self.assertEqual(messages(True), [])
			self.assertIn("no owner", messages(False)[0])
			wait = dict(on=["T2"], remaining=[], paused=False)
			self.assertFalse([m for m in messages(True, wait) if m.startswith(tp.START_PREFIX)])
			self.assertTrue([m for m in messages(False, wait) if m.startswith(tp.START_PREFIX)])


if __name__ == "__main__":
	unittest.main()

"""Deterministic checks of shared task dependencies, terminal links and release eligibility."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import master

ledger = master._submod("ledger")
progress = tkit.load_path("task_progress", ROOT / "examples/plugins/task_progress.py")


class Dependencies(unittest.TestCase):
	"""Replay the same ledger before and after dependencies are satisfied."""

	def setUp(self):
		"""Build a ledger with one question and two tasks, one waiting on both."""
		self.events = [
			{"kind": "q", "id": 222, "event": "add", "title": "Decision", "date": "2026-12-16"},
			{"kind": "t", "id": 232, "event": "add", "title": "First task", "date": "2026-12-16"},
			{"kind": "t", "id": 233, "event": "add", "title": "Follow-up", "date": "2026-12-16",
			 "on": ["Q222", "T232", "version 11.10.0"]},
		]

	def replay(self, version):
		"""Read the follow-up with its current dependency metadata."""
		active, dependencies = {}, {}
		with patch.object(master, "kit_version", return_value=version):
			blocks, _ = ledger.ledger_replay("t", self.events, active_waits=active, dependencies=dependencies)
		return blocks, active, dependencies

	def test_mixed_wait(self):
		"""Every dependency must clear, with numeric version comparisons."""
		blocks, active, dependencies = self.replay("11.9.19")
		self.assertEqual(ledger.task_block_info(active[233])["blocked_by"], self.events[-1]["on"])
		self.assertIn("Blocked by: Q222, T232, version 11.10.0", ledger._display_task_block(blocks[-1], active[233]))
		self.assertEqual(ledger.question_task_waits(dependencies)[222][0]["remaining"], ["T232", "version 11.10.0"])
		self.events.extend([{"kind": "q", "id": 222, "event": "answer"}, {"kind": "t", "id": 232, "event": "prerelease"}])
		for version in ("unknown", "11.9.20"):
			self.assertEqual(self.replay(version)[1][233]["remaining"], ["version 11.10.0"])
		for version in ("11.10.0", "12.0.0"):
			self.assertFalse(self.replay(version)[1])

	def test_parse_and_cycle(self):
		"""Add, edit and block accept the same syntax and reject invalid dependencies."""
		self.assertEqual(ledger._task_wait_refs("after q222, after T232, after version 11.10.0, T232"),
		                 self.events[-1]["on"])
		with self.assertRaisesRegex(master.KitError, "not: version 11.10"):
			ledger._task_wait_refs("after version 11.10")
		with self.assertRaisesRegex(master.KitError, "no such question or task: T999"):
			ledger._check_task_wait({"kind": "t", "event": "add", "id": None, "on": ["T999"]}, self.events)
		with self.assertRaisesRegex(master.KitError, "T232 -> T233 -> T232"):
			ledger._check_task_wait({"kind": "t", "event": "set", "id": 232, "on": ["T233"]}, self.events)
		self.events.append({"kind": "t", "event": "set", "id": 233, "on": ledger._task_wait_refs("none", allow_clear=True)})
		self.assertFalse(self.replay("11.9.19")[1])

	def test_live_version_in_loop(self):
		"""A version change is visible to the loop even with an older task view on disk."""
		self.events[-1]["on"] = ["version 11.10.0"]
		blocks, _, _ = self.replay("11.9.19")
		with TemporaryDirectory() as folder:
			path = Path(folder) / "tasks.md"
			path.write_text("## Open\n" + "\n".join(blocks), encoding="utf-8")
			live = SimpleNamespace(t_load=lambda: ("", self.replay("11.10.0")[0], []), t_num=ledger.t_num, q_field=ledger.q_field)
			with patch.dict(os.environ, MASTER_TASKS_FILE=str(path)):
				self.assertEqual(progress._load_ledger_titles(folder, SimpleNamespace()), {})
				stale = progress._load_ledger_titles(folder, SimpleNamespace(t_load=lambda: ("", blocks, []), t_num=ledger.t_num, q_field=ledger.q_field))
				fresh = progress._load_ledger_titles(folder, live)
			self.assertEqual(progress._loop_tasks(stale, (), 0)["pending"], [232])
			self.assertEqual(progress._loop_tasks(fresh, (), 0)["pending"], [232, 233])

	def test_old_block_and_release(self):
		"""Old block and release events retain their shape, archive watermarks and paused behavior."""
		refs = self.events[-1].pop("on")
		self.events.extend([dict(kind="t", id=233, event="block", on=refs, reason="review"),
		                    dict(kind="t", id=233, event="pause"), dict(kind="q", id=222, event="answer"),
		                    dict(kind="t", id=232, event="done"), dict(kind="t", id=233, event="wait_release")])
		announced, waits = set(), {}
		ledger.ledger_replay("t", self.events, waits, announced=announced)
		self.assertEqual((waits[233][:2], announced), ((refs, "review"), {233}))
		self.assertTrue(self.replay("11.9.19")[2][233]["paused"])
		self.events = [e for e in self.events if e["id"] == 233] + [
			dict(kind="t", event="watermark", max_id=232, id=0), dict(kind="q", event="watermark", max_id=222, id=0),
			dict(kind="t", event="resume", id=233)]
		self.assertEqual(self.replay("11.9.19")[1][233]["remaining"], refs[2:])
		self.assertFalse(self.replay("11.10.0")[1])

	def test_job_date_and_action(self):
		"""A handoff is outstanding, dates honor offsets, and action keys belong to a single wait."""
		refs = ledger._task_wait_refs("agent Build, date 2030-01-01T01:00+01:00, author ok Review output")
		self.events[-1]["on"] = refs
		self.events.append(dict(kind="t", id=232, event="block", on=refs[2:]))
		job = dict(kind="agent", agent="Build", status="report")
		with patch.object(master, "read_procs", return_value=[job]), patch.object(master, "status_final", return_value=None) as final:
			with patch("time.time", return_value=1893455999):
				blocks, active, _ = self.replay("unknown")
				self.assertEqual(active[233]["remaining"], refs)
				self.assertTrue(ledger.is_held(blocks[-1]))
			with patch("time.time", return_value=1893456000):
				final.return_value = "STATUS: DONE"
				self.assertEqual(self.replay("unknown")[1][233]["remaining"], refs[2:])
				self.events.append(dict(kind="t", id=233, event="dep_done", key="ok"))
				self.assertEqual(set(self.replay("unknown")[1]), {232})
				self.events.append(dict(kind="t", id=233, event="block", on=refs))
				self.assertEqual(self.replay("unknown")[1][233]["remaining"], refs[2:])
		for value in ("date 2030-02-31", "date 2030-01-01T25:00", "agent", "author", "author x A, author x B"):
			with self.assertRaises(master.KitError):
				ledger._task_wait_refs(value)

	def test_dependency_inbox(self):
		"""Consecutive leased rounds send one update per change, survive restart and retry only failed posts."""
		with TemporaryDirectory() as folder:
			path = str(Path(folder) / "seen.json")
			messages = []
			def tick(version="11.9.19", post=None):
				"""Take a fresh snapshot each round and use a persistent receipt file."""
				activity = dict(agents=[], rows={}, busy=set(), unusable={})
				with patch.object(master, "kit_version", return_value=version), patch.object(master, "ledger_events", return_value=self.events):
					activity["titles"] = progress._load_ledger_titles(folder, master, activity)
				progress._nudge_dependencies(path, activity, ledger, 100, post or (lambda line, project: not messages.append(line)))
			tick()
			self.assertFalse(messages)
			self.events.extend([dict(kind="q", id=222, event="answer", text="yes"), dict(kind="q", id=222, event="handled")])
			tick()
			tick()
			self.assertEqual(len(messages), 1)
			self.assertIn("Q222 closed", messages[0])
			self.events.append(dict(kind="t", id=232, event="prerelease", reason="tests passed"))
			tick()
			self.assertIn("T232 closed", messages[-1])
			self.events.append(dict(kind="t", id=232, event="done"))
			tick("11.10.0", post=lambda line, project: False)
			tick("11.10.0")
			tick("11.10.0")
			self.assertEqual(len(messages), 4)
			self.assertIn("version 11.10.0 closed", messages[2])
			self.assertEqual(messages[-1], "Start T233: dependencies closed.")
			self.events.extend([dict(kind="t", id=232, event="reopen"), dict(kind="t", id=232, event="done", text="rechecked")])
			tick("11.10.0")
			self.assertIn("T232 closed", messages[-2])
			self.assertEqual(messages[-1], "Start T233: dependencies closed.")
			self.events.append(dict(kind="t", id=232, event="reopen"))
			tick("11.10.0")
			self.events.extend([dict(kind="t", id=232, event="done"), dict(kind="t", id=233, event="set", category="docs")])
			tick("11.10.0")
			self.assertEqual(len(messages), 6)

	def test_hourly(self):
		"""Untracked work is reminded and honors both question links and active workers."""
		with TemporaryDirectory() as folder:
			path = str(Path(folder) / "seen.json")
			titles = {n: dict(open=True, title="Check", ledger_status="open") for n in range(1, 7)}
			rows = {n: dict(state="blocked" if n != 2 else "in_progress", note="recheck later") for n in titles}
			activity = dict(titles=titles, rows=rows, agents=[dict(agent="test", tasks=[3])],
			                events=[dict(kind="q", event="add", id=1, task=4), dict(kind="t", event="link", id=5, q=[1])],
			                waits={6: dict(on=["Q1"], remaining=["Q1"])})
			messages = []
			for now, count in ((0, 2), (3599, 2), (3600, 4)):
				progress._nudge_dependencies(path, activity, ledger, now, lambda text, project: not messages.append(text))
				self.assertEqual(len(messages), count)
			self.assertEqual([line.split()[0] for line in messages], ["T1", "T2"] * 2)
			self.assertTrue(all(line.endswith("): no owner, update or t-block.") for line in messages))

	def test_dependency_switches(self):
		"""Silencing dependency changes leaves the separate ready notice and unowned schedule intact."""
		with TemporaryDirectory() as folder:
			path = str(Path(folder) / "seen.json")
			messages = []
			activity = dict(titles={1: dict(open=True, title="Test", ledger_status="open"), 2: dict(open=True)},
			                rows={1: dict(state="in_progress")}, agents=[], busy=set(), unusable={},
			                waits={2: dict(on=["Q1"], remaining=[], paused=False)})
			rules = dict(dependency_closed=dict(enabled=False), unowned=dict(seconds=90))
			for now in (0, 89, 90):
				progress._nudge_dependencies(path, activity, ledger, now, lambda text, project: not messages.append(text), rules)
			self.assertEqual(len(messages), 3)
			self.assertEqual(messages[1], "Start T2: dependencies closed.")
			self.assertEqual(messages[0], messages[2])
			self.assertIn("no owner", messages[0])

	def test_cli_waits(self):
		"""Exercise the built-in and plugin handlers with a private ledger and a fake owner."""
		from smk.cli import item_commands
		with TemporaryDirectory() as folder:
			root = Path(folder)
			api = Mock(project_dir=folder, state_dir=folder)
			loaded = [dict(state="loaded", task_progress=progress)]
			progress.register(api)
			estimate = next(c.args[1] for c in api.command.call_args_list if c.args[0] == "t-est")
			out = StringIO()
			with patch.dict(os.environ, MASTER_LEDGER_FILE=str(root/"ledger.jsonl"), MASTER_TASKS_FILE=str(root/"tasks.md"),
			                MASTER_QUESTIONS_FILE=str(root/"questions.md")), patch.dict(sys.modules, {"__main__": master}), \
			     patch.multiple(master, GUARD=str(root/"guard"), STATE=folder, session_pid=Mock(return_value=123),
			                    master_blocks=Mock(return_value=None), read_lock=Mock(return_value={}), current_fence_token=Mock(return_value=0),
			                    plugin_event=Mock(), load_plugins=Mock(return_value=loaded)), redirect_stdout(out):
				item_commands.cmd_t_add("t-add", ["--title", "Draft", "--on", "version 1.0.0, author review Confirm draft", "Text"])
				ledger.t_list()
				self.assertIn("waits: author review Confirm draft (open)", out.getvalue())
				self.assertIn("retry when the action is confirmed with t-dep-done 1 review", out.getvalue())
				self.assertNotIn("version 1.0.0 (closed)", out.getvalue())
				with self.assertRaises(master.KitError):
					item_commands.cmd_t_dep_done("t-dep-done", ["1", "unknown"])
				item_commands.cmd_t_dep_done("t-dep-done", ["1", "review"])
				with self.assertRaises(master.KitError):
					item_commands.cmd_t_dep_done("t-dep-done", ["1", "review"])
				out.seek(0)
				out.truncate()
				ledger.t_list()
				ledger.t_list(flat=True)
				self.assertNotIn("waits:", out.getvalue())
				self.assertNotIn("retry when", out.getvalue())
				ledger.item_show("t", 1)
				self.assertIn("waits: version 1.0.0 (closed), author review Confirm draft (closed)", out.getvalue())
				out.seek(0)
				out.truncate()
				ledger.t_list(full=True)
				self.assertIn("version 1.0.0 (closed)", out.getvalue())
				ledger.t_resume(1)
				self.assertEqual(estimate(["1", "--state", "blocked", "--on", "author send Send draft", "--pct", "35"]), 0)
				self.assertNotIn("hint:", out.getvalue())
				last = json.loads((root/"ledger.jsonl").read_bytes().splitlines()[-1])["put"]
				self.assertIn("T1", last)
				self.assertEqual(last["T1/progress"]["state"], "idle")
				self.assertIn("waits for author send", ledger.wait_reason(ledger.t_load()[1][0]))
				with self.assertRaises(master.KitError):
					estimate(["1", "--on", "T1", "--pct", "80"])
				self.assertEqual(progress._read_progress_rows()[0]["progress_pct"], 35)
				ledger.t_resume(1)
				estimate(["1", "--state", "blocked", "--note", "later"])
				self.assertIn("t-block 1 --on", out.getvalue())

	def test_task_only_ready(self):
		"""A task-only wait sends the result and ready notice once even after another task event."""
		self.events[-1]["on"] = ["T232"]
		self.events.append(dict(kind="t", id=232, event="done", text="compiled"))
		with TemporaryDirectory() as folder:
			path = str(Path(folder) / "seen.json")
			out = []
			activity = dict(titles={233: dict(open=True)}, rows={}, events=self.events,
			                waits=self.replay("unknown")[2], busy=set(), unusable={})
			for now in (0, 100000):
				progress._nudge_dependencies(path, activity, ledger, now, lambda text, project: not out.append(text))
				self.events.append(dict(kind="t", id=233, event="amend", text="update"))
			self.assertEqual(out, ["T233: T232 closed, t-resume, t-est or t-done.",
			                       "Start T233: dependencies closed."])

	def test_external_closures(self):
		"""Agent, date and manual action updates keep other holds intact."""
		self.events[-1]["on"] = ["agent Test", "date 2030-01-01", "author check Review"]
		self.events.append(dict(kind="t", id=233, event="dep_done", key="check"))
		with patch.object(master, "read_procs", return_value=[dict(kind="agent", agent="Test", done=True)]), \
		     patch("time.time", return_value=1900000000):
			activity = dict(titles={233: dict(open=True)}, rows={233: dict(state="blocked")}, events=self.events,
			                waits=self.replay("unknown")[2], busy=set(), unusable={})
			texts = [line for _, line, _, _ in progress._dependency_messages(activity, ledger) if line]
			self.assertEqual(len(texts), 3)
			for ref, line in zip(self.events[-2]["on"], texts):
				self.assertIn(": " + ref + " closed", line)
			self.events.append(dict(kind="t", id=233, event="pause"))
			activity.update(rows={}, waits=self.replay("unknown")[2])
			self.assertFalse(any("ready" in line for _, line, _, _ in progress._dependency_messages(activity, ledger)))

	def test_dashboard(self):
		"""The read-only task rows keep the ordered chips, independent holds and active worker exclusions."""
		from smk.dashboard import tasks
		page = (ROOT / "session-master-kit/assets/v2/index.html").read_text(encoding="utf-8")
		for binding in ("openDependencies(t)", "dep.state", "t.ready", "t.untracked_block", "openDependency(dep.ref)",
		                "t.blockers", 'x-text="b.reason"', 'x-text="b.retry_when"'):
			self.assertIn(binding, page)

		def load(active, waits):
			"""Use fixture events for both the task state and the dependency list."""
			return ("",) + ledger.ledger_replay("t", self.events, active_waits=active, dependencies=waits)
		tasks.shared.P  # built before patch.dict, which drops a context that is built inside it and does not build it again
		def collect(workers=(), progress_rows=None):
			"""Collect rows without reading live task settings or progress."""
			with patch.dict(vars(tasks.shared), ledger=ledger.api), patch.object(ledger.api, "t_load", load), \
			     patch.object(ledger.api, "editable_task_ids", return_value=set()), \
			     patch.object(tasks.actions_core, "_load_task_priority_overrides", return_value={}), \
			     patch.object(tasks.actions_core, "_load_task_model_overrides", return_value={}):
				return {r["id"]: r for r in tasks._collect_tasks_detail(workers=workers, progress=(progress_rows or {}, {}))[1]}
		self.events[-1]["on"] = ["Q222", "T232", "version 1.0.0"]
		self.events.extend([dict(kind="q", id=222, event="answer", text="yes"), dict(kind="t", id=232, event="status", text="blocked")])
		rows = collect()
		self.assertEqual(rows[233]["dependencies"], [dict(ref="Q222", state="closed"), dict(ref="T232", state="open"), dict(ref="version 1.0.0", state="closed")])
		self.assertEqual(rows[233]["blocked_by"], ["T232"])
		self.assertEqual(rows[233]["blockers"], collect()[233]["blockers"])
		self.assertEqual(rows[233]["blockers"][0]["retry_when"], "T232 closes or reaches pre-release")
		self.assertIn("no automatic retry", rows[232]["blockers"][0]["retry_when"])
		self.assertFalse(rows[233]["ready"])
		self.assertTrue(rows[232]["untracked_block"])
		self.assertFalse(collect([dict(tasks=[232])])[232]["untracked_block"])
		held = {233: dict(rows[233], state="blocked", origin="manual", note="Review required")}
		self.assertEqual([b["kind"] for b in collect(progress_rows=held)[233]["blockers"]], ["dependency", "hold"])
		self.events.append(dict(kind="t", id=232, event="done"))
		self.assertEqual([b["reason"] for b in collect(progress_rows=held)[233]["blockers"]], ["Review required"])
		self.assertFalse(collect(progress_rows=held)[233]["ready"])
		self.assertTrue(collect()[233]["ready"])
		self.assertEqual(collect()[233]["blockers"], [])
		self.events.append(dict(kind="t", id=233, event="pause"))
		self.assertFalse(collect()[233]["ready"])

	def test_provider_wait_release(self):
		"""The loop explains a bound provider and drops its refusal on the next successful check."""
		from smk.base import task_waits
		self.assertEqual(task_waits.provider("local", "disabled")["retry_when"], "local is usable again")
		with TemporaryDirectory() as folder:
			api = SimpleNamespace(project_dir=folder, state_dir=folder, state_path=lambda name: str(Path(folder) / name))
			policy = SimpleNamespace(saved_settings=lambda *a: {}, context_limits=lambda *a: {"task_loop_enabled": True})
			owner = dict(provider="local")
			host = SimpleNamespace(CONFIG={}, P=policy)
			titles = {1: dict(open=True, ledger_status="open", only_provider="local")}
			with patch.object(progress, "_load_ledger_titles", return_value=titles), patch.object(progress, "_loop_quota", return_value=True), \
			     patch.object(progress, "_unusable_providers", side_effect=[{"local": "disabled"}, {}, {}]):
				reason = progress.loop_status_snapshot(api, host, owner)[2][1]
				self.assertEqual(reason, task_waits.provider("local", "disabled"))
				self.assertFalse(progress.loop_status_snapshot(api, host, owner)[2])
				reason = progress.loop_status_snapshot(api, host, dict(provider="other"))[2][1]
				self.assertIn("delegated to local", reason["retry_when"])

	def test_cli_progress_hold(self):
		"""Keep the progress reason visible over an earlier active ledger status, then clear it on release."""
		from smk.ledger import item_facts, places, views
		block = "### T9 | Work\n- Task: work\n- Status: doing\n"
		with patch.object(views, "t_load", return_value=("", [block], [])), patch.object(views, "ledger_hint"), \
		     patch.object(places, "ledger_mode", return_value=False):
			for note in ("Review required", "Review required", ""):
				def progress_state(blocked_notes):
					"""Return a blocked row until the final read."""
					if note:
						blocked_notes[9] = note
					return {9: "blocked" if note else "in_progress"}
				with patch.object(item_facts, "progress_states", progress_state), redirect_stdout(StringIO()) as out:
					ledger.t_list()
				self.assertEqual(out.getvalue().count("Review required"), int(bool(note)))
				self.assertEqual("no automatic retry" in out.getvalue(), bool(note))

	def test_retry_conditions(self):
		"""A dated gate has an exact lower bound. Clearing it leaves only the open question."""
		from smk.base import task_waits, timefmt
		self.events[-1]["on"] = ["date 2030-01-01T01:00+01:00", "Q222"]
		with patch("time.time", return_value=1893455999):
			before = task_waits.dependency(233, self.replay("unknown")[1][233]["remaining"], "review")
		self.assertIn(timefmt.format_local(1893456000, offset=True), before["retry_when"])
		self.assertIn("Q222 is answered or closed", before["retry_when"])
		self.assertNotIn("retry_at", before)
		with patch("time.time", return_value=1893456000):
			after = task_waits.dependency(233, self.replay("unknown")[1][233]["remaining"], "review")
		self.assertEqual(after["retry_when"], "Q222 is answered or closed")
		self.events.append(dict(kind="q", id=222, event="answer"))
		with patch("time.time", return_value=1893456001):
			self.assertFalse(self.replay("unknown")[1])

	def test_terminal_links(self):
		"""Only numbered entries receive dashboard links, and plain output keeps their labels."""
		blocks, active, _ = self.replay("11.9.19")
		with TemporaryDirectory() as folder:
			(Path(folder) / "dashboard-port").write_text("8766\n", encoding="utf-8")
			with patch.object(master, "STATE", folder), patch.object(sys.stdout, "isatty", return_value=True):
				linked = ledger._display_task_block(blocks[-1], active[233], links=True)
			self.assertIn("/v2/dashboard#Q222\033\\Q222", linked)
			self.assertIn("/v2/dashboard#T232\033\\T232", linked)
			self.assertIn(", version 11.10.0", linked)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

#!/usr/bin/env python3
"""Provider and Dashboard observations with isolated, synthetic native transcripts."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit as tkit
sys.path.insert(0, str(ROOT / "session-master-kit"))
HOME = tkit.temp_dir("native-")
os.environ.update(SESSION_MASTER_PROJECT_DIR=HOME, SESSION_MASTER_DIR=os.path.join(HOME, "state"),
                  MASTER_LEDGER_FILE=os.path.join(HOME, "ledger.jsonl"), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
import dashboard as D
from smk.dashboard import api_panels, shared, snapshot, snapshot_live, snapshot_parts

NOW = 1800000000


def stamp(epoch):
	"""Format a UTC event timestamp."""
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def event(kind, began=NOW-30):
	"""The event envelope is fresh even for replayed turns."""
	ms = "%012x" % (began * 1000)
	turn = ms[:8] + "-" + ms[8:] + "-7000-8000-000000000000"
	if kind == "turn_context":
		return dict(type=kind, timestamp=stamp(NOW), payload=dict(turn_id=turn))
	return dict(type="event_msg", timestamp=stamp(NOW), payload=dict(type=kind, turn_id=turn, started_at=began))


class NativeJobs(unittest.TestCase):
	"""No host transcripts, actual processes, provider commands or network."""

	def setUp(self):
		"""Point both providers at disposable folders."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.codex = self.root / "sessions"
		self.codex.mkdir()
		self.claude = self.root / "projects"
		env = patch.dict(os.environ, CODEX_TRANSCRIPTS_DIR=str(self.codex), CLAUDE_TRANSCRIPTS_DIR=str(self.claude),
		                       SESSION_MASTER_CLAUDE_SESSIONS_DIR=str(self.root / "sessions"))
		env.start()
		self.addCleanup(env.stop)
		project = patch.object(shared.M, "PROJECT", HOME)
		project.start()
		self.addCleanup(project.stop)
		self.gpt = shared.P.get_provider("gpt")
		self.lock = dict(name="lead", provider="gpt", thread_id="parent")

	def write(self, path, rows, modified=NOW):
		"""Pin file activity independently of the timestamps in the records."""
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in rows))
		os.utime(path, (modified, modified))

	def rollout(self, aid, *events, cwd=HOME, name=None, parent="parent", modified=NOW):
		"""A native header never requires the child prompt or assistant output."""
		spawn = dict(parent_thread_id=parent, agent_path="/root/" + (name or aid), depth=1)
		meta = dict(id=aid, cwd=cwd, timestamp=stamp(NOW-60), source=dict(subagent=dict(thread_spawn=spawn)))
		path = self.codex / time.strftime("%Y/%m/%d", time.gmtime(NOW)) / ("rollout-" + aid + ".jsonl")
		self.write(path, [dict(type="session_meta", payload=meta), *events], modified)
		return path

	def test_fork_and_terminal(self):
		"""A large inherited gap precedes the first child turn. Only its own markers count."""
		path = self.rollout("child", event("task_started", NOW-500), event("turn_context", NOW-500))
		with path.open("ab") as f:
			f.write(b'{"payload":"' + b'x' * 400000 + b'"}\n')
			for row in (event("task_started"), event("turn_context"), dict(type="response_item", payload="x"*350000, timestamp=stamp(NOW))):
				f.write(json.dumps(row).encode() + b"\n")
		os.utime(path, (NOW, NOW))
		self.assertEqual(self.gpt.native_agent_jobs(HOME, NOW)[0]["state"], "RUNNING")
		for terminal, expected in (("task_complete", "DONE"), ("turn_aborted", "CANCELLED")):
			self.rollout("child", event("task_started"), event("turn_context"), event(terminal))
			self.assertEqual(self.gpt.native_agent_jobs(HOME, NOW)[0]["state"], expected)

	def test_transcript_offsets(self):
		"""Equivalent instants retain whole-second UTC precision across time zones."""
		for value in ("2027-01-15T08:00:00", "2027-01-15T08:00:00.9Z",
		              "2027-01-15T13:30:00.123456789+05:30", "2027-01-14T23:00:00-09:00"):
			with self.subTest(value=value):
				self.assertEqual(shared.P._iso_to_epoch(value), NOW)
		for value in (None, "2027-01-15", "2027-01-15T08:00:00+25:00"):
			self.assertIsNone(shared.P._iso_to_epoch(value))

	def test_native_activity_offset_boundary(self):
		"""An offset must not change the five-minute freshness window."""
		self.rollout("active", dict(event("task_started"), timestamp="2027-01-15T09:55:00+02:00"))
		self.rollout("old", dict(event("task_started"), timestamp="2027-01-15T09:54:59+02:00"))
		rows = self.gpt.native_agent_jobs(HOME, NOW)
		self.assertEqual({r["agent_id"]: r["state"] for r in rows}, dict(active="RUNNING", old="UNKNOWN"))

	def test_uncertain_and_unrelated(self):
		"""Fresh mtime, parent replay, stale file, missing cwd or a main CLI cannot prove life."""
		self.rollout("empty")
		self.rollout("replay", event("task_started", NOW-500), event("turn_context", NOW-500))
		self.rollout("stale", event("task_started"), modified=NOW-600)
		self.rollout("old", dict(event("task_started"), timestamp=stamp(NOW-600)))
		self.rollout("other", event("task_started"), cwd=HOME+"2")
		self.rollout("missing", event("task_started"), cwd="")
		self.write(self.codex/"main.jsonl", [dict(type="session_meta", payload=dict(id="cli", cwd=HOME, source="cli"))])
		self.write(self.codex/"bad.jsonl", [[]])
		rows = self.gpt.native_agent_jobs(HOME, NOW)
		self.assertEqual({r["agent_id"]: r["state"] for r in rows}, dict.fromkeys(("empty", "replay", "stale", "old"), "UNKNOWN"))
		self.assertIsNone(shared.P.get_provider("aider").native_agent_jobs(HOME, NOW))

	def test_project_child_limit(self):
		"""Unrelated headers consume no child slots or tail reads."""
		for i in range(64):
			self.rollout("foreign-%d" % i, event("task_started"), cwd=HOME+"2")
		self.rollout("active", event("task_started"), modified=NOW-1)
		with patch.object(self.gpt, "_native_turn_state", wraps=self.gpt._native_turn_state) as probe:
			rows = self.gpt.native_agent_jobs(HOME, NOW)
			self.assertEqual([(r["agent_id"], r["state"]) for r in rows], [("active", "RUNNING")])
			self.assertEqual(probe.call_count, 1)
		for i in range(64):
			self.rollout("older-%d" % i, event("task_complete"), modified=NOW-2)
		with patch.object(self.gpt, "_native_turn_state", wraps=self.gpt._native_turn_state) as probe:
			self.assertEqual(len(self.gpt.native_agent_jobs(HOME, NOW)), 64)
			self.assertEqual(probe.call_count, 64)

	def test_header_limit(self):
		"""A long list of main sessions cannot cause an unbounded header scan."""
		path = self.codex / "main.jsonl"
		self.write(path, [dict(type="session_meta", payload=dict(cwd=HOME, source="cli"))])
		def entries(folder):
			"""Simulate more than one header budget without creating hundreds of files."""
			return [(NOW, str(path))] * 300 if Path(folder) == self.codex.resolve() else []
		with patch.object(self.gpt, "_native_entries", side_effect=entries), patch("builtins.open", wraps=open) as opened:
			self.assertEqual(self.gpt.native_agent_jobs(HOME, NOW), [])
			self.assertEqual(opened.call_count, 256)

	def test_tail_bound(self):
		"""The final child marker should cost just the header and one tail read, regardless of replay size."""
		path = self.rollout("child", event("task_complete"))
		header, final = path.read_bytes().splitlines(keepends=True)
		stream = io.BytesIO(header + b'"parent replay"\n' * 100000 + final)
		with patch("builtins.open", return_value=stream), patch.object(stream, "read", wraps=stream.read) as read, \
		     patch.object(stream, "readline", wraps=stream.readline) as readline:
			self.assertEqual(self.gpt.native_agent_jobs(HOME, NOW)[0]["state"], "DONE")
			readline.assert_called_once_with(65536)
			read.assert_called_once_with(262144)

	def test_turn_identity(self):
		"""For opaque IDs only a matching, timed start can identify a child context or finish."""
		start, context, end = event("task_started"), event("turn_context"), event("task_complete")
		for row in (start, context, end):
			row["payload"]["turn_id"] = "opaque"
		del end["payload"]["started_at"]
		self.rollout("active", start, context)
		self.rollout("finished", start, context, end)
		end["payload"]["turn_id"] = "different"
		self.rollout("uncertain", start, context, end)
		self.assertEqual({r["agent_id"]: r["state"] for r in self.gpt.native_agent_jobs(HOME, NOW)},
		                 dict(active="RUNNING", finished="DONE", uncertain="UNKNOWN"))

	def test_claude(self):
		"""Require sidechain identity and a matching project even with a shared override."""
		for aid, stop, cwd in (("one", "tool_use", HOME), ("two", "end_turn", HOME), ("foreign", "tool_use", HOME+"2")):
			row = dict(cwd=cwd, agentId=aid, sessionId="session", isSidechain=True, timestamp=stamp(NOW))
			self.write(self.claude/"session"/"subagents"/("agent-"+aid+".jsonl"),
			           [dict(row, type="user"), dict(row, type="assistant", message=dict(stop_reason=stop, content="private"))])
		rows = shared.P.get_provider("claude").native_agent_jobs(HOME, NOW)
		self.assertEqual({r["agent_id"]: r["state"] for r in rows}, {"one": "RUNNING", "two": "DONE"})
		self.assertNotIn("private", json.dumps(rows))

	def sidechain(self, aid, *messages, modified=NOW, meta=None):
		"""Write a child transcript of Claude Code: messages are (type, timestamp offset, content blocks, stop reason)."""
		base = dict(cwd=HOME, agentId=aid, sessionId="session", isSidechain=True)
		rows = [dict(base, type="attachment", timestamp=stamp(NOW-9000))]
		for kind, ago, blocks, stop in messages:
			rows.append(dict(base, type="api-request", timestamp=stamp(NOW-ago)))
			rows.append(dict(base, type=kind, timestamp=stamp(NOW-ago), message=dict(role=kind, stop_reason=stop, content=blocks)))
			rows.append(dict(type="api-request", agentId=aid, timestamp=stamp(NOW-ago)))
		path = self.claude/"session"/"subagents"/("agent-"+aid+".jsonl")
		self.write(path, rows, modified)
		if meta:
			path.with_suffix(".meta.json").write_text(json.dumps(meta))

	def claude_states(self):
		"""Map each native Claude child ID to its reported state."""
		return {r["agent_id"]: r["state"] for r in shared.P.get_provider("claude").native_agent_jobs(HOME, NOW)}

	def session(self, pid):
		"""The session record Claude Code keeps for the parent process PID."""
		(self.root / "sessions").mkdir(exist_ok=True)
		(self.root / "sessions" / (str(pid) + ".json")).write_text(json.dumps(dict(pid=pid, sessionId="session")))

	def dead_pid(self):
		"""Return a process ID that is not in use."""
		pid = 4000000
		while shared.P.PC.pid_alive(pid) is not False:
			pid += 1
		return pid

	def parent_log(self, *notices, quoted=()):
		"""The parent transcript: a notification is a queue-operation record; QUOTED ids appear inside an ordinary message only."""
		body = lambda aid, status: "<task-notification>\n<task-id>%s</task-id>\n<tool-use-id>t</tool-use-id>\n<status>%s</status>\n</task-notification>" % (aid, status)
		rows = [dict(type="user", message=dict(content="x" * 3000), timestamp=stamp(NOW-5000))]
		rows += [dict(type="queue-operation", operation="enqueue", timestamp=stamp(NOW-ago), content=body(aid, status)) for aid, status, ago in notices]
		rows += [dict(type="assistant", timestamp=stamp(NOW-10), message=dict(content=body(aid, "completed"))) for aid in quoted]
		self.write(self.claude/"session.jsonl", rows)

	def test_claude_without_evidence(self):
		"""While the parent lives, silence is RUNNING for 30 minutes (also in a tool call), then UNKNOWN. Never DONE."""
		use = lambda ago, tid: ("assistant", ago, [dict(type="tool_use", id=tid)], "tool_use")
		result = lambda ago, tid: ("user", ago, [dict(type="tool_result", tool_use_id=tid)], None)
		self.session(os.getpid())
		self.parent_log()
		self.sidechain("long", use(1500, "a"), modified=NOW-1500)
		self.sidechain("stuck", use(8000, "a"), modified=NOW-8000)
		self.sidechain("thinking", result(400, "a"), modified=NOW-400)
		self.sidechain("old", result(2000, "a"), modified=NOW-2000)
		self.assertEqual(self.claude_states(), dict(long="RUNNING", stuck="UNKNOWN", thinking="RUNNING", old="UNKNOWN"))

	def test_claude_parent_evidence(self):
		"""A completed, failed or stopped notification or a gone parent gives DONE; a quoted or foreign one does not."""
		result = lambda ago: ("user", ago, [dict(type="tool_result", tool_use_id="a")], None)
		self.session(os.getpid())
		self.parent_log(("fin", "completed", 300), ("bad", "failed", 200), ("stop", "killed", 100), ("other", "running", 50), quoted=("said",))
		for aid in ("fin", "bad", "stop", "other", "said", "quiet"):
			self.sidechain(aid, result(600), modified=NOW-600)
		rows = {r["agent_id"]: r for r in shared.P.get_provider("claude").native_agent_jobs(HOME, NOW)}
		self.assertEqual({k: r["state"] for k, r in rows.items()},
		                 dict(fin="DONE", bad="DONE", stop="DONE", other="RUNNING", said="RUNNING", quiet="RUNNING"))
		self.assertEqual((rows["fin"]["finished_at"], rows["stop"]["finished_at"]), (NOW-300, NOW-100))
		self.session(self.dead_pid())  # the record of the same session now names a dead process
		(self.root / "sessions" / (str(os.getpid()) + ".json")).unlink()
		self.assertEqual(set(self.claude_states().values()), {"DONE"})

	def test_claude_notice_scan_is_bounded_and_incremental(self):
		"""A parent transcript is read from the end in chunks, stops below the oldest wanted activity and later reads only new bytes."""
		claude = shared.P.get_provider("claude")
		path = str(self.claude/"session.jsonl")
		note = lambda aid, ago: dict(type="queue-operation", operation="enqueue", timestamp=stamp(NOW-ago),
		                             content="<task-id>%s</task-id>\n<status>completed</status>" % aid)
		filler = lambda ago: dict(type="user", timestamp=stamp(NOW-ago), message=dict(content="y" * 300))
		self.write(self.claude/"session.jsonl", [note("ancient", 9000)] + [filler(8000 - i * 10) for i in range(400)] + [note("fresh", 200)])
		reads = []
		real = open
		with patch("builtins.open", lambda f, *a, **k: real(f, *a, **k)):
			self.assertEqual(claude._native_notices(path, dict(fresh=NOW-400), chunk=4096), dict(fresh=NOW-200))
			# the older notification lies below the floor of the wanted child and is not searched
			self.assertEqual(claude._native_notices(path, dict(ancient=NOW-400, fresh=NOW-400), chunk=4096), dict(fresh=NOW-200))
		with open(path, "ab") as f:
			f.write(json.dumps(note("late", 5)).encode() + b"\n" + json.dumps(note("half", 4)).encode()[:60])
		self.assertEqual(claude._native_notices(path, dict(late=NOW-100, half=NOW-100, fresh=NOW-400), chunk=4096),
		                 dict(late=NOW-5, fresh=NOW-200))
		self.assertEqual(claude._native_notices(path, dict(limit=NOW-9000), chunk=4096, limit=8192), {})

	def test_claude_large_last_line_and_meta(self):
		"""A tool result larger than the first tail window is still read; meta.json adds description and model only."""
		big = [dict(type="tool_result", tool_use_id="a", content="x" * 400000)]
		self.sidechain("big", ("assistant", 100, [dict(type="tool_use", id="a")], "tool_use"), ("user", 50, big, None),
		               modified=NOW-50, meta=dict(description="T7 check", model="opus", prompt="private"))
		rows = shared.P.get_provider("claude").native_agent_jobs(HOME, NOW)
		self.assertEqual([(r["state"], r["description"], r["model"], r["active_at"]) for r in rows], [("RUNNING", "T7 check", "opus", NOW-50)])
		self.assertNotIn("private", json.dumps(rows))

	def test_claude_row_for_listing(self):
		"""A child without a registry row is listed with description, task, model and last activity; a registered one is RUNNING in procs."""
		use = ("assistant", 700, [dict(type="tool_use", id="a")], "tool_use")
		self.sidechain("free", use, modified=NOW-700, meta=dict(description="T8 audit", model="sonnet"))
		self.sidechain("bound", use, modified=NOW-700)
		entries = [dict(kind="agent", agent="job", agent_id="bound", provider="claude", tasks=[9])]
		lock = dict(name="lead", provider="claude", thread_id="session")
		from smk.agents import native, state
		facts = [state.resolve(e, HOME) for e in entries]
		self.assertEqual(facts[0]["state"], "UNKNOWN")
		with patch.object(time, "time", return_value=NOW):
			jobs = native.jobs(HOME, None, shared.P, NOW)
			matches, extra = native.match(entries, lock, jobs, shared.P)
			self.assertEqual(native.states(entries, lock, facts, HOME, None, shared.P, NOW), {0: "RUNNING"})
		self.assertEqual([(r["name"], r["tasks"], r["model"], r["last_activity"], r["state"]) for r in extra],
		                 [("T8 audit", [8], "sonnet", NOW-700, "RUNNING")])
		self.assertEqual(matches[0]["last_activity"], NOW-700)

	def test_dashboard(self):
		"""One brief, one direct child, one CLI and one completed job. Never open the native output."""
		path = self.rollout("one", event("task_started"), name="check")
		self.write(self.codex/"duplicate.jsonl", [json.loads(line) for line in path.read_bytes().splitlines()])
		self.rollout("other", event("task_started"))
		self.rollout("end", event("task_complete"))
		self.rollout("cli", event("task_started"))
		entries = [dict(kind="agent", agent="t7-check-20300101", provider="codex", owner="lead",
		                what="brief check (registered by master.py brief, model test)", tasks=[7], run_id="run"),
		           dict(kind="agent", agent="worker", agent_id="cli", provider="gpt", worker_pid=123, worker_lstart="known")]
		with patch.object(time, "time", return_value=NOW), patch.object(D.M, "read_lock", return_value=self.lock), \
		     patch.object(D.M, "read_procs", return_value=entries), patch.object(D.M, "owner_state", return_value="alive"), \
		     patch("smk.agents.devices.devices_for_agent", return_value=[]), patch.object(snapshot_parts, "_live_codex_stats", return_value={}) as stats:
			live = snapshot_live.live_snapshot()
		procs = api_panels._panel_processes(live, None)["rows"]
		agents = api_panels._panel_context(live, None)["context"]["subagents"]
		self.assertEqual(len(procs), 4)
		self.assertEqual(len(agents), 3)
		self.assertEqual({r["name"] for r in agents}, {"worker", "t7-check-20300101", "/root/other"})
		self.assertEqual([r["worker_pid"] for r in procs if "worker_pid" in r], [123])
		self.assertEqual([r["native_id"] for r in procs if r["state"] == "DONE"], ["end"])
		brief = next(r for r in agents if r.get("native_id") == "one")
		self.assertEqual((brief["provider"], brief["state"], brief["tasks"][0]["id"]), ("gpt", "RUNNING", 7))
		self.assertNotIn("worker_pid", entries[0])
		self.assertNotIn("native_id", entries[0])
		stats.assert_not_called()
		self.assertNotIn(str(self.codex), json.dumps([agents, procs]))

	def test_registered_terminal_and_unknown(self):
		"""A final report takes precedence and uncertain evidence never adds a live row."""
		self.rollout("finished", event("task_started"))
		self.rollout("stale", event("task_started"), modified=NOW-600)
		self.rollout("complete", event("task_started"), event("task_complete"))
		entries = [dict(kind="agent", agent="registered-" + aid, agent_id=aid, provider="gpt") for aid in ("finished", "stale", "complete")]
		entries[0]["final"] = "STATUS: HANDOFF"
		with patch.object(time, "time", return_value=NOW), patch.object(D.M, "read_lock", return_value=self.lock), \
		     patch.object(D.M, "read_procs", return_value=entries), patch.object(D.M, "owner_state", return_value="alive"):
			live = snapshot_live.live_snapshot()
		self.assertEqual([row["state"] for row in live["procs"]], ["HANDOFF", "UNKNOWN", "DONE"])
		self.assertEqual(live["context"]["subagents"], [])
		self.assertFalse(live["_agents"])

	def test_ambiguous_bindings(self):
		"""A path shared by several briefs or another parent cannot claim a registration."""
		self.rollout("child", event("task_started"))
		with patch.object(time, "time", return_value=NOW):
			jobs = snapshot_live._native_jobs()
		row = dict(kind="agent", owner="lead", what="agent_path=/root/child", provider="gpt")
		for registry, lock in (([row, row], self.lock), ([row], dict(self.lock, thread_id="other"))):
			matched, extra = snapshot_live._match_native_jobs(registry, lock, jobs)
			self.assertFalse(matched)
			self.assertEqual(len(extra), 1)
		matched, extra = snapshot_live._match_native_jobs([row], self.lock, jobs)
		self.assertEqual(matched[0]["native_id"], "child")
		self.assertFalse(extra)

	def test_archived_identity(self):
		"""Archived attempts neither hide a visible match nor reappear on their own."""
		self.rollout("child", event("task_started"))
		visible = dict(kind="agent", agent="current", agent_id="child", provider="gpt")
		old = dict(visible, agent="prior", archived=True)
		for entries in ([visible, old], [old, visible], [old]):
			with patch.object(time, "time", return_value=NOW), patch.object(D.M, "read_lock", return_value=self.lock), \
			     patch.object(D.M, "read_procs", return_value=entries), patch.object(D.M, "owner_state", return_value="alive"):
				live = snapshot_live.live_snapshot()
			expected = [("current", "RUNNING")] if visible in entries else []
			for rows in (live["procs"], live["context"]["subagents"]):
				self.assertEqual([(r["name"], r["state"]) for r in rows], expected)

	def test_path_per_project(self):
		"""The same parent and path in another project cannot make the home path ambiguous."""
		self.rollout("first", event("task_started"), name="shared")
		self.rollout("second", event("task_started"), name="shared", cwd=str(self.root))
		projects = SimpleNamespace(rows=["home", "peer"], folder={"home": HOME, "peer": str(self.root)}.__getitem__)
		entry = dict(kind="agent", owner="lead", what="agent_path=/root/shared", provider="gpt")
		with patch.object(time, "time", return_value=NOW), patch.object(shared.M, "PROJECTS", projects):
			matched, extra = snapshot_live._match_native_jobs([entry], self.lock, snapshot_live._native_jobs())
		self.assertEqual(matched[0]["native_id"], "first")
		self.assertEqual([(r["project_id"], r["native_id"]) for r in extra], [("peer", "second")])

	def test_finished_order(self):
		"""Trim the combined list by recency while keeping all live rows."""
		for name, age in (("old", 55), ("middle", 25), ("new", 5)):
			self.rollout(name, dict(event("task_complete", NOW-58), timestamp=stamp(NOW-age)), modified=NOW-age)
		# A later file touch must not make a completed sidechain newer than its final event.
		sidechain = dict(cwd=HOME, agentId="peer", sessionId="session", isSidechain=True, timestamp=stamp(NOW-15))
		self.write(self.claude/"session"/"subagents"/"agent-peer.jsonl",
		           [dict(sidechain, type="assistant", message=dict(stop_reason="end_turn"))])
		self.rollout("active", event("task_started"))
		entries = [dict(kind="agent", agent="recent", done=True, ended=stamp(NOW-10)),
		           dict(kind="agent", agent="earlier", done=True, worker_exit=NOW-45)]
		with patch.object(time, "time", return_value=NOW), patch.object(D.M, "read_lock", return_value=self.lock), \
		     patch.object(D.M, "read_procs", return_value=entries), patch.object(D.M, "owner_state", return_value="alive"), \
		     patch.object(snapshot_live.task_tokens, "FINISHED_PROCS_MAX", 4):
			rows = snapshot_live._collect_live()["procs"]
		self.assertEqual([r["name"] for r in rows if r["state"] == "DONE"], ["/root/middle", "peer", "recent", "/root/new"])
		self.assertEqual([r["name"] for r in rows if r["state"] == "RUNNING"], ["/root/active"])
		self.assertFalse(any("_finished_at" in r for r in rows))

	def test_project_filters_and_conflict(self):
		"""Conflicting copies are unknown. Project filters apply to both panels."""
		self.rollout("first", event("task_started"))
		self.rollout("second", event("task_started"), cwd=str(self.root))
		path = self.rollout("duplicate", event("task_started"))
		header = json.loads(path.read_bytes().splitlines()[0])
		self.write(self.codex/"other.jsonl", [header, event("task_complete")])
		projects = SimpleNamespace(rows=["home", "peer"], folder={"home": HOME, "peer": str(self.root)}.__getitem__)
		with patch.object(time, "time", return_value=NOW), patch.object(shared.M, "PROJECTS", projects):
			_, procs = snapshot_live._match_native_jobs([], {}, snapshot_live._native_jobs())
			self.assertEqual({r["native_id"]: r["state"] for r in procs},
			                 dict(first="RUNNING", second="RUNNING", duplicate="UNKNOWN"))
			snap = dict(procs=procs, context=dict(subagents=[r for r in procs if r["state"] == "RUNNING"]))
			peer = snapshot.project_snapshot(snap, "peer", {"context", "processes"})
			for rows in (peer["procs"], peer["context"]["subagents"]):
				self.assertEqual([r["native_id"] for r in rows], ["second"])

	def test_panel_markup(self):
		"""Both process lists show native identities and native context rows cannot open output."""
		assets = ROOT / "session-master-kit/assets/v2"
		html = (assets/"index.html").read_text(encoding="utf-8")
		js = (assets/"app.js").read_text(encoding="utf-8")
		self.assertEqual(html.count("r.native_id ? nativeMeta(r)"), 2)
		self.assertIn("!a.native_id && openAgent(a)", html)
		self.assertIn("if (a.native_id) return this.nativeMeta(a)", js)
		self.assertIn("this.providerLabel(a.provider)", js)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])

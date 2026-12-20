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
		env = patch.dict(os.environ, CODEX_TRANSCRIPTS_DIR=str(self.codex), CLAUDE_TRANSCRIPTS_DIR=str(self.claude))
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

#!/usr/bin/env python3
"""Offline test (T149 wave A): group USD from tokens events, unattributed row, running sub-agent matching, agent-done token lookup by task prefix."""

import time
import calendar
import atexit
import shutil
import datetime
import json
import os
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="smk-dashfixa-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
for d in ("state", "home", "docs"):
	os.makedirs(os.path.join(TMP, d), exist_ok=True)
os.environ.update({
	"SESSION_MASTER_DIR": os.path.join(TMP, "state"), "CLAUDE_MASTER_DIR": os.path.join(TMP, "state"), "HOME": os.path.join(TMP, "home"),
	"MASTER_LEDGER_FILE": os.path.join(TMP, "docs", "ledger.jsonl"), "MASTER_TASKS_FILE": os.path.join(TMP, "docs", "open-tasks.md"),
	"MASTER_QUESTIONS_FILE": os.path.join(TMP, "docs", "open-questions.md"), "MASTER_NO_STATS": "1", "MASTER_NO_CAFFEINE": "1",
	"SESSION_MASTER_PROJECT_DIR": TMP,
})
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))


def _load(name, path):
	"""Import the kit module from its file and return it."""
	return tkit.load_path(name, os.path.join(ROOT, path))


DM = _load("dashfixa_dm", "session-master-kit/dashboard_metrics.py")
M = _load("dashfixa_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()

DASH = _load("dashfixa_dash", "session-master-kit/dashboard.py")
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
EVENTS = [
	{"ts": NOW, "kind": "t", "id": 1, "event": "add", "title": "Kit: loop handoff items"},
	{"ts": NOW, "kind": "t", "id": 1, "event": "tokens", "tokens": 1000000, "seconds": 10, "agent": "t1-x", "model": "claude-sonnet-5-5"},
]
lf.append(os.environ["MASTER_LEDGER_FILE"], *EVENTS)


def test_group_usd_from_tokens_events():
	"""T145 #1: a tokens event with a priced model gives the group USD (1M Sonnet 5.5 input tokens = $2)."""
	rows = {r["group"]: r for r in DM._collect_window_breakdowns([])["by_task_group"]}
	assert rows["kit"]["daily_usd"] == 2.0 and rows["kit"]["weekly_usd"] == 2.0, rows


def test_unattributed_row_adds_up():
	"""T145 #5: stats usage that no task owns shows as one "unattributed" row, so rows add up to the window totals."""
	row = {"provider": "claude", "kind": "session", "model": "claude-sonnet-5-5", "start": NOW[:16], "fresh": 5000000, "input": 5000000,
	       "total_in": 5000000, "output": 0, "cache_read": 0, "cache_creation": 0, "requests": 1}
	with open(os.path.join(M.STATE_DIR, "session-stats.jsonl"), "w", encoding="utf-8") as f:
		f.write(json.dumps(row) + "\n")
	rep = DM._collect_window_breakdowns([row])
	rows = {r["group"]: r for r in rep["by_task_group"]}
	assert rows["unattributed"]["daily_tokens"] == 5000000 - 1000000, rows
	assert sum(r["daily_tokens"] for r in rep["by_task_group"]) == rep["windows"]["daily"]["fresh"], rep


def test_running_subagent_matches_description_row():
	"""T145 #3: a stats row "agent:T149 dashboard fix wave A:sonnet" binds to the registered job t149-dash-fix-a-... (no agent id)."""
	agents = {"t149-dash-fix-a-20261214": {"added": "2000-01-01 00:00:00"}, "t1490-other": {"added": "2000-01-01 00:00:00"},
	          "t133a-kit-crash": {"added": "2000-01-01 00:00:00"}, "t133b-kit-dash": {"added": "2000-01-01 00:00:00"}}
	rows = [{"kind": "agent:T149 dashboard fix wave A:sonnet", "file": "x/agent-abc.jsonl", "start": NOW[:16], "last_context": 4242, "requests": 7},
	        {"kind": "agent:T133 kit dash installer:sonnet", "file": "x/agent-def.jsonl", "start": NOW[:16], "last_context": 11, "requests": 1}]
	got = DASH._active_agent_stats(agents, rows)
	assert got["t149-dash-fix-a-20261214"]["last_context"] == 4242, got
	assert "t1490-other" not in got, got
	assert got["t133b-kit-dash"]["last_context"] == 11, got


def _own(job, session, start, ctx, **more):
	"""A stats row of an agent that runs as its own program (`claude -p`): kind session, joined to its registration by `job`."""
	return dict({"kind": "session", "job": job, "project_id": "home", "session": session, "file": session + ".jsonl", "start": start,
	             "last_context": ctx, "requests": 3}, **more)


def test_own_program_agent_gets_its_recording():
	"""T1898: the newest recording of the job that belongs to the present registration is attached, also without an agent id."""
	agents = {"own": {"added": "2026-01-02 00:00:00"}}
	rows = [_own("own", "s0", "2025-12-01T00:00", 1), _own("own", "s1", "2026-01-03T00:00", 2), _own("own", "s2", "2026-01-04T00:00", 3)]
	assert DASH._active_agent_stats(agents, rows)["own"]["last_context"] == 3
	assert DASH._active_agent_stats(agents, rows[::-1])["own"]["last_context"] == 3
	assert DASH._active_agent_stats(agents, rows[:1]) == {}, "a recording of an earlier registration"


def test_own_program_agent_resumed_and_other_session():
	"""T1898: the registered session is found although it started before the latest registration; another session of the job is not."""
	agents = {"own": {"added": "2026-01-02 00:00:00", "agent_id": "s1"}}
	rows = [_own("own", "s1", "2025-12-01T00:00", 2), _own("own", "s9", "2026-01-04T00:00", 3)]
	assert DASH._active_agent_stats(agents, rows)["own"]["last_context"] == 2
	assert DASH._active_agent_stats(agents, rows[1:]) == {}


def test_own_program_agent_project_master_and_flags():
	"""T1898: another project, another job, an archived or idle row and the master's own session are not taken."""
	agents = {"own": {"added": "2000-01-01 00:00:00"}}
	start = "2026-01-03T00:00"
	for row in (_own("own", "s1", start, 2, project_id="other"), _own("own2", "s1", start, 2), _own("own", "s1", start, 2, archived=True),
	            _own("own", "s1", start, 2, idle=True), {"kind": "session", "session": "s1", "file": "own.jsonl", "start": start}):
		assert DASH._active_agent_stats(agents, [row]) == {}, row
	assert DASH._active_agent_stats(agents, [_own("own", "boss", start, 2)], {"session_id": "boss"}) == {}
	assert DASH._active_agent_stats(agents, [_own("own", "boss", start, 2)], {"thread_id": "boss", "session_id": "x"}) == {}
	assert DASH._active_agent_stats(agents, [_own("own", "boss", start, 2)], {"thread_id": "fork", "session_id": "boss"}) == {}
	assert DASH._active_agent_stats(agents, [_own("own", "s1", start, 2)], {"session_id": "boss"})["own"]["last_context"] == 2


def test_master_context_is_not_an_agent_session():
	"""T1898: without a recording of the master's session, the gauge does not show the session of an agent program."""
	parts = sys.modules[DASH._active_agent_stats.__module__]
	live = {"_lock": {"session_id": "boss"}, "_agents": {}, "_inbox": ([], 0)}
	agent = _own("own", "s1", "2026-01-03T00:00", 5555)
	assert parts._context_part(live, [agent], [], quick=True)[0]["last_tokens"] == 0
	mine = {"kind": "session", "session": "boss", "last_context": 77}
	assert parts._context_part(live, [mine, agent], [], quick=True)[0]["last_tokens"] == 77
	assert parts._context_part(live, [agent, mine], [], quick=True)[0]["last_tokens"] == 77


def test_own_program_agent_old_rows_and_same_minute():
	"""T1898: without a registered session a row must start after the registration, also inside the same minute; of two rows of one
	minute the later one wins; a row without a start is not taken."""
	agents = {"own": {"added": "2026-01-02 10:45:30"}}
	import time
	at = lambda second: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.mktime((2026, 1, 2, 10, 45, second, 0, 0, -1))))
	old, new, later = _own("own", "s1", at(1)[:16], 1, started=at(1)), _own("own", "s2", at(40)[:16], 2, started=at(40)), None
	later = _own("own", "s3", at(50)[:16], 3, started=at(50))
	assert DASH._active_agent_stats(agents, [old]) == {}
	assert DASH._active_agent_stats(agents, [_own("own", "s1", at(1)[:16], 1)]) == {}, "a row without seconds of the same minute"
	assert DASH._active_agent_stats(agents, [_own("own", "s1", "", 1)]) == {}
	assert DASH._active_agent_stats(agents, [later, new])["own"]["last_context"] == 3
	assert DASH._active_agent_stats(agents, [new, later])["own"]["last_context"] == 3


def test_transcript_row_from_just_before_the_registration():
	"""T1898: the minute of grace of a transcript row without seconds stays."""
	row = {"kind": "agent:own", "file": "agent-ab.jsonl", "start": "2026-01-02T10:45", "last_context": 9}
	added = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(calendar.timegm((2026, 1, 2, 10, 45, 30))))
	assert DASH._active_agent_stats({"own": {"added": added}}, [row])["own"]["last_context"] == 9


def test_registered_session_beats_an_old_job_label():
	"""T1898: the registration that holds the session id gets the recording, whatever job label it still carries."""
	agents = {"own": {"added": "2026-01-02 00:00:00", "agent_id": "s1"}, "before": {"added": "2026-01-01 00:00:00"}}
	got = DASH._active_agent_stats(agents, [_own("before", "s1", "2026-01-03T00:00", 4)])
	assert list(got) == ["own"] and got["own"]["last_context"] == 4, got


def test_recording_from_before_the_session_was_registered():
	"""T1898: a row without a job is joined by the registered session id and is not the master's."""
	agents = {"own": {"added": "2026-01-02 00:00:00", "agent_id": "s1"}}
	bare = {"kind": "session", "session": "s1", "file": "s1.jsonl", "start": "2026-01-03T00:00", "last_context": 5555}
	assert DASH._active_agent_stats(agents, [bare])["own"]["last_context"] == 5555
	parts = sys.modules[DASH._active_agent_stats.__module__]
	shared = parts.shared
	mine = {"kind": "session", "session": "boss", "last_context": 77}
	real, shared.M.read_procs = shared.M.read_procs, lambda: [dict(agents["own"], kind="agent", agent="own")]
	try:
		for lock, rows, want in (({}, [mine, bare], 77), ({"session_id": "boss"}, [bare], 0), ({"session_id": "boss"}, [mine, bare], 77)):
			live = {"_lock": lock, "_agents": {}, "_inbox": ([], 0)}
			assert parts._context_part(live, rows, [], quick=True)[0]["last_tokens"] == want, (lock, rows)
	finally:
		shared.M.read_procs = real


def test_heartbeat_removed_when_the_thread_does_not_start():
	"""T1898: the beat written at the start does not stay."""
	import threading
	from smk.session import observations

	def refuse(self):
		raise RuntimeError("no thread")
	root = os.path.join(TMP, "beats")
	real, threading.Thread.start = threading.Thread.start, refuse
	try:
		try:
			with observations.pulse(root, "a", "r", "beat"):
				pass
		except RuntimeError:
			pass
		else:
			raise AssertionError("the failure is not reported")
	finally:
		threading.Thread.start = real
	assert not os.path.exists(observations.path(root, "a", "r", "beat"))


def test_agent_done_finds_tokens_by_task_prefix():
	"""T145 #2: agent-done of job t136-... asks the stats ledger for "t136" too, because transcript rows are named "agent:T136 ...";
	no registered agent id needed."""
	asked = []

	def fake_stats(args, quiet=False):
		"""Answer only the key t136 (as a ledger row 'agent:T136 ...' would)."""
		if args[0] == "agent-tokens":
			asked.append(args[1])
			return "777 claude-sonnet-5-5" if args[1] == "t136" else ""
		return ""
	M.run_stats = fake_stats
	M.agent_done("t136-dash-providers-20261214", kind="code")
	assert asked[-1] == "t136", asked
	rows = lf.runs(M.ledger_path())
	assert rows[-1]["tokens"] == 777 and rows[-1]["agent"] == "t136-dash-providers-20261214", rows


if __name__ == "__main__":
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as exc:
				failed += 1
				print("FAIL", name, repr(exc)[:800])
	print("ALL PASS" if not failed else f"{failed} FAILED")
	sys.exit(1 if failed else 0)

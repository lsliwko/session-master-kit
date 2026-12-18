#!/usr/bin/env python3
"""Unit tests of session-stats.py helpers loaded in-process: result_len, _ts, _SessionTiming (turns / partial / estimate), activity rules
and classify, short, find_project fallbacks, _state_dir_config, session_files (agent meta), analyse of fake provider events
(codex-style requests, tool results, auto-review kind) and of a Claude transcript with odd lines, collect, upsert merging, summary windows.
Usage: python3 -I test-kit-session-stats-edge.py [KIT_ROOT]"""
import atexit
import importlib.util, io, json, os, shutil, sys, tempfile, time, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitsse-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
TD = os.path.join(TMP, "tr")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(TD)
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_", "GEMINI_", "CODEX_"))]:
	del os.environ[k]
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, SESSION_MASTER_DIR=STATE, CLAUDE_TRANSCRIPTS_DIR=TD)
S = tkit.load_path("kit_stats_edge", os.path.join(PROJ, "session-master-kit", "session-stats.py"), register=True)


def tearDownModule():
	"""Remove the temp project."""
	shutil.rmtree(TMP, ignore_errors=True)


def iso(sec):
	"""ISO UTC timestamp of the epoch second SEC."""
	return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(sec))


class Helpers(unittest.TestCase):
	"""Pure helpers."""

	def test_result_len_and_ts(self):
		"""Text, list (text / image / other) and bad content; timestamp parsing."""
		self.assertEqual(S.P.get_provider("claude")._result_len("abc"), 3)
		self.assertEqual(S.P.get_provider("claude")._result_len([{"type": "text", "text": "ab"}, {"type": "image"}, {"type": "x", "a": 1}, "skip"]), 2 + 6000 + len(json.dumps({"type": "x", "a": 1})))
		self.assertEqual(S.P.get_provider("claude")._result_len(None), 0)
		self.assertIsNone(S._ts(""))
		self.assertIsNone(S._ts(5))
		self.assertIsNone(S._ts("short"))
		self.assertIsNone(S._ts("2026-99-99T00:00:00Z"))
		self.assertEqual(S._ts("2026-12-14T10:00:00Z"), S._ts("2026-12-14T11:00:00+01:00"))
		self.assertEqual(S._ts("2026-12-14T10:00:00"), S._ts("2026-12-14T10:00:00Z"))

	def test_timing(self):
		"""Complete turns, a partial turn, out-of-order stamps and the short-gap estimate."""
		t = S._SessionTiming()
		for ts, k in ((iso(1000), "task_started"), (iso(1060), "task_complete"), (iso(1100), "task_started"), (iso(1160), "x")):
			t.observe(ts, k)
		r = t.summary()
		self.assertEqual((r["active_s"], r["active_basis"], r["duration_s"]), (120, "partial", 160))
		t = S._SessionTiming()
		t.observe(iso(1000), "task_started")
		t.observe(iso(1000), "task_started")
		t.observe(iso(900), "task_complete")
		t.observe("bad", "turn_aborted")
		self.assertTrue(t.incomplete)
		t = S._SessionTiming()
		t.observe(iso(1000), "task_complete")
		self.assertTrue(t.incomplete)
		t = S._SessionTiming()
		t.observe(iso(1000), "a")
		t.observe(iso(1030), "b")
		self.assertEqual(t.summary()["active_basis"], "estimate")
		self.assertEqual(S._SessionTiming().summary()["active_s"], None)
		t = S._SessionTiming()
		t.observe(iso(0), "task_started")
		t.observe(iso(40), "turn_aborted")
		self.assertEqual(t.summary()["active_basis"], "turns")

	def test_activity_rules(self):
		"""Bad rules are skipped, activities_add comes first, tools_match and match combine, no rule -> other."""
		cfg = {"report": {"activities_add": [{"name": "mine", "tools": ["Bash"], "match": "deploy"}, {"name": "bad", "match": "("}, {"name": "none"}, "x"]}}
		rules = S.activity_rules(cfg)
		self.assertEqual(rules[0][0], "mine")
		self.assertNotIn("bad", [r[0] for r in rules])
		self.assertEqual(S.classify("Bash", "run deploy now", rules), "mine")
		self.assertEqual(S.classify("Bash", "ls -la", rules), "searching")
		self.assertEqual(S.classify("mcp__screenshot", "", rules), "image work")
		self.assertEqual(S.classify("Zzz", "", rules), "other")
		self.assertEqual(S.classify("Read", "a.xyz", rules), "reading other")
		self.assertEqual(S.classify("Edit", "a.py", S.activity_rules({"report": {"activities": [{"name": "only", "tools": ["Edit"]}]}})), "only")

	def test_short_and_read_key(self):
		"""One-line summaries of tool inputs."""
		self.assertEqual(S.short("x"), "")
		self.assertEqual(S.short({"file_path": S.CWD + "/a/b.txt"}), "a/b.txt")
		self.assertEqual(S.short({"command": "x\ny" * 60}).count("\n"), 0)
		self.assertTrue(S.short({"other": 1}).startswith("{"))

	def test_find_project_and_state_config(self):
		"""Outside the kit folder: environment, marker folder, cwd; state_dir from the config."""
		p2 = os.path.join(TMP, "p2")
		os.makedirs(os.path.join(p2, ".git", "deep"))
		old = os.getcwd()
		try:
			with mock.patch.object(S, "KIT_DIR", os.path.join(TMP, "elsewhere")), mock.patch.object(tkit.project_module("folders"), "env_project_dir", return_value=None):
				os.chdir(os.path.join(p2, ".git", "deep"))
				self.assertEqual(os.path.realpath(S.find_project()), os.path.realpath(p2))
				os.chdir(TMP)
				self.assertTrue(S.find_project())
			with mock.patch.object(S, "KIT_DIR", os.path.join(TMP, "elsewhere")), mock.patch.object(tkit.project_module("folders"), "env_project_dir", return_value="/e"):
				self.assertEqual(S.find_project(), "/e")
		finally:
			os.chdir(old)
		with mock.patch.object(S.P, "load_config", return_value={"state_dir": "st"}):
			self.assertEqual(S._state_dir_config("/p"), os.path.join("/p", "st"))
		with mock.patch.object(S.P, "load_config", return_value={}):
			self.assertIsNone(S._state_dir_config("/p"))

	def test_session_files(self):
		"""Main transcript plus sub-agent transcripts, with and without a .meta.json."""
		sid = "sidx"
		sub = os.path.join(TD, sid, "subagents")
		os.makedirs(sub)
		for n in ("agent-a", "agent-b"):
			open(os.path.join(sub, n + ".jsonl"), "w").close()
		with open(os.path.join(sub, "agent-a.meta.json"), "w") as f:
			json.dump({"description": "review", "model": "sonnet"}, f)
		self.assertEqual(S.session_files(sid), [(os.path.join(sub, "agent-a.jsonl"), "agent:review:sonnet"), (os.path.join(sub, "agent-b.jsonl"), "agent")])
		open(os.path.join(TD, sid + ".jsonl"), "w").close()
		self.assertEqual(S.session_files(sid)[0][1], "session")


class Analyse(unittest.TestCase):
	"""analyse() on fake provider events and a messy Claude transcript."""

	def test_provider_events(self):
		"""Codex-style events: requests with tool uses, tool-use-only, tool results with timing, cold spike, effort, auto-review kind."""
		events = [
			{"kind": "request", "ts": iso(1000), "input": 60000, "cache_read": 0, "cache_creation": 5, "output": 9, "model": "codex-auto-review",
			 "effort": "high", "tool_uses": [("Read", {"file_path": "a.md"}), ("Agent", {"prompt": "hello"})]},
			{"kind": "tool_use_only", "ts": iso(1001), "tool": "Read", "args": {"file_path": "a.md"}},
			{"kind": "tool_use_only", "ts": iso(1002), "tool": "Agent", "args": {"prompt": "xyz"}},
			{"kind": "tool_result", "ts": iso(1010), "t_use": iso(1004), "tool": "Bash", "args": {"command": "make test"}, "chars": 400},
			{"kind": "tool_result", "ts": iso(1011), "chars": None},
			{"kind": "request", "ts": iso(1020), "input": 10, "cache_read": 100, "output": 1},
		]
		with mock.patch.object(S.P, "detect_transcript_format", return_value="codex"), mock.patch.object(S.P, "parse_transcript", return_value=iter(events)):
			row = S.analyse(os.path.join(TD, "x.jsonl"), "session")
		self.assertEqual((row["provider"], row["kind"], row["requests"], row["effort"] if "effort" in row else ""), ("gpt", "review", 2, ""))
		self.assertEqual(row["brief_chars"], len("hello") + len("xyz"))
		self.assertEqual(row["tools"]["Bash"]["seconds"], 6)
		self.assertIn("?", row["tools"])
		for fmt in ("antigravity", "gemini-cli"):	# the event parser of each format comes from its provider (providers.parse_transcript)
			with mock.patch.object(S.P, "detect_transcript_format", return_value=fmt), mock.patch.object(S.P, "parse_transcript", return_value=iter(events[:1])):
				self.assertEqual(S.analyse(os.path.join(TD, "y.jsonl"), "agent")["provider"], "gemini")

	def test_claude_transcript_odd_lines(self):
		"""Garbage lines, duplicate message ids, tool results without a tool use, Read repeats and Agent briefs."""
		lines = ["not json", "[1]", json.dumps({"type": "assistant", "timestamp": iso(1000), "message": {"id": "m1", "model": "opus", "effort": "max",
		         "usage": {"input_tokens": 60000, "output_tokens": 3}, "content": [
		             {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.md"}},
		             {"type": "tool_use", "id": "t2", "name": "Agent", "input": {"prompt": "brief text"}}, "junk"]}}),
		         json.dumps({"type": "assistant", "timestamp": iso(1001), "message": {"id": "m1", "usage": {"input_tokens": 5}, "content": []}}),
		         json.dumps({"type": "user", "timestamp": iso(1005), "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "xx" * 300},
		                                                                                 {"type": "tool_result", "tool_use_id": "zz", "content": "y"}, "junk"]}}),
		         json.dumps({"type": "user", "timestamp": iso(1006), "message": {"content": "plain"}})]
		p = os.path.join(TD, "odd.jsonl")
		with open(p, "w") as f:
			f.write("\n".join(lines) + "\n")
		row = S.analyse(p, "session")
		self.assertEqual((row["requests"], row["input"], row["brief_chars"], row["model"]), (1, 60000, len("brief text"), "opus"))
		self.assertEqual(row["effort"], "max")
		self.assertEqual(row["tools"]["Read"]["calls"], 1)
		self.assertIn("?", row["tools"])
		self.assertTrue(S.fmt(row))


class Ledger(unittest.TestCase):
	"""collect, upsert, summary."""

	def test_collect_upsert_summary(self):
		"""collect() analyses session ids, upsert() replaces rows by file, summary() prints and honours --days, empty ledger message."""
		sid = "ledgersid"
		with open(os.path.join(TD, sid + ".jsonl"), "w") as f:
			f.write(json.dumps({"type": "assistant", "timestamp": iso(time.time()), "message": {"id": "a", "model": "m", "usage": {"input_tokens": 5, "output_tokens": 2}, "content": []}}) + "\n")
		buf = io.StringIO()
		with redirect_stdout(buf):
			self.assertEqual(S.summary(0), None)
		self.assertIn("ledger empty", buf.getvalue())
		with redirect_stdout(io.StringIO()):
			rows = S.collect([sid], True)
		self.assertEqual(rows[0]["session"], sid)
		S.upsert(rows)
		S.upsert([dict(rows[0], output=99)])
		with open(S.LEDGER) as f:
			self.assertEqual(len(f.readlines()), 1)
		with open(S.LEDGER, "a") as f:
			f.write("garbage\n")
		self.assertEqual(len(S._read_rows()), 1)
		for days in (0, 7):
			buf = io.StringIO()
			with redirect_stdout(buf):
				S.summary(days)
			self.assertTrue(buf.getvalue().strip())
		buf = io.StringIO()
		with redirect_stdout(buf):
			S.summary(1)
		with mock.patch.object(S, "all_sessions", return_value=[]):
			self.assertIsNone(S.newest_session())
		with mock.patch.object(S, "all_sessions", return_value=[{"sid": "q"}]):
			self.assertEqual(S.newest_session()["sid"], "q")


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])

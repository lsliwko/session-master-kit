#!/usr/bin/env python3
"""Fast transcript fixtures for activity rules and compaction-aware cost weight."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
stats = tkit.load_path("kit_stats_weight", Path(tkit.kit_path("session-stats", root=ROOT)))


def claude_request(mid, context, command=None):
	"""Make a Claude usage record with an optional shell call."""
	content = [] if command is None else [{"type": "tool_use", "name": "Bash", "id": mid, "input": {"command": command}}]
	return {"type": "assistant", "message": {"id": mid, "model": "claude", "usage": {"cache_read_input_tokens": context},
	                                        "content": content}}


def claude_result(mid, tokens):
	"""Make one Claude tool result of the specified estimated token count."""
	return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": mid, "content": "x" * (tokens * 4)}]}}


class SessionStatsWeight(unittest.TestCase):
	"""Exercise real provider parsers and the persisted weight formula."""

	def setUp(self):
		"""Keep transcript and ledger fixtures in their own folder."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.folder = Path(temp.name)

	def jsonl(self, rows):
		"""Write one transcript and return its analysed session row."""
		path = self.folder / "session.jsonl"
		path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
		return stats.analyse(str(path), "session")

	def test_classification(self):
		"""Specific shell rules win over broad keywords and allow configuration overrides."""
		rules = stats.activity_rules({})
		cases = {
			"sed -n '3,12p' tests/test_rules.py": "reading code",
			"cat src/config.json": "reading code",
			"head -20 'src/a file.ts'": "reading code",
			"awk '{print $1;}' 'src/example.java'": "reading code",
			"tail -n 20 build/README.md": "reading docs",
			"cat 'docs/Waiting and build.md'": "reading docs",
			"cd 'my repo' && /usr/bin/head -5 ./src/Main.java": "reading code",
			"python3 -I tools/doc-search.py q 'how to build'": "reading docs",
			"python3 -I session-master-kit/master.py procs": "task tracking",
			"CACHE=/cache nice -n 20 python3 -I /kit/session-master-kit/session-stats.py show": "task tracking",
			"bash ./tasks-list.sh": "task tracking",
			"git -C 'my repo' --no-pager diff -- tests/unit.py": "git",
			"git show HEAD:README.md": "git",
			"git branch --show-current": "git",
			"git branch new-branch": "shell other",
			"git add README.md": "shell other",
			"echo README.md": "shell other",
			"echo '" + ("text " * 20) + "build'": "shell other",
			"sed -i.bak 's/a/b/' script.py": "shell other",
			"tail -n 20 -f changes.md": "waiting/monitoring",
			"rg needle src/main.py": "searching",
			"python3 -m unittest": "compile/test runs",
		}
		for command, activity in cases.items():
			with self.subTest(command=command):
				self.assertEqual(stats.classify("Bash", command, rules), activity)
		custom = {"name": "custom", "tools": ["Bash"], "match": "master"}
		for key in ("activities", "activities_add"):
			rules = stats.activity_rules({"report": {key: [custom]}})
			self.assertEqual(stats.classify("Bash", "python3 -I master.py procs", rules), "custom")
		rules = stats.activity_rules({"report": {"activities_add": [dict(custom, full_command=True)]}})
		self.assertEqual(stats.classify("Bash", "echo '" + "text " * 20 + "master'", rules), "custom")

	def test_claude_boundaries(self):
		"""Use native markers even without a large drop and give terminal results zero weight."""
		command = "head -3 " + "nested/" * 16 + "main.py"
		row = self.jsonl([
			claude_request("one", 100000, command), claude_result("one", 40),
			claude_request("two", 110000, "cat notes.md"), claude_result("two", 25),
			{"type": "system", "subtype": "compact_boundary"},
			claude_request("three", 95000, "git log"), claude_result("three", 20),
			claude_request("four", 100000, "echo done"), claude_result("four", 10),
		])
		self.assertEqual(row["requests"], 4)
		self.assertEqual(row["cost_weight_basis"], "until_compaction")
		weights = {name: data["cost_weight"] for name, data in row["activities"].items()}
		self.assertEqual(weights, {"reading code": 40, "reading docs": 0, "git": 20, "shell other": 0})
		self.assertEqual(row["tools"]["Bash"]["cost_weight"], 60)
		self.assertEqual(row["activity_hours"]["?"]["claude"], weights)
		self.assertEqual([r["cost_weight"] for r in row["targets"]], [40, 20, 0, 0])
		self.assertEqual(row["biggest"][0]["later_requests"], 1)
		self.assertEqual(len(row["biggest"][0]["what"]), 90)

	def test_codex_linked_markers(self):
		"""Stop at the first linked Codex marker and disregard its later duplicate."""
		def request(context):
			"""One request record with the given context size."""
			return {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": context}}}}

		def item(kind, **kwargs):
			"""One response item record of the given kind."""
			return {"type": "response_item", "payload": {"type": kind, **kwargs}}

		def shell(call_id, command):
			"""A shell call and its result."""
			return [item("function_call", name="Bash", call_id=call_id, arguments=json.dumps({"command": command})),
			        item("function_call_output", call_id=call_id, output="x" * 80)]

		row = self.jsonl([
			{"type": "session_meta", "payload": {"model": "gpt"}},
			request(100000), *shell("a", "echo first"),
			item("compaction", id="boundary"),
			request(99000), *shell("b", "cat main.py"),
			{"type": "compacted", "payload": {"compaction_response_id": "boundary"}},
			request(100000),
			{"type": "compacted", "payload": {}},
			request(100100),
		])
		self.assertEqual(row["activities"]["shell other"]["cost_weight"], 0)
		self.assertEqual(row["activities"]["reading code"]["cost_weight"], 20)

	def test_gemini_fallback(self):
		"""Infer a boundary using total context and count results after the request that produced the calls."""
		def request(context, command=None):
			"""One request record with the given context size."""
			calls = [] if command is None else [{"name": "Bash", "args": {"command": command}, "result": "x" * 80}]
			return {"type": "gemini", "tokens": {"input": context, "cached": context // 2}, "toolCalls": calls}

		path = self.folder / "session-001.json"
		path.write_text(json.dumps({"messages": [
			request(100000, "cat main.py"), request(85000, "cat notes.md"),
			request(25000, "git log"), request(15000, "echo done"),
		]}), encoding="utf-8")
		row = stats.analyse(str(path), "session")
		self.assertEqual({k: v["cost_weight"] for k, v in row["activities"].items()},
		                 {"reading code": 20, "reading docs": 0, "git": 20, "shell other": 0})

	def test_legacy_ledger(self):
		"""Report a legacy row without changing it, then replace it through normal recording."""
		row = self.jsonl([claude_request("one", 1000)])
		path = self.folder / "session-stats.jsonl"
		old = dict(row)
		del old["cost_weight_basis"]
		data = json.dumps(old) + "\n"
		path.write_text(data, encoding="utf-8")
		with patch.multiple(stats, LEDGER=str(path), STATE=str(self.folder)):
			with contextlib.redirect_stdout(io.StringIO()) as output:
				stats.summary(None)
			self.assertIn("1 transcript(s) still have legacy", output.getvalue())
			self.assertEqual(path.read_text(encoding="utf-8"), data)
			stats.upsert([row])
		self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["cost_weight_basis"], "until_compaction")


if __name__ == "__main__":
	unittest.main()

#!/usr/bin/env python3
"""`agent-run` with hard rules: the fixed part stands first, in the system prompt, byte-equal for one project and kind."""
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("contract", HERE / "test-kit-agent-launch-contract.py")
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


class FixedPrompt(unittest.TestCase):
	config, run_job, start, argv, work = (contract.Launch.config, contract.Launch.run_job, contract.Launch.start,
	                                      contract.Launch.argv, contract.Launch.work)

	def setUp(self):
		contract.Launch.setUp(self)
		for folder, mark in ((self.root, "HOME"), (self.other, "OTHER")):
			(folder / "docs" / "rules").mkdir(parents=True)
			(folder / "docs" / "hard-rules.md").write_text("# Core\n1. %s-CORE\n" % mark, encoding="utf-8")
			(folder / "AGENTS.md").write_text("%s-AGENTS\n" % mark, encoding="utf-8")
			(folder / "CLAUDE.md").write_text("@AGENTS.md\n@docs/handover.md\nOWN-%s\n" % mark, encoding="utf-8")
			(folder / "docs" / "handover.md").write_text("%s-HANDOVER\n" % mark, encoding="utf-8")
			(folder / "docs" / "rules" / "all.md").write_text("# A\n%s-SHARED\n" % mark, encoding="utf-8")
			(folder / "docs" / "rules" / "code.md").write_text("# C [for: code]\n%s-CODE\n" % mark, encoding="utf-8")
			(folder / "docs" / "rules" / "art.md").write_text("# R [for: art]\n%s-ART\n" % mark, encoding="utf-8")
		(self.root / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
		self.config({"hard_rules_areas": "docs/rules", "projects": {"other": {
			"folder": str(self.other), "hard_rules": "docs/hard-rules.md", "hard_rules_areas": "docs/rules"}}})

	def given(self, job, *extra, brief=b"Do the job.\n"):
		"""-> (system prompt file, claudeMdExcludes) of a run of JOB."""
		self.brief.write_bytes(brief)
		result = self.start(job, "claude", *extra)
		self.assertEqual(result.returncode, 0, result.stderr)
		args = self.argv(job)
		text = Path(args[args.index("--append-system-prompt-file") + 1]).read_text(encoding="utf-8") if "--append-system-prompt-file" in args else ""
		used = json.loads(Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8")) if "--settings" in args else {}
		self.assertLessEqual(args.count("--settings"), 1, args)
		return text, used.get("claudeMdExcludes", []), used

	def order(self, text, *marks):
		places = [text.find(m) for m in marks]
		self.assertTrue(-1 not in places and places == sorted(places), "%s at %s" % (marks, places))

	def test_home(self):
		text, excludes, used = self.given("first-job")
		again = self.given("second-job", brief=b"Another task about a portrait.png\n")[0]
		self.assertEqual(text, again)
		self.order(text, "HOME-CORE", "HOME-SHARED", "HOME-AGENTS", "OWN-HOME", "HOME-CODE")
		for absent in ("HOME-HANDOVER", "HOME-ART", "first-job", "Do the job"):
			self.assertNotIn(absent, text)
		self.assertEqual(excludes, [os.path.join(str(self.root), n) for n in ("CLAUDE.md", "AGENTS.md")])
		self.assertIn("Stop", used["hooks"], "the message hooks stay")

	def test_the_bytes_do_not_name_the_copy_of_the_job(self):
		import shutil
		for job in ("t101-a", "t102-b"):
			shutil.copytree(self.root / "docs", self.work(job) / "copy" / "docs")
			for name in ("AGENTS.md", "CLAUDE.md"):
				shutil.copy(self.root / name, self.work(job) / "copy" / name)
		first, second = (self.given(job, "--root", str(self.work(job) / "copy"))[0] for job in ("t101-a", "t102-b"))
		self.assertIn("HOME-AGENTS", first)
		self.assertEqual(first, second)

	def test_only_imports_of_files_leave_the_claude_file(self):
		kept = "@automation contact\n```\n@AGENTS.md\n```\n"
		(self.root / "CLAUDE.md").write_text("@AGENTS.md\n@docs/handover.md\n" + kept, encoding="utf-8")
		text = self.given("imports")[0]
		self.assertIn(kept, text)
		self.assertNotIn("HOME-HANDOVER", text)

	def test_a_claude_file_which_is_not_utf8_starts_the_agent(self):
		(self.root / "CLAUDE.md").write_bytes("@AGENTS.md\n@docs/handover.md\nGr\u00f6\u00dfe\n".encode("latin-1"))
		self.assertIn("Gr", self.given("latin")[0])

	def prints(self, rows):
		"""The fake Claude prints ROWS."""
		(self.bin / "claude").write_text("#!/usr/bin/env python3\n" + contract.FAKE.replace(
			'elif name == "claude":\n', 'elif name == "claude":\n\tprint(%r)\nelif False:\n' % json.dumps(rows)), encoding="utf-8")

	def usual(self):
		"""The usual cache reads by key."""
		rows = json.loads((self.state / "prompt-fixed.json").read_text(encoding="utf-8"))
		return {key: row["reads"] for key, row in rows.items() if row.get("reads")}

	def test_first_request_of_a_message_array_is_recorded(self):
		"""The verbose form: one array of all messages."""
		rows = [{"type": "system", "subtype": "init", "session_id": contract.SESSION},
		        {"type": "assistant", "parent_tool_use_id": None, "message": {"usage": {"cache_creation_input_tokens": 250, "cache_read_input_tokens": 1200}}},
		        {"type": "assistant", "message": {"usage": {"cache_creation_input_tokens": 7, "cache_read_input_tokens": 9}}},
		        {"type": "result", "result": "report", "session_id": contract.SESSION, "is_error": False, "usage": {"input_tokens": 1, "output_tokens": 2}}]
		self.prints(rows)
		self.given("counted")
		self.assertEqual(contract.Launch.entry(self, "counted")["first_request"], {"written": 250, "read": 1200})
		self.assertEqual(self.usual(), {}, "the program chose the model: its reads say nothing about another start")
		self.given("named", "--model", "claude-sonnet-5-5")
		self.assertEqual(self.usual(), {"home|code|claude|claude-sonnet-5-5": [1200]})
		self.prints(rows[3:])
		result = self.run_job("--follow-up", "counted", self.brief)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertNotIn("first_request", contract.Launch.entry(self, "counted"), "the tokens of the run before")

	def test_the_brief_is_read_once(self):
		"""What is checked is what is sent, also when the file is saved again in between."""
		source = (contract.KIT / "smk" / "agents" / "agent_run.py").read_text(encoding="utf-8")
		self.assertEqual(source.count("opts.brief.expanduser().read"), 1)

	def test_added_project(self):
		text, excludes, _ = self.given("far", "--project", "other")
		self.order(text, "OTHER-CORE", "OTHER-SHARED", "OTHER-AGENTS", "OTHER-CODE")
		for absent in ("HOME-CORE", "OTHER-HANDOVER", "OTHER-ART"):
			self.assertNotIn(absent, text)
		self.assertEqual(excludes, [])

	def test_a_home_without_a_handover_import_keeps_its_files(self):
		(self.root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
		text, excludes, _ = self.given("plain")
		self.order(text, "HOME-CORE", "HOME-SHARED", "HOME-CODE")
		self.assertNotIn("HOME-AGENTS", text)
		self.assertEqual(excludes, [])

	def test_a_brief_in_the_wrong_order_starts_nothing(self):
		self.brief.write_bytes(b"GOAL: fix\nRead docs/hard-rules.md first.\n")
		result = self.start("wrong", "claude")
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("fixed parts of a prompt first", result.stderr)
		self.assertFalse((self.work("wrong") / "claude-rules.md").exists())

	def test_without_hard_rules_nothing_is_added(self):
		self.config({})
		(self.root / "docs" / "hard-rules.md").unlink()
		self.assertEqual(self.given("none")[0], "")


if __name__ == "__main__":
	unittest.main()

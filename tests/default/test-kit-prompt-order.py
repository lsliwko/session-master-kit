#!/usr/bin/env python3
"""Fixed parts of a prompt first: the check before the start, the fixed part's hash, the cached tokens, the template and the rule."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.path.insert(0, str(KIT))
from smk.agents import prompt_order  # noqa: E402

GOOD = ("App repo /x.\n0. RULES: Read docs/hard-rules.md first and write `Hard rules read: docs/hard-rules.md`.\n"
        "Report form: 6 lines.\nJOB: t12-fix, 2026-12-27\n1. USER'S WORDS: T12, 16:48, do it\n")


def write(path, data):
	Path(path).write_bytes(data)


class Order(unittest.TestCase):
	def refused(self, text, what, job="t12-fix"):
		self.assertIn(what, prompt_order.check(text, job)[0], text)

	def test_good_and_unjudged(self):
		self.assertEqual(prompt_order.check(GOOD, "t12-fix"), ("", ""))
		self.assertEqual(prompt_order.check("2026-12-27 T12 look at it", "t12-fix"), ("", ""), "no rules line: not judged")
		self.assertEqual(prompt_order.check("# Review 1.5.0 of the review page\nRead first: docs/hard-rules.md\n", "review"), ("", ""))

	def test_planted_breaches(self):
		self.refused("GOAL: fix\nRead docs/hard-rules.md first.\n", "comes after the task")
		for head, what in (("2026-12-27", "a date"), ("27 December", "a date"), ("at 16:48", "a time"), ("task T12", "a task number"), ("task T1", "a task number"),
		                   ("/c/agents/x", "a work folder"), ("brief t12-fix", "the job name")):
			self.refused(head + "\nRead docs/hard-rules.md first.\n", what)

	def test_the_kits_own_project_lines(self):
		rules = "0. RULES: Read docs/hard-rules.md first.\n"
		for head in ("t12-fix repo /p/worktrees/t12-fix (work ONLY there; coordination project /p holds the registry).\n",
		             "tree repo /p/agents/t12-fix/tree (work ONLY there; coordination project /p holds the registry).\n",
		             "Project app. Work in /p/agents/t12-fix. Use the shared kit at /k only.\nRead /p/agents/t12-fix/AGENTS.md before starting.\n"
		             "Docs: /p/agents/t12-fix/docs. Tools: /p/2026-12-27/tools. Use these.\n"):
			self.assertEqual(prompt_order.check(head + rules, "t12-fix"), ("", ""), head)

	def test_a_title_is_only_a_hint(self):
		self.assertEqual(prompt_order.check("MODEL: x (reason: order of 22 December)\nRead docs/hard-rules.md first.\n"), ("", ""))
		refusal, hint = prompt_order.check("# Fix (task T12, job t12-fix)\nRead docs/hard-rules.md first.\n", "t12-fix")
		self.assertEqual(refusal, "")
		self.assertIn("title", hint)

	def test_late_report_form_is_a_hint(self):
		refusal, hint = prompt_order.check("Read docs/hard-rules.md first.\nGOAL: fix\nReport form: 6 lines\n")
		self.assertEqual(refusal, "")
		self.assertIn("line 3", hint)
		self.assertIn("line 4", prompt_order.check("Read docs/hard-rules.md first.\n2. TASK\nfix it\nReport form: 6 lines\n")[1], "a bare heading")

	def test_fixed_part_change_names_the_file(self):
		with tempfile.TemporaryDirectory() as state:
			text = "intro\nContents of /a.md:\none\nContents of /b.md:\ntwo\n"
			self.assertEqual(prompt_order.changed(state, "k", text, write), "")
			self.assertEqual(prompt_order.changed(state, "k", text, write), "")
			note = prompt_order.changed(state, "k", text.replace("two", "2"), write)
			self.assertTrue("/b.md" in note and "/a.md" not in note, note)

	def test_low_cache_read_warns_once_usual_is_known(self):
		with tempfile.TemporaryDirectory() as state:
			for _ in range(3):
				self.assertEqual(prompt_order.first_request(state, "k", 10, 1000, write), "")
			self.assertEqual(prompt_order.first_request(state, "k", 10, 900, write), "")
			self.assertIn("read 100 tokens", prompt_order.first_request(state, "k", 900, 100, write))

	def test_a_damaged_history_is_no_history(self):
		"""The file only informs: a value of a wrong type must not end a run."""
		with tempfile.TemporaryDirectory() as state:
			for damaged in (1, {"a": 1}, "text", None, [10 ** 310] * 4, [-1] * 4):
				write(os.path.join(state, "prompt-fixed.json"), json.dumps({"k": {"reads": damaged}}).encode())
				self.assertEqual(prompt_order.first_request(state, "k", 10, 1000, write), "")
				with open(os.path.join(state, "prompt-fixed.json"), encoding="utf-8") as f:
					self.assertEqual(json.load(f)["k"]["reads"], [1000])

	def test_hook_refuses_before_the_start(self):
		with tempfile.TemporaryDirectory() as root:
			def run(prompt):
				payload = {"tool_name": "Agent", "hook_event_name": "PreToolUse", "tool_input": {"prompt": prompt, "description": "x"}}
				result = subprocess.run([sys.executable, "-I", str(KIT / "agent-brief-hook.py")], input=json.dumps(payload), cwd=root,
				                        env=dict(os.environ, SESSION_MASTER_PROJECT_DIR=root, SESSION_MASTER_DIR=root), text=True,
				                        capture_output=True, timeout=150)
				return result.stdout + result.stderr
			self.assertIn("fixed parts of a prompt first", run("2026-12-27\nRead docs/hard-rules.md first.\nSTOP AFTER: report\n"))
			dated = run("Work of myjob-7.\nRead docs/hard-rules.md first.\nStatus file: docs/agent-status/myjob-7-20261228.md\nSTOP AFTER: report\n")
			self.assertIn("fixed parts of a prompt first", dated)	# the job name without the date of its status file
			good = run("Read docs/hard-rules.md first.\nSTOP AFTER: report\n")
			self.assertNotIn("fixed parts of a prompt first", good)
			self.assertNotIn("Traceback", good)

	def test_template_and_default_rules(self):
		template = (KIT / "templates" / "brief-template.md").read_text(encoding="utf-8")
		block = template.split("```")[1]
		places = [block.index(m) for m in ("0. RULES:", "7. REPORT:", "THIS JOB: <job>", "Status file: ", "1. USER'S WORDS", "8. MODEL:")]
		self.assertEqual(places, sorted(places))
		self.assertEqual(prompt_order.check(block.replace("<job>", "t12-fix").replace("<yyyymmdd>", "20261227"), "t12-fix"), ("", ""))
		self.assertIn("FIXED PARTS OF A PROMPT FIRST", (KIT / "templates" / "starter/docs/hard-rules.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
	unittest.main()

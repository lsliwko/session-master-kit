#!/usr/bin/env python3
"""Hard rules by kind of job (hard_rules.py): tags on rules and headings, inheritance, doubtful tags, files that cannot be split,
`master.py rules`, `brief --kind` and the Agent brief hook. Usage: python3 test-kit-rules-per-type.py [KIT_PROJECT_ROOT]"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")
KINDS = ("art", "board", "code", "ui", "story", "voice", "video", "kit", "test", "docs", "ops")

TAGGED = """# HARD RULES
Intro for everyone.

## Art [for: art, video]
1. Art rule one – café
   continued line of one
   a. indented sub-rule of one

   indented paragraph of one
2. [for: board] Board rule two
2a. Sub-rule of two
2a1. Deeper sub-rule of two
2b. [for: code] Code sub-rule of two
3. Never do this [for: all]

## Repo
4. Untagged rule four
5. Misspelt rule five [for: art, bord]
6. Broken tag six [for: art
7. Example tag seven `[for: art]`
8. Test rule eight [FOR: Test]
```
9. [for: art] not a rule, inside a fence
```
10. Rule ten [for: ui]
10a. Sub-rule of ten
<!--
## Hidden [for: voice]
-->
11. Rule eleven
"""


class Fx(unittest.TestCase):
	"""A temp project with a copy of the kit."""
	def setUp(self):
		"""Create the project folder with a tagged rules file."""
		self.T = os.path.realpath(tempfile.mkdtemp(prefix="kitrules-"))
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		os.makedirs(os.path.join(self.P, "docs", "agent-status"))
		tkit.copy_kit(os.path.join(self.P, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json", ))
		state = os.path.join(self.T, "state")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=state, CLAUDE_RAG_DIR=state,
		                CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_DIR", "SESSION_MASTER_PROVIDER", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "MASTER_PROJECT_ONLY"):
			self.env.pop(k, None)
		self.rules(TAGGED)

	def rules(self, text, name="docs/hard-rules.md"):
		"""Write TEXT as the rules file NAME."""
		with open(os.path.join(self.P, name), "w", encoding="utf-8", newline="") as f:
			f.write(text)

	def config(self, **conf):
		"""Write the project config."""
		with open(os.path.join(self.P, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(conf, f)

	def script(self, name, *args, stdin=None):
		"""Run kit script NAME; return (exit code, stdout, stderr)."""
		r = fixture_cli.run([sys.executable, "-I", os.path.join(self.P, "session-master-kit", name), *args], input=stdin, capture_output=True,
		                   encoding="utf-8", cwd=self.P, env=self.env, timeout=300)
		return r.returncode, r.stdout, r.stderr

	def show(self, *args):
		"""(printed rules text, closing line) of a successful `master.py rules ARGS`; an empty line separates the two."""
		rc, out, err = self.script("master.py", "rules", *args)
		self.assertEqual(rc, 0, out + err)
		body, _sep, last = out.rstrip("\n").rpartition("\n")
		return body, last

	def left(self, *args):
		"""Labels the closing line names as left out."""
		m = re.search(r"left out: (.*?)(?:; file not split: .*)? \(full file: ", self.show(*args)[1])
		return [] if m.group(1) == "none" else m.group(1).split(", ")


class TestRules(Fx):
	"""`master.py rules`."""
	def test_untagged_file_is_printed_whole(self):
		"""A file without tags gives every kind the whole file, byte for byte."""
		text = re.sub(r"\[(?i:for):[^\]\n]*\]?", "", TAGGED)
		self.rules(text)
		for kind in KINDS:
			body, last = self.show("--kind", kind)
			self.assertEqual(body, text)
			self.assertIn("left out: none (full file: docs/hard-rules.md)", last)
		self.assertEqual(self.show()[0], text)

	def test_selection_per_kind(self):
		"""Own tag, inherited tag, heading tag, untagged and doubtful tags."""
		self.assertEqual(self.left("--kind", "code"), ["1", "2", "2a", "2a1", "8", "10", "10a"])
		self.assertEqual(self.left("--kind", "art"), ["2", "2a", "2a1", "2b", "8", "10", "10a"])
		self.assertEqual(self.left("--kind", "board"), ["1", "2b", "8", "10", "10a"])
		self.assertEqual(self.left("--kind", "ui"), ["1", "2", "2a", "2a1", "2b", "8"])
		self.assertEqual(self.left("--kind", "test"), ["1", "2", "2a", "2a1", "2b", "10", "10a"])

	def test_several_kinds_are_a_union(self):
		"""Two kinds give the rules of both; order and repeats do not matter."""
		self.assertEqual(self.left("--kind", "code,test"), ["1", "2", "2a", "2a1", "10", "10a"])
		self.assertEqual(self.left("--kind", "test, code,test"), ["1", "2", "2a", "2a1", "10", "10a"])
		self.assertEqual(self.left("--kind", "art,board,code,test,ui"), [])
		self.assertEqual(self.show("--kind", "art,board,code,test,ui")[0], TAGGED)

	def test_rule_is_whole_and_word_for_word(self):
		"""Continuation lines, indented sub-rules, fences and comments stay with their rule."""
		one = TAGGED[TAGGED.index("1. Art"):TAGGED.index("2. [for")]
		eight = TAGGED[TAGGED.index("8. Test"):TAGGED.index("10. Rule")]
		art, test = self.show("--kind", "art")[0], self.show("--kind", "test")[0]
		self.assertIn(one, art)
		self.assertNotIn("of one", test)
		self.assertIn(eight, test)
		self.assertNotIn("inside a fence", art)
		self.assertNotIn("Hidden", art)
		self.assertIn("Hidden", self.show("--kind", "ui")[0])

	def test_heading_stays_with_a_rule_below_it(self):
		"""A tagged heading is printed for another kind when a rule below it is."""
		self.assertIn("## Art", self.show("--kind", "code")[0])
		self.rules("# R\n## Art [for: art]\n1. one\n### Deep\n2. two\n## Repo\n3. three\n")
		self.assertEqual(self.show("--kind", "code")[0], "# R\n## Repo\n3. three\n")
		self.assertEqual(self.left("--kind", "code"), ["1", "2"])

	def test_every_rule_reaches_a_kind(self):
		"""No rule of a tagged file is lost for all kinds, and every left-out rule is named."""
		seen = ""
		for kind in KINDS:
			body = self.show("--kind", kind)[0]
			seen += body
			left = self.left("--kind", kind)
			for num in ("1", "2", "2a", "2a1", "2b", "3", "4", "5", "6", "7", "8", "10", "10a", "11"):
				self.assertEqual(bool(re.search(r"(?m)^%s\. " % num, body)), num not in left, (kind, num))
		for line in TAGGED.splitlines():
			self.assertIn(line, seen)

	def test_shapes_that_must_not_hide_rules(self):
		"""Loose paragraphs, aligned and bold numbers, bullets, underlined headings and new sections are not swallowed by a tagged rule."""
		cases = (
			("1. a [for: art]\n\nFor everyone.\n", "For everyone."),
			(" 9. a [for: art]\n10. b\n", "10. b"),
			("9. a [for: art]\n 10. b\n", "10. b"),
			("**1.** a [for: art]\n**2.** b\n", "**2.** b"),
			("- a [for: art]\n- b\n", "- b"),
			("1. a [for: art]\n- b\n", "- b"),
			("## A [for: art]\n1. a\n\nRepo\n----\n2. b\n", "2. b"),
			("## A [for: art]\n1. a\n## B\n1a. b\n", "1a. b"),
			("## A [for: art]\n1. a [for: code]\n\nmore of a\n", "more of a"),
			("## A [for: art]\n1. a [for: code]\n- more of a\n", "- more of a"),
			("1. a [for: art]\n1A. b [for: code]\n", "1A. b"),
			("<!-- ## A [for: art] -->\n1. b\n", "1. b"),
			("﻿1. b\n", "1. b"),
		)
		for text, want in cases:
			self.rules(text)
			self.assertIn(want, self.show("--kind", "code")[0], text)

	def test_file_that_cannot_be_split_is_whole(self):
		"""An unclosed fence or comment gives the whole file and says why."""
		for mark, why in (("```", "unclosed code fence"), ("<!-- x", "unclosed comment")):
			text = "1. a [for: art]\n%s\n2. b\n" % mark
			self.rules(text)
			body, last = self.show("--kind", "code")
			self.assertEqual(body, text)
			self.assertIn("left out: none; file not split: " + why, last)

	def test_repeated_numbers_and_unnumbered_rules_are_named(self):
		"""Left-out labels are unambiguous: a line number where the rule number repeats or is missing."""
		self.rules("## A\n1. a [for: art]\n- b [for: art]\n## B\n1. c\n## Only art [for: art]\n")
		self.assertEqual(self.left("--kind", "code"), ["1 (line 2)", "line 3", "line 6"])

	def test_list(self):
		"""--list: one line per rule with its kinds and the source of an inherited or doubtful tag."""
		body, last = self.show("--list")
		self.assertRegex(body, r"(?m)^1 +art, video \(from heading\) +1\. Art rule")
		self.assertRegex(body, r"(?m)^2a1 +board \(from 2a\)")
		self.assertRegex(body, r"(?m)^4 +all +4\. ")
		self.assertRegex(body, r"(?m)^5 +all \(unknown: bord\)")
		self.assertRegex(body, r"(?m)^6 +all \(unknown: no closing \]\)")
		self.assertNotIn("continued line", body)
		body, last = self.show("--kind", "code", "--list")
		self.assertRegex(body, r"(?m)^- 1 ")
		self.assertRegex(body, r"(?m)^\+ 2b ")
		self.assertIn("Rules for code: 7 of 14; left out: 1, 2,", last)

	def test_bad_arguments(self):
		"""An unknown or empty kind, an unknown argument and a missing file never print a partial list."""
		for args in (("--kind", "cod"), ("--kind", "code,cod"), ("--kind", ","), ("--kind",), ("--kind=code",)):
			rc, out, err = self.script("master.py", "rules", *args)
			self.assertEqual((rc, out), (2, ""), args)
			self.assertTrue(err, args)
		os.remove(os.path.join(self.P, "docs", "hard-rules.md"))
		rc, out, err = self.script("master.py", "rules", "--kind", "code")
		self.assertEqual((rc, out), (1, ""))
		self.assertIn("cannot read", err)

	def test_config(self):
		"""Own kinds (task_categories) and an own rules file."""
		self.config(task_categories=["code", "Legal"], hard_rules_file="docs/RULES.md")
		self.rules("1. a [for: legal]\n2. b [for: art]\n3. c [for: code]\n", "docs/RULES.md")
		self.assertEqual(self.left("--kind", "code"), ["1"])
		self.assertEqual(self.left("--kind", "legal"), ["3"])
		self.assertIn("(full file: docs/RULES.md)", self.show()[1])


class TestKindCategory(Fx):
	"""Task category guessed from a free agent kind."""
	def test_category_starts_a_word(self):
		"""A category or alias counts at the start of a word only."""
		code = ("import sys; sys.path.insert(0, %r); import master; print([master.kind_category(k) for k in "
		        "('build', 'latest-run', 'guide', 'board-fix', 'fix_boards', 'ui-tests', 'dashboard')])" % os.path.join(self.P, "session-master-kit"))
		r = subprocess.run([sys.executable, "-c", code], capture_output=True, encoding="utf-8", cwd=self.P, env=self.env, timeout=300)
		self.assertEqual(r.stdout.strip(), "['ops', None, None, 'board', 'board', 'ui', None]", r.stderr)


class TestBrief(Fx):
	"""`brief --kind` and the Agent brief hook."""
	def brief(self, job, *args):
		"""Run `brief JOB ARGS`; return (text of the brief file, stderr)."""
		rc, out, err = self.script("master.py", "brief", job, "--no-register", *args)
		self.assertEqual(rc, 0, out + err)
		with open(os.path.join(self.P, "session-master-kit", "briefs", job + ".md"), encoding="utf-8") as f:
			return f.read(), err

	def hook(self, prompt):
		"""Exit code of the Agent brief hook for PROMPT (2 = blocked)."""
		return self.script("agent-brief-hook.py", stdin=json.dumps({"tool_name": "Agent", "hook_event_name": "PreToolUse",
		                   "tool_input": {"subagent_type": "general-purpose", "prompt": prompt}}))[0]

	def test_brief_with_and_without_kind(self):
		"""--kind writes the command, which works as written; no kind keeps the whole-file line."""
		text, _err = self.brief("plain")
		self.assertIn("Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top", text)
		self.assertNotIn("rules --kind", text)
		text, err = self.brief("kinds", "--kind", "code,test")
		self.assertIn("0. RULES: Run `python3 -I session-master-kit/master.py rules --kind code,test` first", text)
		self.assertIn("write `Hard rules read: docs/hard-rules.md (code, test)` at the top of your status file", text)
		self.assertNotIn("first (whole)", text)
		self.assertIn("read docs/hard-rules.md whole", text)
		self.assertIn("left out: 1, 2, 2a, 2a1, 10, 10a", err)
		self.assertEqual(self.hook(text), 0)

	def test_brief_unknown_kind_is_refused_before_anything_is_written(self):
		"""A typo in --kind: exit 2, no brief file."""
		rc, _out, err = self.script("master.py", "brief", "typo", "--kind", "cod")
		self.assertEqual(rc, 2)
		self.assertIn("unknown kind cod", err)
		self.assertFalse(os.path.exists(os.path.join(self.P, "session-master-kit", "briefs", "typo.md")))

	def test_brief_for_another_repo_uses_full_paths(self):
		"""--repo: the command and the rules file are named by absolute path."""
		other = os.path.join(self.T, "other")
		os.makedirs(other)
		text, _err = self.brief("away", "--repo", other, "--kind", "code")
		self.assertIn(os.path.join(self.P, "session-master-kit", "master.py"), text)
		self.assertIn("read %s whole" % os.path.join(self.P, "docs/hard-rules.md"), text)

	def test_brief_names_the_configured_rules_file(self):
		"""hard_rules_file: the brief names that file and the hook accepts it."""
		self.config(hard_rules_file="docs/RULES.md")
		self.rules(TAGGED, "docs/RULES.md")
		for job, args in (("ownrules", ()), ("ownkind", ("--kind", "code"))):
			text, _err = self.brief(job, *args)
			self.assertNotIn("docs/hard-rules.md", text)
			self.assertIn("Hard rules read: docs/RULES.md", text)
			self.assertEqual(self.hook(text), 0)

	def test_template_without_the_rules_sentence_is_kept(self):
		"""An own template without the sentence stays unchanged and a note says so."""
		self.config(tooling={"template": "docs/tpl.md"})
		self.rules("```\n0. RULES: docs/hard-rules.md must be read.\n```\n", "docs/tpl.md")
		text, err = self.brief("own", "--kind", "code")
		self.assertIn("0. RULES: docs/hard-rules.md must be read.", text)
		self.assertIn("--kind has no effect", err)

	def test_hook_accepts_both_forms_only(self):
		"""Code and full-rules briefs require a nonempty line naming the stopping point."""
		for brief in ("Read docs/hard-rules.md first (whole).",
		              "Run `python3 -I session-master-kit/master.py rules --kind code` first.",
		              'Run `python3 -I "/a b/session-master-kit/master.py" rules --kind code,test` first. Then --list files.'):
			self.assertEqual(self.hook(brief), 2)
			self.assertEqual(self.hook(brief + "\nSTOP AFTER:   \n"), 2)
			self.assertEqual(self.hook(brief + "\nSTOP AFTER: targeted checks and report."), 0)
		self.assertEqual(self.hook("Run `master.py rules --kind story` first."), 0)
		for bad in ("Do the job.", "Follow the rules --kind code", "Run `master.py rules --list`", "Run `master.py rules --kind code --list`", "Run `master.py rules --kind`"):
			self.assertEqual(self.hook(bad), 2, bad)

	def test_hook_stop_after_config(self):
		"""Only an explicit false disables the STOP AFTER check; rules are still required."""
		brief = "Run `master.py rules --kind code,test` first."
		for settings in ({}, {"require_stop_after": True}, None, {"require_stop_after": None}):
			self.config(brief_hook=settings)
			self.assertEqual(self.hook(brief), 2, settings)
		self.config(brief_hook={"require_stop_after": False})
		self.assertEqual(self.hook(brief), 0)
		self.assertEqual(self.hook("Read docs/hard-rules.md first (whole)."), 0)
		self.assertEqual(self.hook("Do the job."), 2)


if __name__ == "__main__":
	unittest.main()

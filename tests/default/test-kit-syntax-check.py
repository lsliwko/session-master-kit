"""The syntax check of an edited .py or .json file in the after-tool hooks post-hook and context-cap."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
BROKEN = "def f(:\n\tpass\n"


class SyntaxCheck(unittest.TestCase):
	"""Run the real hook scripts on a throwaway project."""

	@classmethod
	def setUpClass(cls):
		"""One project with its own copy of the kit and its own home folder for all tests."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		cls.top = Path(os.path.realpath(tmp.name)) / "project"
		shutil.copytree(KIT, cls.top / "session-master-kit", ignore=shutil.ignore_patterns("__pycache__"))
		home = Path(tmp.name) / "home"
		home.mkdir()
		drop = ("SESSION_MASTER_", "SMK_", "CLAUDE", "CODEX", "GEMINI", "CONTEXT_CAP")
		cls.base = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
		cls.base.update(HOME=str(home), USERPROFILE=str(home), CLAUDE_PROJECT_DIR=str(cls.top))

	def setUp(self):
		"""Own files and own state folder per test."""
		self.project = self.top / self._testMethodName
		self.project.mkdir()
		self.env = dict(self.base, SESSION_MASTER_DIR=str(self.project / "state"))

	def put(self, name, text):
		"""Write TEXT into the project file NAME and return its path."""
		path = self.project / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
		return str(path)

	def hook(self, *paths, script="post-hook", tool="Edit", session="s1", **fields):
		"""The context that the hook adds after one TOOL call on PATHS ("" for none)."""
		event = dict(hook_event_name="PostToolUse", session_id=session, cwd=str(self.project), tool_name=tool,
		             tool_input={"file_path": paths[0]} if paths else {}, tool_response={})
		event.update(fields)
		kit = self.top / "session-master-kit"
		argv = [str(kit / "master.py"), "post-hook"] if script == "post-hook" else [str(kit / "context-cap-hook.py")]
		done = subprocess.run([sys.executable, "-I", *argv], input=json.dumps(event).encode(), env=self.env,
		                      cwd=str(self.project), capture_output=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		out = done.stdout.decode("utf-8").strip()
		return json.loads(out or "{}").get("hookSpecificOutput", {}).get("additionalContext", "")

	def test_broken_python_is_reported_by_both_hooks(self):
		"""One line with path, line number and message."""
		for n, script in enumerate(("post-hook", "context-cap")):
			path = self.put("m%d.py" % n, "x = 1\n" + BROKEN)
			context = self.hook(path, script=script)
			self.assertIn("SYNTAX ERROR in %s line 2: " % path, context, script)
			self.assertEqual(len(context.splitlines()), 1, context)

	def test_sound_files_are_silent(self):
		"""Also warnings only, a coding line, a UTF-8 mark, NaN and an empty JSON file."""
		for name, text in (("a.py", 'x = "\\d"\n'), ("b.py", "# -*- coding: latin-1 -*-\nx = '\xe9'\n".encode("latin-1")),
		                   ("c.json", '\ufeff{"a": NaN}'), ("d.json", " \n"), ("e.py", "")):
			for script in ("post-hook", "context-cap"):
				self.assertEqual(self.hook(self.put(name, text), script=script), "", name)

	def test_broken_json_is_reported(self):
		"""A trailing comma is an error in plain JSON, also when a string holds comment signs."""
		for name, text in (("a.json", '{\n"a": 1,\n}'), ("b.json", '{"url": "http://x/*",}'), ("c.json", '{"a": "\\"//",}'),
		                   ("d.json", b'{"a": "\xff"}')):
			self.assertIn("SYNTAX ERROR in ", self.hook(self.put(name, text)), name)

	def test_json_with_comments_is_not_reported(self):
		"""By suffix, by name, by folder and by a comment in the text."""
		bad = '{"a": 1,}'
		for name in ("a.jsonc", "a.json5", "tsconfig.json", "tsconfig.base.json", "jsconfig.json", "devcontainer.json",
		             ".devcontainer.json", ".vscode/settings.json"):
			self.assertEqual(self.hook(self.put(name, bad)), "", name)
		for name, text in (("line.json", '{ // why\n"a": 1}'), ("block.json", '/* why */\n{"a": 1}')):
			self.assertEqual(self.hook(self.put(name, text)), "", name)

	def test_other_tools_other_files_and_missing_files_are_silent(self):
		"""A read, a text file, a deleted file and a pipe."""
		path = self.put("a.py", BROKEN)
		self.assertEqual(self.hook(path, tool="Read"), "")
		self.assertEqual(self.hook(self.put("a.txt", BROKEN)), "")
		self.assertEqual(self.hook(str(self.project / "gone.py")), "")
		if hasattr(os, "mkfifo"):
			os.mkfifo(self.project / "pipe.py")
			self.assertEqual(self.hook(str(self.project / "pipe.py")), "")

	def test_size_limit_of_one_call(self):
		"""Exactly the limit is checked, one byte more is not; several files share the limit."""
		limit = 1 << 20
		full = BROKEN + "#" * (limit - len(BROKEN))
		self.assertIn("SYNTAX ERROR", self.hook(self.put("a.py", full)))
		self.assertNotIn("SYNTAX ERROR", self.hook(self.put("b.py", full + "#")))
		self.put("c.py", BROKEN + "#" * (limit // 2))
		self.put("d.py", BROKEN + "#" * (limit // 2))
		context = self.hook(tool="apply_patch", tool_input={"patch": "*** Update File: c.py\n*** Update File: d.py\n"})
		self.assertIn("SYNTAX ERROR in %s" % (self.project / "c.py"), context)
		self.assertNotIn("SYNTAX ERROR in %s" % (self.project / "d.py"), context)

	def test_files_over_the_limit_are_named_in_one_line(self):
		"""Too large files are skipped by their size, a small one after them is still checked."""
		for name in ("a.py", "b.py"):
			self.put(name, "#" * ((1 << 20) + 1))
		self.put("c.py", BROKEN)
		patch = {"patch": "*** Update File: a.py\n*** Update File: b.py\n*** Update File: c.py\n"}
		context = self.hook(tool="apply_patch", tool_input=patch)
		self.assertEqual(len(context.splitlines()), 2, context)
		self.assertRegex(context, r"SYNTAX CHECK skipped \(at most 1 MiB per call\): .*a\.py, .*b\.py")
		self.assertIn("c.py line 1", context)
		self.assertEqual(self.hook(tool="apply_patch", script="context-cap", tool_input=patch), "")

	def test_compiler_errors_are_reported_without_traces(self):
		"""'return' outside a function passes the parser alone; nothing is run, no bytecode file is written."""
		marker = self.project / "ran"
		path = self.put("a.py", "open(%r, 'w')\nreturn 3\n" % str(marker))
		self.assertIn("SYNTAX ERROR in %s line 2: 'return' outside function" % path, self.hook(path))
		self.assertFalse(marker.exists())
		self.assertEqual(list(self.project.rglob("*.pyc")), [])

	@unittest.skipUnless(hasattr(os, "symlink") and os.name != "nt", "needs links")
	def test_only_files_of_the_project_are_read(self):
		"""A file outside, also through a link inside the project, is not read."""
		outside = self.top.parent / "outside.py"
		outside.write_text(BROKEN, encoding="utf-8")
		os.symlink(outside, self.project / "link.py")
		os.symlink(self.top.parent, self.project / "folder")
		for path in (str(self.project / "link.py"), str(outside), str(self.project / "folder" / "outside.py")):
			for script in ("post-hook", "context-cap"):
				self.assertEqual(self.hook(path, script=script), "", (path, script))
		os.symlink(self.put("inside.py", BROKEN), self.project / "near.py")
		self.assertIn("inside.py line 1", self.hook(str(self.project / "near.py")), "a link that stays inside")

	def test_the_agents_own_work_folder_and_copy_are_read(self):
		"""Outside the project: the folders of the own job, not those of another job."""
		state = self.top.parent / ("state-" + self._testMethodName)
		self.env.update(SESSION_MASTER_DIR=str(state), SMK_AGENT_JOB="job")
		for folder, job, seen in (("agents", "job", True), ("copies", "job", True), ("agents", "other", False)):
			path = state / folder / job / "a.py"
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(BROKEN, encoding="utf-8")
			for script in ("post-hook", "context-cap"):
				found = "SYNTAX ERROR" in self.hook(str(path), script=script, session=folder + job + script)
				self.assertEqual(found, seen, (folder, job, script))

	@unittest.skipUnless(hasattr(os, "mkfifo"), "needs pipes")
	def test_the_opened_file_is_checked(self):
		"""A pipe that took the place of the file after the name check neither blocks nor is read."""
		os.mkfifo(self.project / "p.py")
		code = ("import sys\nsys.path.insert(0, sys.argv[1])\nfrom smk.hooks import syntax_check\n"
		        "try:\n\tsyntax_check._read(sys.argv[2], 10)\nexcept OSError as ex:\n\tprint(ex)\n")
		done = subprocess.run([sys.executable, "-I", "-c", code, str(KIT), str(self.project / "p.py")], capture_output=True, timeout=150)
		self.assertIn(b"not a regular file", done.stdout, done.stderr)

	def test_patch_paths_start_at_the_project(self):
		"""A relative working folder starts at the host's folder; without one at the project, not at the folder of the hook process."""
		self.put("sub/a.py", BROKEN)
		for n, script in enumerate(("post-hook", "context-cap") * 2):
			event = {} if n < 2 else {"cwd": ""}
			patch = {"patch": "*** Update File: a.py\n", "workdir": "sub" if n < 2 else self._testMethodName + "/sub"}
			self.assertIn("SYNTAX ERROR", self.hook(tool="apply_patch", script=script, session="s%d" % n, tool_input=patch, **event), (n, script))

	def test_a_moved_file_is_checked_at_its_new_place(self):
		"""Only the new place of a move, also when the old name still exists; a deleted file is not checked."""
		for name in ("old.py", "new.py", "gone.py"):
			self.put(name, BROKEN)
		context = self.hook(tool="apply_patch", tool_input={
			"patch": "*** Update File: old.py\n*** Move to: new.py\n*** Delete File: gone.py\n"})
		self.assertEqual(len(context.splitlines()), 1, context)
		self.assertIn("new.py", context)

	def test_one_report_per_fault(self):
		"""Two spellings are one file; a new time within the same second or another error with the old time is a new fault."""
		path = self.put("a.py", BROKEN)
		second = 10 ** 18
		os.utime(path, ns=(second + 1, second + 1000))
		self.assertIn("SYNTAX ERROR", self.hook(path))
		self.assertEqual(self.hook(os.path.join(str(self.project), ".", "a.py")), "")
		os.utime(path, ns=(second + 1, second + 2000))
		self.assertIn("SYNTAX ERROR", self.hook(path), "same second")
		self.put("a.py", "x=1234\nreturn\n")	# the same size as before
		os.utime(path, ns=(second + 1, second + 2000))
		self.assertIn("outside function", self.hook(path), "same time")

	def test_without_a_session_one_call_reports_once(self):
		"""The second hook of the same call is silent."""
		path = self.put("a.py", BROKEN)
		self.assertIn("SYNTAX ERROR", self.hook(path, session="", tool_use_id="t1"))
		self.assertEqual(self.hook(path, session="", tool_use_id="t1", script="context-cap"), "")

	def test_the_context_limit_keeps_the_syntax_notice(self):
		"""Both texts come in one reply when the context limit speaks at the same edit."""
		transcript = self.project / "subagents" / "agent-a.jsonl"
		transcript.parent.mkdir()
		transcript.write_text(json.dumps({"type": "assistant", "isSidechain": True, "message": {
			"role": "assistant", "model": "claude-sonnet-5", "usage": {"input_tokens": 900000, "output_tokens": 1}}}) + "\n", encoding="utf-8")
		context = self.hook(self.put("a.py", BROKEN), script="context-cap", transcript_path=str(transcript))
		self.assertIn("SYNTAX ERROR", context)
		self.assertIn("CONTEXT CAP", context)

	def test_patch_reports_every_broken_file(self):
		"""A patch over several files gets one line per broken file."""
		for name in ("a.py", "b.py"):
			self.put(name, BROKEN)
		self.put("c.py", "x = 1\n")
		context = self.hook(tool="apply_patch", tool_input={"patch": "*** Update File: a.py\n*** Add File: b.py\n*** Update File: c.py\n"})
		self.assertEqual(len(context.splitlines()), 2, context)

	def test_both_hooks_report_one_fault_once(self):
		"""The second hook of the same call is silent; a new write or another session is reported again."""
		path = self.put("a.py", BROKEN)
		self.assertIn("SYNTAX ERROR", self.hook(path))
		self.assertEqual(self.hook(path, script="context-cap"), "")
		self.assertIn("SYNTAX ERROR", self.hook(path, session="s2"))
		os.utime(path, ns=(10 ** 18, 10 ** 18))
		self.assertIn("SYNTAX ERROR", self.hook(path, script="context-cap"))

	def test_templates_run_an_after_tool_hook_on_edits(self):
		"""Every hooks template has post-hook for its edit tool."""
		for host, tools in (("claude", ("Edit", "Write", "MultiEdit")), ("claude.windows", ("Edit", "Write", "MultiEdit")),
		                    ("codex", ("apply_patch",)), ("antigravity", ("edit_file", "write_file"))):
			data = json.loads((KIT / "templates" / ("hooks.%s.example.json" % host)).read_text(encoding="utf-8"))
			events = data.get("hooks") or data.get("session-master")
			matchers = [g.get("matcher") or "" for g in events["PostToolUse"] if any("post-hook" in h["command"] for h in g["hooks"])]
			for tool in tools:
				self.assertTrue(any(re.search(m, tool) for m in matchers), (host, tool, matchers))


if __name__ == "__main__":
	unittest.main()

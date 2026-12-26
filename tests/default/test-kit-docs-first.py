"""The rule "agents read the docs first" (setting `docs_first`): a sub-agent's first change of a code file is refused until it has searched
or opened a document. The real hook of a copy of the kit in a temporary project."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

FILES = ("src/a.py", "docs/notes.md", "docs/hard-rules.md", "docs/rules/shared.md", "docs/agent-status/job.md", "README.md")


class DocsFirst(unittest.TestCase):
	"""One project with docs/ and the setting on."""

	@classmethod
	def setUpClass(cls):
		"""The project and its copy of the kit, made once."""
		cls.project = tkit.temp_project()
		cls.root = Path(cls.project.proj).resolve()
		cls.kit = cls.root / "session-master-kit"
		tkit.copy_kit(str(cls.kit))
		for name in FILES:
			(cls.root / name).parent.mkdir(parents=True, exist_ok=True)
			(cls.root / name).write_text(name, encoding="utf-8")
		cls.configure(docs_first=True)

	@classmethod
	def configure(cls, **config):
		"""Write the settings of the project."""
		(cls.kit / "session-master-config.json").write_text(json.dumps(dict(config, write_folders=["*"])), encoding="utf-8")

	def setUp(self):
		"""A session of its own for every test, so that no note of another test counts."""
		self.sid = self.id().rsplit(".", 1)[-1]

	def call(self, tool, inputs, agent="a1", env=None, sid=None, script="master.py", **extra):
		"""The refusal of the hook for the call, "" when it passes. AGENT: id of a native sub-agent, "" = the session itself."""
		data = dict(hook_event_name="PreToolUse", tool_name=tool, tool_input=inputs, cwd=str(self.root), session_id=sid or self.sid,
		            **({"agent_id": agent} if agent else {}), **extra)
		args = [str(self.kit / script)] + (["hook"] if script == "master.py" else [])
		rc, out, err = tkit.run_script(args[0], *args[1:], stdin=json.dumps(data), env=dict(self.project.env, **(env or {})), cwd=str(self.root))
		text = out + err
		return text if "BLOCKED" in text or rc == 2 else ""

	def write(self, path="src/a.py", **kw):
		"""An edit-tool write of PATH."""
		return self.call("Write", {"file_path": str(self.root / path), "content": "x"}, **kw)

	def shell(self, command, **kw):
		"""A shell call."""
		return self.call("Bash", {"command": command}, **kw)

	def test_refused_without_a_search(self):
		"""The planted breach: one line that names the rule and the search."""
		refused = self.write()
		self.assertIn("agents read the docs", refused)
		self.assertIn("doc-search.py q", refused)
		self.assertIn("doc-search.py index", refused)	# a new project has no index yet
		self.assertEqual(len(refused.strip().splitlines()), 1, refused)

	def test_shell_writes_are_refused(self):
		"""A redirect, sed -i, cp, a here-document and a patch of Codex."""
		for command in ("echo x > src/a.py", "sed -i s/a/b/ src/a.py", "cp README.md src/b.py", "cat <<'E' > src/c.sh\nls\nE",
		                "cd src && echo x >> a.py"):
			self.assertIn("agents read the docs", self.shell(command), command)
		patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-a\n+b\n*** End Patch"
		self.assertIn("agents read the docs", self.call("apply_patch", {"command": patch}, script="codex-patch-hook.py"))

	def test_a_search_frees(self):
		"""Both tools, also a search that would find nothing; then every later write passes."""
		for i, command in enumerate(('python3 -I session-master-kit/doc-search.py q "zzz nothing"', "python3 -I session-master-kit/code-search.py def x",
		                             "cd src && python3 -I ../session-master-kit/code-search.py --project home callers x | head")):
			sid = "s%d" % i
			self.assertEqual(self.shell(command, sid=sid), "", command)
			self.assertEqual(self.write(sid=sid), "", command)
			self.assertEqual(self.shell("echo x > src/a.py", sid=sid), "", command)

	def test_no_search(self):
		"""An index run, help, a mention and reads of the rules or a status file do not count."""
		for command in ("python3 -I session-master-kit/doc-search.py index", "python3 -I session-master-kit/code-search.py def --help",
		                "echo 'doc-search.py q x'", "cat docs/hard-rules.md docs/rules/shared.md docs/agent-status/job.md", "cat src/a.py",
		                "ls docs", "cat docs/missing.md"):
			self.assertEqual(self.shell(command), "", command)
		self.assertIn("BLOCKED", self.write())

	def test_a_refused_call_counts_for_nothing(self):
		"""A search in the same command as the first write."""
		self.assertIn("BLOCKED", self.shell("python3 -I session-master-kit/doc-search.py q x && echo x > src/a.py"))
		self.assertIn("BLOCKED", self.write())

	def test_a_shell_read_of_a_document_frees(self):
		"""cat, sed, rg on docs/."""
		for i, command in enumerate(("cat docs/notes.md", "sed -n 1,5p docs/notes.md", "rg word docs/", "cd docs && head notes.md")):
			sid = "r%d" % i
			self.assertEqual(self.shell(command, sid=sid), "", command)
			self.assertEqual(self.write(sid=sid), "", command)

	def transcript(self, name, *uses):
		"""A transcript file with the tool calls USES = (tool, path below the project)."""
		path = self.root / ".smk" / "tmp" / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text("".join(json.dumps({"message": {"content": [{"type": "tool_use", "name": tool, "input": {"file_path": str(self.root / f)}}]}}) + "\n"
		                        for tool, f in uses), encoding="utf-8")
		return str(path)

	def test_a_read_tool_call_frees(self):
		"""Seen in the agent's own transcript: a started agent's, and a native sub-agent's below the session's."""
		own = self.transcript(self.sid + ".jsonl", ("Read", "docs/notes.md"))
		self.assertEqual(self.write(agent="", env={"SMK_AGENT_JOB": "job"}, transcript_path=own), "")
		main = self.transcript("m.jsonl")
		self.transcript("m/subagents/agent-a2.jsonl", ("Read", "docs/notes.md"))
		self.assertEqual(self.write(agent="a2", transcript_path=main, sid="native"), "")

	def test_reads_of_others_and_of_rules_do_not_free(self):
		"""The session's own reads do not free its sub-agent; a read of the hard rules frees nobody."""
		main = self.transcript("m2.jsonl", ("Read", "docs/notes.md"))
		self.assertIn("BLOCKED", self.write(agent="a3", transcript_path=main))
		rules = self.transcript("r.jsonl", ("Read", "docs/hard-rules.md"), ("Read", "src/a.py"))
		self.assertIn("BLOCKED", self.write(agent="", env={"SMK_AGENT_JOB": "job"}, transcript_path=rules))

	def test_agents_are_counted_on_their_own(self):
		"""Two agents at once, of one session and of two."""
		self.shell("cat docs/notes.md", agent="a1")
		self.assertEqual(self.write(agent="a1"), "")
		self.assertIn("BLOCKED", self.write(agent="a2"))
		self.assertIn("BLOCKED", self.write(sid=self.sid + "-other"))

	def test_never_refused(self):
		"""The session itself, documents, briefs, status files, tests, reads, places outside the project."""
		self.assertEqual(self.write(agent=""), "")
		self.assertEqual(self.shell("echo x > src/a.py", agent=""), "")
		for path in ("docs/notes.md", "docs/agent-status/job.md", "docs/tool.py", "tools/agents/briefs/job.sh", ".smk/tmp/x.py", "notes.txt"):
			self.assertEqual(self.write(path), "", path)
		with tempfile.TemporaryDirectory() as outside:
			for command in ("cat src/a.py", "python3 -I tests/test.py > run.log", "git log --oneline", "echo x > %s/x.py" % outside):
				self.assertEqual(self.shell(command), "", command)

	def test_the_own_work_folder_is_free(self):
		"""A code file in the work folder of the agent's job, also inside the project."""
		env = {"SMK_AGENT_JOB": "job", "SMK_AGENT_WORK": str(self.root / "work" / "job")}
		(self.root / "work" / "job").mkdir(parents=True, exist_ok=True)
		self.assertEqual(self.write("work/job/copy.py", agent="", env=env), "")
		self.assertIn("BLOCKED", self.write("src/a.py", agent="", env=env))

	def test_off_and_without_docs(self):
		"""The setting is off by default; a project without docs/ is not checked."""
		self.addCleanup(self.configure, docs_first=True)
		self.configure()
		self.assertEqual(self.write(), "")
		self.configure(docs_first=True)
		os.rename(self.root / "docs", self.root / "docs.gone")
		self.addCleanup(os.rename, self.root / "docs.gone", self.root / "docs")
		self.assertEqual(self.write(), "")

	def test_a_marker_that_cannot_be_saved_lets_the_call_go_on(self):
		"""A dangling marker link and a folder without search permission: no dead end, a logged line, no write through the link."""
		if os.name == "nt":
			self.skipTest("POSIX modes and links")
		self.assertIn("BLOCKED", self.write())	# makes the folder
		sid = self.sid + "-link"
		folder = Path(self.project.state) / "docs-first"
		target = self.root / "link-target"
		marker = folder / hashlib.sha1(("%s#a1" % sid).encode()).hexdigest()[:24]
		marker.symlink_to(target)
		self.assertEqual(self.shell("cat docs/notes.md", sid=sid), "")
		self.assertFalse(target.exists())
		self.assertEqual(self.write(sid=sid), "")
		self.assertIn("docs_first", (folder.parent / "hook-errors.log").read_text())
		if os.geteuid() == 0:
			return	# root passes the permission check: the folder case cannot be set up
		os.chmod(folder, 0o200)
		self.addCleanup(os.chmod, folder, 0o755)
		self.assertEqual(self.write(sid=self.sid + "-mode"), "")

	def test_a_pattern_is_no_document(self):
		"""Only a file operand counts, not the pattern or script of rg, grep, sed, awk, nor the value of an option."""
		for command in ('rg "docs/notes.md" README.md', "grep docs/notes.md README.md", "grep -n -e docs/notes.md README.md",
		                "sed -n docs/notes.md README.md", "awk docs/notes.md README.md", "rg -g docs/notes.md word README.md",
		                "grep -A 2 docs/notes.md README.md", "rg docs/", "nl -s docs/notes.md README.md", "grep --file docs/x README.md"):
			self.assertEqual(self.shell(command), "", command)
			self.assertIn("BLOCKED", self.write(), command)
		for i, command in enumerate(("grep -rn word docs/", "grep -e word docs/notes.md", "rg -n -C3 word docs/notes.md", "awk '{print}' docs/notes.md",
		                             "cat -n docs/notes.md", "head -n 5 docs/notes.md", "grep -A 2 word docs/notes.md", "wc -l < docs/notes.md; cat < docs/notes.md")):
			sid = "p%d" % i
			self.assertEqual(self.shell(command, sid=sid), "", command)
			self.assertEqual(self.write(sid=sid), "", command)

	def test_the_refusal_commands_are_complete(self):
		"""Each command can be pasted; index comes first while there is no index."""
		refused = self.write()
		commands = ["python3 -I session-master-kit/%s" % c for c in
		            ("doc-search.py index", "code-search.py index", 'doc-search.py q', 'code-search.py q')]
		refused = json.loads(refused.strip())["hookSpecificOutput"]["permissionDecisionReason"] if refused.startswith("{") else refused
		at = [refused.find(c) for c in commands]
		self.assertEqual(at, sorted(at), refused)
		self.assertNotIn(-1, at, refused)
		for script in ("doc-search.py", "code-search.py"):
			rc, out, err = tkit.run_script(self.kit / script, "index", env=self.project.env, cwd=str(self.root))
			self.assertEqual(rc, 0, out + err)
		self.assertNotIn(".py index", self.write())

	def test_a_record_that_cannot_be_read_lets_the_call_go_on(self):
		"""A transcript that is a folder: the check does not run (INSTRUCTIONS.md)."""
		folder = self.root / ".smk" / "tmp" / "dir.jsonl"
		folder.mkdir(parents=True, exist_ok=True)
		self.assertEqual(self.write(agent="", env={"SMK_AGENT_JOB": "job"}, transcript_path=str(folder)), "")


if __name__ == "__main__":
	unittest.main()

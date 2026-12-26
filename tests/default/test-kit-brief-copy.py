#!/usr/bin/env python3
"""Brief copy creation, handoff and preflight in temporary projects."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


class BriefCopy(unittest.TestCase):
	"""Check brief copy creation, reuse, preflight and registration in an isolated project."""
	@classmethod
	def setUpClass(cls):
		"""Copy the kit into a temporary project for CLI tests."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		cls.project = Path(tmp.name).resolve() / "project"
		cls.kit = cls.project / "session-master-kit"
		tkit.copy_kit(cls.kit, KIT, skip=(".state", "briefs", "__pycache__", "session-master*.json", ))

	def setUp(self):
		"""Create isolated state and source folders and arrange cleanup of generated files."""
		tmp = tempfile.TemporaryDirectory(dir=self.project.parent)
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.state = self.root / "state"
		self.work = self.root / "work folders"
		self.source = self.root / "source files"
		self.addCleanup((self.kit / "session-master-config.json").unlink, missing_ok=True)
		self.addCleanup(shutil.rmtree, self.kit / "briefs", ignore_errors=True)
		self.addCleanup(shutil.rmtree, self.project / "docs", ignore_errors=True)
		self.addCleanup((self.project / "project.txt").unlink, missing_ok=True)
		self.source.mkdir()
		(self.source / "code.txt").write_bytes(b"old\r\n")
		self.env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.project), SESSION_MASTER_DIR=str(self.state),
		                SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_RAG_DIR=str(self.root / "rag"),
		                MASTER_TASKS_FILE=str(self.root / "tasks.md"), MASTER_LEDGER_FILE=str(self.state / "ledger.jsonl"),
		                MASTER_QUESTIONS_FILE=str(self.root / "questions.md"), SESSION_MASTER_KIT_LEDGER_OK="1",
		                MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
		self.module = None

	def config(self, **config):
		"""Write the kit configuration with a default work folder root."""
		config.setdefault("tooling", {"agent_cache_dir": str(self.work)})
		(self.kit / "session-master-config.json").write_text(json.dumps(config), encoding="utf-8")

	def master(self, *args, expected=0):
		"""Invoke the fixture CLI, assert its exit status and capture both output streams."""
		stdout, stderr = io.StringIO(), io.StringIO()
		path = self.kit / "master.py"
		with patch.dict(os.environ, self.env), patch.object(sys, "argv", [str(path), *map(str, args)]), redirect_stdout(stdout), redirect_stderr(stderr):
			if self.module is None:
				self.addCleanup(sys.modules.pop, "brief_copy_master", None)
				self.module = tkit.load_path("brief_copy_master", path, register=True)
			code = 0
			try:
				self.module.main()
			except SystemExit as ex:
				if isinstance(ex.code, str):
					print(ex.code, file=sys.stderr)
					code = 1
				else:
					code = ex.code or 0
		result = SimpleNamespace(returncode=code, stdout=stdout.getvalue(), stderr=stderr.getvalue())
		self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
		return result

	def records(self, file="copies.json"):
		"""Read a JSON state file if it exists."""
		path = self.state / file
		return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

	def test_explicit_source_and_reuse(self):
		"""Check that an explicit source excludes repository metadata and that reuse preserves edits and rejects a replaced copy."""
		self.config(copies={"source": "unused"})
		work = self.root / "custom work"
		copy = work / "copy"
		(self.source / ".git").mkdir()
		(self.source / ".git" / "config").touch()
		target = self.root / "brief.md"
		self.master("brief", "fix", "--copy", self.source, "--work-dir", work, "--write", target)
		self.assertEqual((copy / "code.txt").read_bytes(), b"old\r\n")
		self.assertFalse((copy / ".git").exists())
		brief = target.read_text(encoding="utf-8")
		for item in (f"COPY: {copy}", f"COPY SOURCE: {self.source}", "Git is read-only", "master.py merge-copies t1-fix",
		             "SEARCH THE COPY: SESSION_MASTER_SEARCH_COPY=" + shlex.quote(str(copy))):
			self.assertIn(item, brief)
		registry = self.records()
		(copy / "code.txt").write_bytes(b"agent edit\r\n")
		self.master("brief", "fix", "--copy", self.source)
		self.assertEqual((copy / "code.txt").read_bytes(), b"agent edit\r\n")
		self.assertEqual(self.records(), registry)
		self.assertIn(str(copy), (self.kit / "briefs" / "t1-fix.md").read_text(encoding="utf-8"))
		self.assertEqual(self.records("procs.json")[0]["work_dir"], str(work))
		copy.rename(work / "saved-copy")
		copy.touch()
		result = self.master("brief", "fix", "--copy", self.source, expected=1)
		self.assertIn("is not the registered copy", result.stderr)
		self.assertEqual(self.records(), registry)

	def test_default_none_and_project_fallback(self):
		"""Check that plain briefs skip copying and a bare copy option uses the project root."""
		self.config(tooling={}, copies={"ignore": ["session-master-kit"]})
		self.master("brief", "plain", "--no-register")
		self.assertIsNone(self.records())
		(self.project / "project.txt").touch()
		self.master("brief", "isolated", "--no-register", "--copy")
		entry = self.records()["isolated"]
		self.assertEqual(Path(entry["source"]), self.project)
		self.assertEqual(Path(entry["path"]), self.state / "agents" / "isolated" / "copy")
		self.assertTrue((Path(entry["path"]) / "project.txt").is_file())

	def test_prewarm(self):
		"""Prepare two isolated copies, then reuse one in a brief without losing edits."""
		self.config(copies={"source": str(self.source)})
		self.master("t-add", "--title", "First", "text")
		self.master("t-add", "--title", "Second", "text")
		ledger = (self.state / "ledger.jsonl").read_bytes()
		self.master("copy-prewarm", "t1-first", "t2-second")
		self.assertEqual((self.state / "ledger.jsonl").read_bytes(), ledger)
		self.assertIsNone(self.records("procs.json"))
		registry = self.records()
		first, second = (Path(registry[j]["path"]) for j in ("t1-first", "t2-second"))
		(first / "code.txt").write_bytes(b"changed\r\n")
		self.assertEqual((second / "code.txt").read_bytes(), b"old\r\n")
		self.master("copy-prewarm", "t1-first", "t2-second")
		self.master("brief", "first", "--task", "1", "--copy", "--out", self.root / "first.md")
		self.assertEqual((first / "code.txt").read_bytes(), b"changed\r\n")
		self.assertIn(f"COPY: {first}", (self.root / "first.md").read_text(encoding="utf-8"))
		self.assertEqual(self.records(), registry)
		self.master("copy-prewarm", "unused", "../bad", expected=2)
		self.assertEqual(self.records(), registry)

	def test_release_check(self):
		"""Release checks use local metadata and a simulated read-only Git command."""
		self.config()
		self.master("version")
		root = self.root / "release"
		(root / "session-master-kit").mkdir(parents=True)
		for path in ("VERSION", "session-master-kit/VERSION"):
			(root / path).write_text("2.3.4\n", encoding="utf-8")
		(root / "README.md").write_text("**Version 2.3.4**\n", encoding="utf-8")
		(root / "CHANGELOG.md").write_text("## Unreleased\n\n## 2.3.4 - 2026-01-01\n", encoding="utf-8")
		(root / "notes.txt").write_text("Private fixture phrase\n", encoding="utf-8")
		clean = SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
		listing = SimpleNamespace(returncode=0, stdout=b"notes.txt\0", stderr=b"")
		with patch("subprocess.run", side_effect=[clean, clean, listing]) as git:
			result = self.master("release-check", root, "--forbid", "unrelated")
			self.assertIn("PASS forbidden terms", result.stdout)
			self.assertEqual(git.call_count, 3)
			self.assertEqual(git.call_args_list[0].args[0][:7], ["git", "-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit", "diff", "--check"])
			self.assertEqual(git.call_args_list[1].args[0][-1], "--cached")
		with patch("subprocess.run", side_effect=[clean, clean, listing]):
			result = self.master("release-check", root, "--forbid", "private FIXTURE", expected=1)
			self.assertIn("notes.txt:1", result.stdout)
		(root / "session-master-kit/VERSION").write_text("2.3.3\n", encoding="utf-8")
		(root / "README.md").write_text("**Version 2.3.3**\n", encoding="utf-8")
		(root / "CHANGELOG.md").write_text("## 2.3.3 - 2026-01-01\n", encoding="utf-8")
		dirty = SimpleNamespace(returncode=2, stdout=b"trailing whitespace\n", stderr=b"")
		with patch("subprocess.run", side_effect=[dirty, clean]):
			result = self.master("release-check", root, expected=1)
			for label in ("VERSION matches", "README.md version", "CHANGELOG.md heading", "git diff --check"):
				self.assertIn("FAIL " + label, result.stdout)
		with patch("subprocess.run", side_effect=FileNotFoundError):
			result = self.master("release-check", root, expected=1)
			self.assertIn("SKIP Git checks", result.stdout)

	def test_auto_by_task_category_and_no_copy_override(self):
		"""Check that the configured task category triggers copying and the no-copy option overrides it."""
		self.config(brief={"auto_copy_kinds": ["code"]}, copies={"source": str(self.source)})
		self.master("t-add", "--title", "Fix the parser", "--category", "code", "Fix parsing.")
		self.master("brief", "auto", "--task", "1")
		self.master("brief", "skip", "--kind", "code", "--no-copy")
		self.master("brief", "docs", "--kind", "docs", "--no-register")
		self.assertEqual(set(self.records()), {"t1-auto"})
		self.assertEqual(self.records()["t1-auto"]["source"], str(self.source))
		self.assertIn("Fix the parser", (self.root / "tasks.md").read_text(encoding="utf-8"))

	def test_size_guard_counts_only_copied_bytes_and_allows_explicit_retry(self):
		"""Check that the size limit ignores excluded files, preserves state on refusal and permits explicit retry."""
		self.config(brief={"auto_copy_kinds": ["code"], "auto_copy_max_bytes": 5},
		            copies={"source": str(self.source), "ignore": ["large.tmp"]})
		(self.source / "large.tmp").write_bytes(b"x" * 50)
		self.master("brief", "fits", "--kind", "code")
		copy = Path(self.records()["t1-fits"]["path"])
		self.assertFalse((copy / "large.tmp").exists())
		(self.source / "one-more").write_bytes(b"x")
		ledger = (self.state / "ledger.jsonl").read_bytes()
		result = self.master("brief", "big", "--kind", "code", expected=1)
		self.assertIn("automatic copy exceeds 5 bytes", result.stderr)
		self.assertIn("master.py brief big --kind code --copy", result.stderr)
		self.assertEqual((self.state / "ledger.jsonl").read_bytes(), ledger)
		self.assertEqual(set(self.records()), {"t1-fits"})
		self.assertEqual([row["agent"] for row in self.records("procs.json")], ["t1-fits"])
		self.master("brief", "big", "--kind", "code", "--copy")
		self.assertTrue((Path(self.records()["t2-big"]["path"]) / "one-more").is_file())

	def test_continue_reuses_copy_and_work_folder(self):
		"""Check that a continuation preserves the existing copy, its edits and its work folder."""
		self.config(copies={"source": str(self.source)})
		self.master("brief", "handoff", "--copy")
		registry = self.records()
		copy = Path(registry["t1-handoff"]["path"])
		(copy / "code.txt").write_bytes(b"pending changes\r\n")
		status = self.project / self.records("procs.json")[0]["status"]
		status.parent.mkdir(parents=True, exist_ok=True)
		status.write_text("STATUS: HANDOFF\n", encoding="utf-8")
		target = self.root / "successor.md"
		self.master("brief", "t1-handoff", "--continue", "--write", target)
		self.assertEqual(self.records(), registry)
		self.assertEqual((copy / "code.txt").read_bytes(), b"pending changes\r\n")
		self.assertIn(f"COPY: {copy}", target.read_text(encoding="utf-8"))
		self.assertEqual(self.records("procs.json")[0]["work_dir"], str(copy.parent))

	def test_collect_final_status(self):
		"""Copy one finished report, keeping unrelated files out and existing reports safe."""
		self.config(copies={"source": str(self.source)})
		self.master("brief", "collect", "--copy")
		job = "t1-collect"
		copy = Path(self.records()[job]["path"])
		report = Path(self.records("procs.json")[0]["status"])
		self.assertEqual(report.parent, copy / "docs/agent-status")
		target = self.project / report.relative_to(copy)
		report.parent.mkdir(parents=True, exist_ok=True)
		report.with_name("other.md").write_bytes(b"STATUS: DONE\n")
		report.write_bytes(b"STATUS: HANDOFF\n")
		self.master("merge-copies", job, "--no-test")
		self.assertFalse(target.exists())
		report.write_bytes(b"details\r\nSTATUS: DONE\r\n")
		self.master("merge-copies", job, "--dry-run")
		self.assertFalse(target.exists())
		self.master("agent-done", job)
		self.assertEqual(target.read_bytes(), report.read_bytes())
		self.assertFalse(target.with_name("other.md").exists())
		target.write_bytes(b"keep me")
		self.master("agent-done", job)
		self.assertEqual(target.read_bytes(), b"keep me")
		self.master("merge-copies", job, "--no-test", expected=1)
		self.assertEqual(target.read_bytes(), b"keep me")
		self.master("merge-copies", job, "--no-test", "--force")
		self.assertEqual(target.read_bytes(), report.read_bytes())
		target.write_bytes(b"older")
		self.master("agent-done", job, "--force")
		self.assertEqual(target.read_bytes(), report.read_bytes())

	def test_check_and_launch_warn_without_rejecting_ready_brief(self):
		"""Check that brief checks and launch warn about unsafe instructions and that launch still registers the brief."""
		target = self.root / "ready.md"
		target.write_text("Read docs/hard-rules.md first.\nStatus file: docs/agent-status/check.md\nMODEL: mid\nSTOP AFTER: targeted checks.\n"
		                  f"6. ENV: WORK DIR {self.work} (full job name; the master creates it before launch;\n"
		                  "COPY: `missing folder`\nRun `git -C \"some folder\" clone example`.\n"
		                  "```sh\ngit diff --output=out\ngit branch --show-current\n```\n"
		                  "Never run `git push`.\nRun git symbolic-ref HEAD\nRun `git commit -m 'avoid a crash'`.\n", encoding="utf-8")
		for command in ("brief-check", "brief-launch"):
			with self.subTest(command=command):
				result = self.master(command, "check", "--file", target)
				self.assertEqual(result.stderr.count("warning:"), 4, result.stderr)
				for item in ("missing folder", 'git -C "some folder" clone', "git diff --output", "git commit"):
					self.assertIn(item, result.stderr)
				if command == "brief-launch":
					self.assertEqual(json.loads(result.stdout)["tool_input"]["prompt"], target.read_text(encoding="utf-8"))
					self.assertEqual(self.records("procs.json")[0]["work_dir"], str(self.work))

	def test_failed_copy_leaves_new_job_unregistered_in_both_task_formats(self):
		"""Check that copy failures leave ledger and legacy task state unchanged and create no job registration."""
		self.config()
		target = self.root / "brief.md"
		result = self.master("brief", "broken", "--copy", self.root / "absent", "--write", target, expected=1)
		self.assertIn("is not a folder", result.stderr)
		self.assertFalse((self.state / "ledger.jsonl").exists())
		legacy = self.root / "tasks.md"
		legacy.write_bytes(b"# Tasks\n\n## Open\n\n## Done\n\n")
		destination = self.work / "t1-broken" / "copy"
		destination.mkdir(parents=True)
		result = self.master("brief", "broken", "--copy", self.source, "--write", target, expected=1)
		self.assertIn("Run the installer", result.stderr)
		self.assertFalse((self.state / "ledger.jsonl").exists())
		self.assertEqual(legacy.read_bytes(), b"# Tasks\n\n## Open\n\n## Done\n\n")
		self.master("ledger-import")
		migrated = legacy.read_bytes()
		result = self.master("brief", "broken", "--copy", self.source, "--write", target, expected=1)
		self.assertIn("is not the registered copy", result.stderr)
		self.assertEqual((self.state / "ledger.jsonl").read_bytes(), b"")
		self.assertEqual(legacy.read_bytes(), migrated)
		self.assertIsNone(self.records())
		self.assertIsNone(self.records("procs.json"))
		self.assertFalse(target.exists())


if __name__ == "__main__":
	unittest.main()

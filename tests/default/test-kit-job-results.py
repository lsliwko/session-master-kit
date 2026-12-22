"""Exercise result saves, cleanup guards, listing and retention without network or delays."""
import errno
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fixture_cli

KIT = (Path(sys.argv.pop(1)) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]) / "session-master-kit"


class JobResults(unittest.TestCase):
	"""Check result preservation, cleanup guards, listing and retention in an isolated project."""
	@classmethod
	def setUpClass(cls):
		"""Copy the kit into a temporary project and locate its CLI."""
		tmp = tempfile.TemporaryDirectory(prefix="kitresults-")
		cls.addClassCleanup(tmp.cleanup)
		cls.project = Path(tmp.name).resolve() / "project"
		local = cls.project / "session-master-kit"
		tkit.copy_kit(local, KIT, skip=(".state", "__pycache__", "plugins", "briefs", ))
		cls.master = str(local / "master.py")

	def setUp(self):
		"""Create private work, state, status and home folders and configure the fixture CLI."""
		tmp = tempfile.TemporaryDirectory(prefix="kitresults-")
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.work = self.root / "work"
		self.state = self.root / "state"
		self.status = self.project / "status"
		self.saved = self.state / "results"
		self.config_path = Path(self.master).with_name("session-master-config.json")
		for p in (self.work, self.state, self.status, self.root / "home"):
			p.mkdir(parents=True)
		self.addCleanup(shutil.rmtree, self.status)
		self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "MASTER_"))}
		self.env.update(CLAUDE_PROJECT_DIR=str(self.project), SESSION_MASTER_PROJECT_DIR=str(self.project),
		                CLAUDE_MASTER_DIR=str(self.state), SESSION_MASTER_DIR=str(self.state),
		                CLAUDE_SESSION_PID=str(os.getpid()), HOME=str(self.root / "home"), USERPROFILE=str(self.root / "home"),
		                SESSION_MASTER_NO_TASK_LOOP="1", SESSION_MASTER_KIT_LEDGER_OK="1",
		                SESSION_MASTER_PROVIDER="claude", MASTER_TASKS_FILE=str(self.root / "tasks.md"),
		                MASTER_QUESTIONS_FILE=str(self.root / "questions.md"), MASTER_LEDGER_FILE=str(self.root / "ledger.jsonl"),
		                SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_BUILD_CHECK="1")
		self.config()

	def config(self, **settings):
		"""Write result settings and fixture cleanup paths to the kit configuration."""
		self.config_path.write_text(json.dumps({"tooling": {"agent_cache_dir": str(self.work), "status_dir": str(self.status)},
		                                       "work_sweep": {"grace_hours": 0}, "results": settings}), encoding="utf-8")

	def call(self, *args, code=0, write_error=None):
		"""Run a fixture CLI command, optionally inject a write error and check its exit status."""
		def entry():
			"""Run the fixture CLI with an injected failure for staged report writes."""
			master = tkit.load_path("master", self.master, register=True)
			state_files = master.PC.state_files()
			write = state_files.write_file

			def fail(path, *params, **opts):
				"""Raise the configured error for staged report writes and delegate all other writes."""
				if "-results-" in str(path) and Path(path).name == "report.md":
					raise write_error
				return write(path, *params, **opts)

			with patch.object(state_files, "write_file", side_effect=fail):
				master.main()

		cmd = [sys.executable, "-I", self.master, *args]
		run = fixture_cli.run(cmd, cwd=self.project, env=self.env, text=True, entry=entry if write_error else None)
		self.assertEqual(run.returncode, code, run.stdout + run.stderr)
		return run.stdout + run.stderr

	def agent(self, name, files, folder=None):
		"""Register a fixture agent, populate its work folder and return that folder."""
		args = ["--work-dir", str(folder)] if folder else []
		self.call("agent-add", "--from", "fixture", name, "test job", "--status", str(self.status / f"{name}.md"), *args)
		base = folder or self.work / name
		for rel, data in files.items():
			p = base / rel
			p.parent.mkdir(parents=True, exist_ok=True)
			p.write_bytes(data)
		return base

	def close(self, job, *args, **opts):
		"""Force archival of a fixture job with the supplied options."""
		return self.call("archive", job, "--force", *args, **opts)

	def test_agent_done_saves_default_and_explicit_files_before_removal(self):
		"""Check that completion saves default and explicitly listed artifacts byte for byte before removing the work folder."""
		files = {"report.md": b"Done\r\n", "brief.md": b"Brief", "change.patch": b"patch", "second.diff": b"diff",
		         "summary.txt": b"summary", "nested/output.bin": b"\0data"}
		work = self.agent("closed-job", dict(files, RESULTS=b"nested/output.bin\nnested/output.bin\n",
		                                    **{"unlisted.bin": b"\0skip", "nested/ignored.txt": b"skip"}))
		output = self.call("agent-done", "closed-job")
		self.assertIn(f"saved 6 file(s) to {self.saved / 'closed-job'}", output)
		self.assertEqual(sum(p.is_file() for p in (self.saved / "closed-job").rglob("*") if p.name != ".smk-results"), 6)
		for name, data in files.items():
			self.assertEqual((self.saved / "closed-job" / name).read_bytes(), data)
		self.assertFalse(work.exists())

	def test_archive_uses_job_id_and_sweep_uses_same_save(self):
		"""Check that archival saves by job ID and that sweeping saves artifacts before removing work."""
		work = self.agent("archived-job", {"report.md": b"first"}, self.work / "renamed")
		self.close("archived-job")
		self.assertEqual((self.saved / "archived-job" / "report.md").read_bytes(), b"first")
		self.assertFalse(work.exists())
		work = self.agent("sweep-job", {"report.md": b"second"})
		status = self.status / "sweep-job.md"
		status.write_text("STATUS: DONE\n", encoding="utf-8")
		self.assertIn("REMOVE", self.call("sweep-work", "--dry-run"))
		self.assertFalse((self.saved / "sweep-job").exists())
		self.assertIn("saved 1 file(s)", self.call("sweep-work"))
		self.assertEqual((self.saved / "sweep-job" / "report.md").read_bytes(), b"second")
		self.assertFalse(work.exists())

	def test_save_failure_keeps_folder(self):
		"""Check that a result write failure preserves the work folder for a later successful sweep."""
		work = self.agent("full-job", {"brief.md": b"Brief", "report.md": b"result"})
		output = self.call("agent-done", "full-job", write_error=OSError(errno.ENOSPC, "fixture disk full"))
		self.assertIn("results save failed", output)
		self.assertIn("fixture disk full", output)
		self.assertEqual((work / "report.md").read_bytes(), b"result")
		self.assertFalse((self.saved / "full-job").exists())
		self.assertIn("saved 2 file(s)", self.call("sweep-work"))
		self.assertFalse(work.exists())

	def test_configured_directory_patterns_and_limits(self):
		"""Check that the configured directory, patterns and byte limits govern result saves."""
		self.config(dir="stored", patterns=["*.note"], max_file_mb=8 / 1048576, max_job_mb=12 / 1048576)
		work = self.agent("small-job", {"report.md": b"summary", "extra.note": b"note", "large.note": b"1" * 9,
		                                 "default.txt": b"skip", "binary.note": b"\0"})
		self.close("small-job")
		self.assertFalse(work.exists())
		stored = self.project / "stored" / "small-job"
		self.assertEqual({p.name for p in stored.iterdir()}, {"report.md", "extra.note", ".smk-results"})
		work = self.agent("large-file", {"report.md": b"1" * 9})
		self.assertIn("exceeds results.max_file_mb", self.close("large-file"))
		self.assertTrue(work.exists())
		work = self.agent("large-job", {"report.md": b"1" * 7, "brief.md": b"2" * 7})
		self.assertIn("exceed results.max_job_mb", self.close("large-job"))
		self.assertTrue(work.exists())

	def test_secret_paths_and_traversal_are_excluded(self):
		"""Check that result selection excludes secret names and paths outside the work folder."""
		private = (".env", "session.env", "auth.json", "auth.json.bak", "keys.txt", "private.key",
		           "tokens.json", "credentials/report.md", "id_rsa")
		outside = self.work / "outside.txt"
		outside.write_bytes(b"outside")
		files = dict.fromkeys(private, b"secret")
		files.update({"report.md": b"result", "nested/ok.txt": b"ok"})
		listed = [*private, "../outside.txt", str(outside), "nested/ok.txt"]
		work = self.agent("private-job", dict(files, RESULTS="\n".join(listed).encode("utf-8")))
		self.close("private-job")
		self.assertFalse(work.exists())
		self.assertEqual(outside.read_bytes(), b"outside")
		self.assertEqual({p.relative_to(self.saved / "private-job").as_posix() for p in
		                  (self.saved / "private-job").rglob("*") if p.is_file()},
		                 {"report.md", "nested/ok.txt", ".smk-results"})

	def test_symlink_to_file_and_directory_are_skipped(self):
		"""Check that result saves ignore links to both files and directories."""
		work = self.agent("linked-job", {"report.md": b"ok", "RESULTS": b"link.txt\nexternal/note.txt\n"})
		outside = self.root / "external"
		outside.mkdir()
		note = outside / "note.txt"
		note.write_bytes(b"external")
		try:
			(work / "link.txt").symlink_to(note)
			(work / "external").symlink_to(outside, target_is_directory=True)
		except (NotImplementedError, OSError):
			self.skipTest("fixtures cannot create symlinks on this filesystem")
		self.close("linked-job")
		self.assertEqual(note.read_bytes(), b"external")
		self.assertFalse(work.exists())
		self.assertEqual({p.name for p in (self.saved / "linked-job").iterdir()}, {"report.md", ".smk-results"})

	def test_unmerged_copy_patch_uses_base_and_excludes_secrets(self):
		"""Check that the patch uses the recorded base, includes additions and deletions, and excludes secret files."""
		work = self.agent("copy-job", {"report.md": b"report"})
		source = self.root / "source"
		source.mkdir()
		(source / "old.txt").write_bytes(b"base\r\n")
		(source / "removed.txt").write_bytes(b"gone\n")
		(source / "auth.json").write_bytes(b"old private\n")
		copy = work / "repo"
		self.call("copy", "copy-job", "--source", str(source), "--dest", str(copy))
		(source / "old.txt").write_bytes(b"new source\n")
		(copy / "old.txt").write_bytes(b"result\r\n")
		(copy / "removed.txt").unlink()
		(copy / "new file.txt").write_bytes(b"no newline")
		(copy / "auth.json").write_bytes(b"new private\n")
		output = self.close("copy-job")
		self.assertIn("copy copy-job had unmerged changes", output)
		self.assertFalse(work.exists())
		diff = (self.saved / "copy-job" / "unmerged.patch").read_bytes()
		for piece in (b"-base\r\n+result\r\n", b"+++ /dev/null\n", b"-gone\n", b"--- /dev/null\n",
		              b'+no newline\n\\ No newline at end of file\n', b'"b/new file.txt"'):
			self.assertIn(piece, diff)
		self.assertNotIn(b"new source", diff)
		self.assertNotIn(b"auth.json", diff)
		self.assertNotIn(b"private", diff)

	def test_merged_copy_needs_no_patch(self):
		"""Check that archival removes a merged copy without saving a patch."""
		work = self.agent("merged-job", {"report.md": b"report"})
		source = self.root / "source"
		source.mkdir()
		(source / "work.txt").write_bytes(b"base\n")
		copy = work / "repo"
		self.call("copy", "merged-job", "--source", str(source), "--dest", str(copy))
		(copy / "work.txt").write_bytes(b"updated\n")
		self.call("merge-copies", "merged-job", "--target", str(source), "--no-test")
		self.assertNotIn("unmerged changes", self.close("merged-job"))
		self.assertFalse(work.exists())
		self.assertFalse((self.saved / "merged-job" / "unmerged.patch").exists())

	def test_copy_that_cannot_be_patched_keeps_the_folder(self):
		"""Check that an unpatchable binary change prevents work folder removal."""
		work = self.agent("binary-job", {"report.md": b"report"})
		source = self.root / "source"
		source.mkdir()
		(source / "binary").write_bytes(b"\x00before")
		copy = work / "repo"
		self.call("copy", "binary-job", "--source", str(source), "--dest", str(copy))
		(copy / "binary").write_bytes(b"\x00after")
		self.assertIn("cannot preserve binary as a patch", self.close("binary-job"))
		self.assertEqual((copy / "binary").read_bytes(), b"\x00after")

	def test_listing_reports_dates_sizes_files_and_one_job(self):
		"""Check that results list timestamps, byte totals and file counts and can filter by job ID."""
		self.assertIn("no saved jobs", self.call("results"))
		for name, data in (("abc-job", b"123"), ("def-job", b"0123456789")):
			self.agent(name, {"report.md": data})
		self.call("archive", "abc-job", "def-job", "--force")
		rows = self.call("results")
		self.assertRegex(rows, r"abc-job \| \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \| 3 bytes \| 1 file\(s\)")
		self.assertIn("def-job", rows)
		one = self.call("results", "abc-job")
		self.assertIn("report.md", one)
		self.assertNotIn("def-job", one)
		self.assertIn("results [JOB]", self.call("help", "results"))
		self.assertIn("usage", self.call("results", "../outside", code=2))

	def test_retention_uses_keep_list_and_is_read_only_in_dry_run(self):
		"""Check that dry runs leave results intact and pruning preserves protected and unmarked folders."""
		now = time.time()
		jobs = {"expired-job": 40, "protected-job": 40, "recent-job": 5}
		for name in jobs:
			self.agent(name, {"report.md": b"report"})
		self.call("archive", *jobs, "--force")
		for name, days in jobs.items():
			when = now - days * 86400
			os.utime(self.saved / name / ".smk-results", (when, when))
		self.call("q-add", "--title", "Review protected-job", "See protected-job before removing its report.")
		unknown = self.saved / "unknown-job"
		unknown.mkdir()
		out = self.call("maintenance", "--part", "archive", "--dry-run")
		self.assertIn("would remove 1 expired job result(s)", out)
		self.assertTrue((self.saved / "expired-job").exists())
		self.assertIn("removed 1 expired job result(s)", self.call("maintenance", "--part", "archive"))
		self.assertEqual({p.name for p in self.saved.iterdir()}, {"protected-job", "recent-job", "unknown-job"})
		self.config(keep_days=2)
		self.call("maintenance", "--part", "archive")
		self.assertEqual({p.name for p in self.saved.iterdir()}, {"protected-job", "unknown-job"})


if __name__ == "__main__":
	unittest.main()

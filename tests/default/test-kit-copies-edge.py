#!/usr/bin/env python3
"""Edge cases of `copy` / `merge-copies` where data could be lost (no git): unrelated target work survives, a file edited on both
sides merges, a conflicting file (other files of the target untouched, resolution resumes), a refused merge and --dry-run (target
byte-identical), files renamed in the target (copy change on the old name stops), CRLF and lone-CR content, deleted files (text and
binary), binary files, Unicode and space paths, executable bit, a copy of a copy, an unknown job, an empty copy. Temp folders only.
Usage: python3 -I test-kit-copies-edge.py [KIT_ROOT]"""
import atexit
import hashlib, json, os, shutil, stat, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
T = tempfile.mkdtemp(prefix="kitcopyedge-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(T, "proj")
STATE = os.path.join(T, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
os.makedirs(os.path.join(PROJ, "session-master-kit"), exist_ok=True)
with open(os.path.join(PROJ, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as _f:	# copies in the state folder
	_f.write('{"copies": {"dir": "%s"}}' % os.path.join(STATE, "copies", "{job}", "repo").replace("\\", "/"))
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8")
LINES = "".join("line %d\n" % i for i in range(1, 21))


def run(*args, stdin=None):
	"""Run master.py ARGS in the temp project; return (exit code, stdout+stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(PROJ, "session-master-kit", "master.py")] + list(args), stdout=subprocess.PIPE,
	                   stderr=subprocess.STDOUT, env=ENV, cwd=PROJ, timeout=1500, input=stdin)
	return r.returncode, r.stdout.decode("utf-8", "replace")


write = tkit.write


def read(path):
	"""Return the bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


def snapshot(repo):
	"""Return {relative path: sha1} of every file under REPO."""
	out = {}
	for dp, dn, fn in os.walk(repo):
		for n in fn:
			p = os.path.join(dp, n)
			out[os.path.relpath(p, repo)] = hashlib.sha1(read(p)).hexdigest()
	return out


class Copies(unittest.TestCase):
	"""One fresh target repository per test."""

	def setUp(self):
		"""Fresh state folder and a target repo with a few files, committed."""
		shutil.rmtree(STATE, ignore_errors=True)
		os.makedirs(STATE)
		self.R = os.path.join(T, "target dir", "r")	# a space in the path on purpose
		shutil.rmtree(os.path.dirname(self.R), ignore_errors=True)
		os.makedirs(self.R)
		write(os.path.join(self.R, "a.txt"), LINES)
		write(os.path.join(self.R, "b.txt"), "b1\nb2\nb3\n")
		write(os.path.join(self.R, "c.txt"), "c\n")
		write(os.path.join(self.R, "bin.dat"), bytes(range(256)) * 8)
		write(os.path.join(self.R, "run.sh"), "#!/bin/sh\n")
		os.chmod(os.path.join(self.R, "run.sh"), 0o644)

	def copy(self, job):
		"""Create the copy JOB of the target and return its path."""
		rc, out = run("copy", job, "--source", self.R)
		self.assertEqual(rc, 0, out)
		return os.path.join(STATE, "copies", job, "repo")

	def merge(self, *jobs, extra=()):
		"""merge-copies JOBS into the target without tests."""
		return run("merge-copies", *jobs, "--target", self.R, "--no-test", *extra)

	def test_source_commit_advance(self):
		"""Copy records the full base commit; the hook warns once and merge warns even in a dry run."""
		first, second = "a" * 40, "b" * 40
		meta = Path(self.R) / ".git"
		write(meta / "HEAD", "ref: refs/heads/main\n")
		write(meta / "packed-refs", first + " refs/heads/main\n")
		copy = self.copy("worker")
		registry = json.loads(read(os.path.join(STATE, "copies.json")))
		self.assertEqual(registry["worker"]["base_commit"], first)
		self.assertFalse((Path(copy) / ".git").exists())
		write(meta / "refs/heads/main", second + "\n")
		payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {"file_path": "a.txt"}}).encode()
		rc, out = run("post-hook", stdin=payload)
		self.assertEqual(rc, 0, out)
		self.assertIn("source HEAD advanced", out)
		self.assertNotIn("source HEAD advanced", run("post-hook", stdin=payload)[1])
		rc, out = self.merge("worker", extra=("--dry-run",))
		self.assertEqual(rc, 0, out)
		self.assertIn(first[:12] + " to " + second[:12], out)
		rc, out = run("copy-refresh", "worker")
		self.assertEqual(rc, 0, out)
		self.assertEqual(json.loads(read(os.path.join(STATE, "copies.json")))["worker"]["base_commit"], second)

	def test_worktree_base_commit(self):
		"""The worktree HEAD resolves through its common packed refs without an external command."""
		commit = "c" * 64
		common = Path(T) / "metadata"
		worktree = common / "worktrees" / "test"
		write(Path(self.R) / ".git", "gitdir: " + str(worktree) + "\n")
		write(worktree / "HEAD", "ref: refs/heads/main\n")
		write(worktree / "commondir", "../..\n")
		write(common / "packed-refs", commit + " refs/heads/main\n")
		self.copy("worktree")
		self.assertEqual(json.loads(read(os.path.join(STATE, "copies.json")))["worktree"]["base_commit"], commit)

	def failed_check(self, job, scope, *args):
		"""Return the task's check summary after verifying it appears on the stop line."""
		from unittest.mock import patch
		ledger = os.path.join(STATE, "ledger.jsonl")
		write(os.path.join(STATE, "procs.json"), json.dumps([{"kind": "agent", "agent": job, "tasks": [1]}]))
		with patch.dict(ENV, MASTER_LEDGER_FILE=ledger):
			rc, out = run("merge-copies", job, "--target", self.R, *args)
		self.assertEqual(rc, 1, out)
		stop = out.strip().splitlines()[-1]
		self.assertTrue(stop.startswith("STOPPED:"), out)
		check = lf.facts(ledger)[-1]
		self.assertEqual((check["event"], check["scope"], check["outcome"]), ("check", scope, "failed"))
		self.assertIn(check["tests"], stop)
		log = "merge-copies" if scope == "default" else job
		self.assertIn(os.path.join(STATE, "copies", "logs", log + "-test.log"), check["tests"])
		return check["tests"]

	@unittest.skipUnless(shutil.which("bash"), "default checks require bash")
	def test_failed_summary_before_tail(self):
		"""Per-file totals push the failed file and method out of the last twelve lines."""
		write(os.path.join(self.R, "tests", "test-kit.sh"),
		      "echo 'FAIL test-kit-example.py (1 s)'\necho '  test_bad (__main__.Example) ... FAIL'\n"
		      "echo '  FAIL: test_bad (__main__.Example)'\n" +
		      "".join("echo 'file test-%d.py: 1 PASS, 0 FAIL'\n" % i for i in range(15)) +
		      "echo '15 PASS, 1 FAIL: SOME FAILED'\nexit 1\n")
		write(os.path.join(self.copy("summary"), "a.txt"), "changed\n")
		summary = self.failed_check("summary", "default")
		self.assertIn("15 PASS, 1 FAIL", summary)
		self.assertIn("test-kit-example.py", summary)
		self.assertEqual(summary.count("test_bad (__main__.Example)"), 1)
		self.assertNotIn("test-0.py", summary)

	def test_failed_targeted_check_and_retry(self):
		"""Both attempts report the current method and log even without a pack summary."""
		c = self.copy("targeted")
		write(os.path.join(c, "check.py"), "print('ERROR: test_first (Example)')\nraise SystemExit(1)\n")
		summary = self.failed_check("targeted", "targeted", "--test", "check.py")
		self.assertIn("test_first", summary)
		write(os.path.join(self.R, "check.py"), "print('test_retry (Example) ... FAIL')\nraise SystemExit(1)\n")
		summary = self.failed_check("targeted", "targeted", "--test", "check.py")
		self.assertIn("test_retry", summary)
		self.assertNotIn("test_first", summary)

	def test_dirty_target_unrelated_work_survives(self):
		"""Staged and unstaged edits of the target to files the copy did not touch are still there byte-exact after the merge."""
		c = self.copy("j1")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(self.R, "b.txt"), "b1\nb2 staged\nb3\n")
		write(os.path.join(self.R, "c.txt"), "c unstaged\n")
		write(os.path.join(self.R, "untracked.txt"), "mine\n")
		rc, out = self.merge("j1")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "b.txt")), b"b1\nb2 staged\nb3\n")
		self.assertEqual(read(os.path.join(self.R, "c.txt")), b"c unstaged\n")
		self.assertEqual(read(os.path.join(self.R, "untracked.txt")), b"mine\n")
		self.assertIn(b"line 3 copy", read(os.path.join(self.R, "a.txt")))

	def test_file_edited_on_both_sides_merges_and_refusal_leaves_target_alone(self):
		"""A file edited in other places on both sides merges; a refused merge (file deleted in the target) writes nothing."""
		c = self.copy("j2")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(self.R, "a.txt"), LINES + "local\n")
		rc, out = self.merge("j2")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "a.txt")), LINES.replace("line 3\n", "line 3 copy\n").encode() + b"local\n")
		c = self.copy("j2b")
		write(os.path.join(c, "c.txt"), "c copy\n")
		write(os.path.join(c, "b.txt"), "b1\nb2 copy\nb3\n")
		os.remove(os.path.join(self.R, "b.txt"))
		before = snapshot(self.R)
		rc, out = self.merge("j2b")
		self.assertEqual(rc, 1, out)
		self.assertIn("b.txt was changed in the copy but deleted in the target", out)
		self.assertEqual(snapshot(self.R), before, "the target changed although the merge refused")

	def test_conflict_marks_one_file_other_files_clean_and_resume(self):
		"""A same-line conflict leaves markers in that file only; the other changed file arrives intact; after resolving, a rerun resumes."""
		c = self.copy("j3")
		write(os.path.join(c, "a.txt"), LINES.replace("line 2\n", "line 2 copy\n"))
		write(os.path.join(c, "b.txt"), "b1\nb2\nb3\nb4 copy\n")
		write(os.path.join(self.R, "a.txt"), LINES.replace("line 2\n", "line 2 target\n"))
		rc, out = self.merge("j3")
		self.assertEqual(rc, 1, out)
		self.assertIn("CONFLICTS in a.txt", out)
		self.assertIn(b"<<<<<<<", read(os.path.join(self.R, "a.txt")))
		self.assertEqual(read(os.path.join(self.R, "b.txt")), b"b1\nb2\nb3\nb4 copy\n", "the non-conflicting file was not merged")
		self.assertEqual(read(os.path.join(self.R, "c.txt")), b"c\n")
		rc, out = self.merge("j3")
		self.assertEqual(rc, 1, out)
		self.assertIn("unresolved", out)
		write(os.path.join(self.R, "a.txt"), LINES.replace("line 2\n", "line 2 both\n"))
		rc, out = self.merge("j3")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "a.txt")), LINES.replace("line 2\n", "line 2 both\n").encode())

	def test_dry_run_and_unknown_job_and_empty_copy(self):
		"""--dry-run writes nothing; an unknown job and a copy without changes report clearly and change nothing."""
		c = self.copy("j4")
		write(os.path.join(c, "new.txt"), "n\n")
		before = snapshot(self.R)
		rc, out = self.merge("j4", extra=("--dry-run",))
		self.assertEqual(rc, 0, out)
		self.assertEqual(snapshot(self.R), before)
		self.copy("j5")
		rc, out = self.merge("j5")
		self.assertEqual(rc, 0, out)
		self.assertIn("no changes", out)
		rc, out = self.merge("nojob")
		self.assertNotEqual(rc, 0)
		self.assertNotIn("Traceback", out)
		self.assertEqual(snapshot(self.R), before)

	def test_deleted_binary_unicode_exec_bit(self):
		"""Deleted text and binary files, a changed binary, a Unicode + space path and an executable bit all arrive exactly."""
		c = self.copy("j6")
		os.remove(os.path.join(c, "c.txt"))
		os.remove(os.path.join(c, "bin.dat"))
		newbin = bytes(reversed(range(256))) * 3
		write(os.path.join(c, "bin2.dat"), newbin)
		write(os.path.join(c, "dir x", "café 中.txt"), "u\n")
		os.chmod(os.path.join(c, "run.sh"), 0o755)
		rc, out = self.merge("j6")
		self.assertEqual(rc, 0, out)
		self.assertFalse(os.path.exists(os.path.join(self.R, "c.txt")))
		self.assertFalse(os.path.exists(os.path.join(self.R, "bin.dat")))
		self.assertEqual(read(os.path.join(self.R, "bin2.dat")), newbin)
		self.assertEqual(read(os.path.join(self.R, "dir x", "café 中.txt")), b"u\n")
		if os.name != "nt":
			self.assertTrue(os.stat(os.path.join(self.R, "run.sh")).st_mode & stat.S_IXUSR, "executable bit lost")

	def test_renamed_in_target_is_delete_plus_add(self):
		"""A file the target renamed counts as deleted: a copy change to the old name stops the merge and writes nothing; a copy that did not touch it merges."""
		c = self.copy("j7")
		write(os.path.join(c, "b.txt"), "b1\nb2 copy\nb3\n")
		shutil.move(os.path.join(self.R, "b.txt"), os.path.join(self.R, "bee.txt"))
		before = snapshot(self.R)
		rc, out = self.merge("j7")
		self.assertEqual(rc, 1, out)
		self.assertIn("deleted in the target", out)
		self.assertEqual(snapshot(self.R), before)
		c = self.copy("j7b")
		write(os.path.join(c, "c.txt"), "c copy\n")
		rc, out = self.merge("j7b")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "c.txt")), b"c copy\n")

	def test_crlf_and_lone_cr_exact(self):
		"""A CRLF file with a lone CR keeps every byte when the copy and the target edit different lines of it; an edit on a LF file stays LF."""
		win = b"one\r\ntwo\r\nthree\rstill three\r\nfour\r\n"
		write(os.path.join(self.R, "win.txt"), win)
		c = self.copy("j8")
		write(os.path.join(c, "win.txt"), win.replace(b"four", b"FOUR"))
		write(os.path.join(c, "b.txt"), "b1\nb2 copy\nb3\n")
		write(os.path.join(self.R, "win.txt"), win.replace(b"one", b"ONE"))
		rc, out = self.merge("j8")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "win.txt")), win.replace(b"four", b"FOUR").replace(b"one", b"ONE"))
		self.assertEqual(read(os.path.join(self.R, "b.txt")), b"b1\nb2 copy\nb3\n")

	def test_copy_of_a_copy(self):
		"""A copy made from another copy merges back into that copy, then the first copy merges into the target."""
		c1 = self.copy("j9")
		write(os.path.join(c1, "a.txt"), LINES.replace("line 1\n", "line 1 first\n"))
		rc, out = run("copy", "j9b", "--source", c1)
		self.assertEqual(rc, 0, out)
		c2 = os.path.join(STATE, "copies", "j9b", "repo")
		write(os.path.join(c2, "b.txt"), "b1\nb2\nb3\nsecond\n")
		rc, out = run("merge-copies", "j9b", "--target", c1, "--no-test")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(c1, "b.txt")), b"b1\nb2\nb3\nsecond\n")
		rc, out = self.merge("j9")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "b.txt")), b"b1\nb2\nb3\nsecond\n")
		self.assertIn(b"line 1 first", read(os.path.join(self.R, "a.txt")))

	def test_copy_names_and_registry_survive_garbage(self):
		"""Job names with a slash/dots are refused; a garbage registry does not crash `copies` and `copy`."""
		for bad in ("a/b", "..", ""):
			self.assertNotEqual(run("copy", bad, "--source", self.R)[0], 0, bad)
		self.copy("jx")
		reg = os.path.join(STATE, "copies.json")
		write(reg, b'{"jx": {"base"')
		rc, out = run("copies")
		self.assertNotIn("Traceback", out)
		rc, out = run("copy", "jy", "--source", self.R)
		self.assertNotIn("Traceback", out)

	def test_second_copy_of_registered_job_refused_while_unmerged(self):
		"""`copy JOB --dest OTHER` on a job whose first copy holds unmerged work is refused (base and registry stay); after a merge it is allowed."""
		c = self.copy("k1")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		rc, out = run("copy", "k1", "--source", self.R, "--dest", os.path.join(T, "other-copy"))
		self.assertEqual(rc, 1, out)
		self.assertFalse(os.path.exists(os.path.join(T, "other-copy")))
		rc, out = self.merge("k1")
		self.assertEqual(rc, 0, out)
		self.assertIn(b"line 3 copy", read(os.path.join(self.R, "a.txt")))
		rc, out = run("copy", "k1", "--source", self.R, "--dest", os.path.join(T, "other-copy"))
		self.assertEqual(rc, 0, out)
		shutil.rmtree(os.path.join(T, "other-copy"), ignore_errors=True)

	@unittest.skipIf(os.name == "nt", "symlinks")
	def test_symlink_replacing_a_file_in_the_copy_does_not_delete_the_target_file(self):
		"""A base file replaced by a symlink in the copy stops the merge (no delete of the target file)."""
		c = self.copy("k2")
		os.remove(os.path.join(c, "c.txt"))
		os.symlink("b.txt", os.path.join(c, "c.txt"))
		before = snapshot(self.R)
		rc, out = self.merge("k2")
		self.assertEqual(rc, 1, out)
		self.assertIn("symlink", out)
		self.assertEqual(snapshot(self.R), before)

	@unittest.skipIf(os.name == "nt", "symlinks")
	def test_target_symlinks_are_never_written_through(self):
		"""A target folder or file that is a symlink (also a dangling one) stops the merge; nothing is created behind the link."""
		outside = os.path.join(T, "outside")
		shutil.rmtree(outside, ignore_errors=True)
		os.makedirs(outside)
		os.symlink(outside, os.path.join(self.R, "lnk"))
		os.symlink(os.path.join(outside, "gone.txt"), os.path.join(self.R, "dangling.txt"))
		c = self.copy("k3")
		write(os.path.join(c, "lnk", "new.txt"), "x\n")
		write(os.path.join(c, "dangling.txt"), "y\n")
		rc, out = self.merge("k3")
		self.assertEqual(rc, 1, out)
		self.assertIn("symlink", out)
		self.assertEqual(os.listdir(outside), [])

	def test_file_folder_clash_stops_before_any_write(self):
		"""A copy file below a path that is a FILE in the target (or a copy file where the target has a folder) stops the merge with nothing written."""
		c = self.copy("k4")
		write(os.path.join(c, "0first.txt"), "first\n")
		write(os.path.join(c, "dirx", "b.txt"), "b\n")
		write(os.path.join(c, "folder"), "a file in the copy\n")
		write(os.path.join(self.R, "dirx"), "a file in the target\n")
		os.makedirs(os.path.join(self.R, "folder"))
		before = snapshot(self.R)
		rc, out = self.merge("k4")
		self.assertEqual(rc, 1, out)
		self.assertNotIn("Traceback", out)
		self.assertEqual(snapshot(self.R), before)
		self.assertFalse(any(".tmp." in n for _, _, fn in os.walk(self.R) for n in fn))

	def test_copy_with_pre_1980_mtime(self):
		"""A source file with a modification time before 1980 is copied and merged back."""
		os.utime(os.path.join(self.R, "c.txt"), (0, 0))
		c = self.copy("k5")
		write(os.path.join(c, "c.txt"), "c copy\n")
		rc, out = self.merge("k5")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "c.txt")), b"c copy\n")

	def test_quoted_markers_in_base_do_not_block(self):
		"""A file that documents conflict markers (already in the base) does not block the merge of other files."""
		doc = "Example:\n<<<<<<< ours\nx\n=======\ny\n>>>>>>> theirs\nend\n"
		write(os.path.join(self.R, "doc.md"), doc)
		c = self.copy("k6")
		write(os.path.join(c, "doc.md"), doc.replace("end\n", "end2\n"))
		rc, out = self.merge("k6")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "doc.md")), doc.replace("end\n", "end2\n").encode())

	def test_very_repetitive_file_edited_on_both_sides_stops_fast(self):
		"""A file of 20000 identical lines edited on both sides is refused at once instead of running difflib for minutes."""
		same = "}\n" * 20000
		write(os.path.join(self.R, "rep.txt"), same)
		c = self.copy("k7")
		write(os.path.join(c, "rep.txt"), "x\n" + same)
		write(os.path.join(self.R, "rep.txt"), same + "y\n")
		rc, out = self.merge("k7")
		self.assertEqual(rc, 1, out)
		self.assertIn("too repetitive", out)

	def test_base_archive_that_does_not_match_the_manifest_is_not_used(self):
		"""A base text whose hash differs from the manifest is treated as missing (no merge on a wrong base)."""
		import zipfile
		c = self.copy("k8")
		zp = os.path.join(STATE, "copies", "base", "k8.zip")
		with zipfile.ZipFile(zp, "w") as zf:
			zf.writestr("a.txt", "not the base\n")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(self.R, "a.txt"), LINES + "local\n")
		before = snapshot(self.R)
		rc, out = self.merge("k8")
		self.assertEqual(rc, 1, out)
		self.assertIn("no base text", out)
		self.assertEqual(snapshot(self.R), before)

	def test_reverted_target_applies_again(self):
		"""After a successful merge, a target that was reverted by hand gets the copy's changes again on the same command."""
		c = self.copy("k9")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(c, "new.txt"), "n\n")
		rc, out = self.merge("k9")
		self.assertEqual(rc, 0, out)
		write(os.path.join(self.R, "a.txt"), LINES)
		os.remove(os.path.join(self.R, "new.txt"))
		rc, out = self.merge("k9")
		self.assertEqual(rc, 0, out)
		self.assertNotIn("already applied", out)
		self.assertIn(b"line 3 copy", read(os.path.join(self.R, "a.txt")))
		self.assertEqual(read(os.path.join(self.R, "new.txt")), b"n\n")
		rc, out = self.merge("k9")
		self.assertIn("already applied", out)


def _load_copies():
	"""Import the kit's copies.py as a plain module (pure functions only)."""
	import importlib.util
	return tkit.load_path("smk_copies_under_test", tkit.kit_path("copies", root=ROOT))


class MergeAlgorithm(unittest.TestCase):
	"""3-way merge and helper functions without a project (expected outputs written out, no external tool)."""

	@classmethod
	def setUpClass(cls):
		"""Load copies.py once."""
		cls.C = _load_copies()

	def merge(self, base, ours, theirs, keep_both=False):
		"""Run merge3 on strings; return (merged text, conflicts)."""
		m, n, _ = self.C.merge3(self.C._lines(base.encode()), self.C._lines(ours.encode()), self.C._lines(theirs.encode()), keep_both)
		return b"".join(m).decode(), n

	def test_failure_list_limit(self):
		"""Only the first ten distinct file and method names fit in the summary."""
		output = "FAIL tests/example.py (2 s)\n" + "".join("  FAIL: test_%d (Example)\n" % i for i in range(12))
		names = self.C._test_failures(output)
		self.assertIn("tests/example.py", names)
		self.assertIn("test_8", names)
		self.assertNotIn("test_9", names)
		self.assertTrue(names.endswith("..."))

	def test_check_summary_without_names(self):
		"""An unrecognized failure still identifies its log. Passing checks retain the compact counts."""
		log = write(os.path.join(T, "check.log"), "command failed\n")
		self.assertEqual(self.C._test_summary(False, log), "FAIL (log %s)" % log)
		write(log, "7 PASS, 0 FAIL\n")
		self.assertEqual(self.C._test_summary(True, log), "PASS (7 PASS, 0 FAIL)")

	def test_old_manifest_ignores_missing_caches(self):
		"""Skipping a previously copied cache must never delete it from the target."""
		files = {path: ["hash", 1, 0, 0] for path in ("kit/.state/session-project-cache.json", "lib/__pycache__/index")}
		with tempfile.TemporaryDirectory() as root:
			self.assertEqual(self.C.scan_changes({"path": root, "manifest": {"files": files}}), [])

	def test_identical_line_runs_do_not_swallow_a_deletion(self):
		"""base }}} : target changes the first line, copy deletes one line: never the clean (wrong) result with three lines."""
		text, n = self.merge("}\n}\n}\n", "Y\n}\n}\n", "}\n}\n")
		self.assertTrue(n > 0 or text == "Y\n}\n", (text, n))
		text, n = self.merge("}\n}\n}\n", "}\nX\n}\n}\n", "}\n}\n")
		self.assertTrue(n > 0 or text.count("}") == 2, (text, n))
		text, n = self.merge("b\nb\nb\n", "a\nY2\nb\nb\n", "b\nY2\nb\n")
		self.assertTrue(n > 0 or text.count("Y2") == 1, (text, n))

	def test_plain_merges_unchanged(self):
		"""Separate edits merge clean, an identical edit on both sides is taken once, an overlapping edit conflicts."""
		self.assertEqual(self.merge("a\nb\nc\nd\n", "A\nb\nc\nd\n", "a\nb\nc\nD\n"), ("A\nb\nc\nD\n", 0))
		self.assertEqual(self.merge("a\nb\nc\n", "a\nB\nc\n", "a\nB\nc\n"), ("a\nB\nc\n", 0))
		self.assertEqual(self.merge("}\n}\n}\n", "}\n}\n", "}\n}\n"), ("}\n}\n", 0))
		self.assertEqual(self.merge("a\nb\nc\n", "a\nX\nc\n", "a\nY\nc\n")[1], 1)

	def test_keep_both_at_eof_without_final_newline(self):
		"""--keep-both with ours lacking a final newline puts the added lines on separate lines."""
		self.assertEqual(self.merge("a\n", "a\nx", "a\ny\n", True), ("a\nx\ny\n", 0))

	def test_conflict_markers_follow_crlf(self):
		"""Markers and the padded last line use CRLF in a CRLF file."""
		text, n = self.merge("a\r\nb\r\nc\r\n", "a\r\nB2\r\nc\r\n", "a\r\nB1\r\nc\r\n")
		self.assertEqual(n, 1)
		self.assertEqual(text, "a\r\n<<<<<<< ours\r\nB2\r\n=======\r\nB1\r\n>>>>>>> theirs\r\nc\r\n")
		text, n = self.merge("a\r\nb", "a\r\nB2", "a\r\nB1")
		self.assertEqual(text, "a\r\n<<<<<<< ours\r\nB2\r\n=======\r\nB1\r\n>>>>>>> theirs\r\n")

	def test_names_that_are_not_utf8(self):
		"""A file name with a surrogate-escaped byte hashes without an exception."""
		name = b"bad\xff.txt".decode("utf-8", "surrogateescape")
		self.assertTrue(self.C._base_id({name: ["0" * 64, 1, 1, 420]}))
		self.assertTrue(self.C.changes_sha([{"kind": "A", "path": name, "sha": "x", "mode": 420}]))


if __name__ == "__main__":
	unittest.main(verbosity=2)

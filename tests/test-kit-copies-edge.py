#!/usr/bin/env python3
"""Edge cases of `copy` / `merge-copies` where data could be lost: a dirty target (staged and unstaged unrelated work survives), a
conflicting file (other files of the target untouched, resolution resumes), a refused patch and --dry-run (target byte-identical),
files renamed/moved in the target (`follow_moves`), CRLF and lone-CR content (`_eol`), deleted files (text and binary), binary files,
Unicode and space paths, executable bit, a copy of a copy, an unknown job, an empty copy. Temp repos only.
Usage: python3 -I test-kit-copies-edge.py [KIT_ROOT]"""
import hashlib, json, os, shutil, stat, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]
T = tempfile.mkdtemp(prefix="kitcopyedge-")
GIT_ENV = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_NAME": "Test",
           "GIT_COMMITTER_EMAIL": "test@example.invalid", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
PROJ = os.path.join(T, "proj")
STATE = os.path.join(T, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
shutil.copytree(ROOT / "session-master-kit", os.path.join(PROJ, "session-master-kit"), ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8", **GIT_ENV)
LINES = "".join("line %d\n" % i for i in range(1, 21))


def run(*args):
	"""Run master.py ARGS in the temp project; return (exit code, stdout+stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(PROJ, "session-master-kit", "master.py")] + list(args), stdout=subprocess.PIPE,
	                   stderr=subprocess.STDOUT, env=ENV, cwd=PROJ, timeout=300)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def git(repo, *args):
	"""Run git in REPO and return stdout text (raises on failure)."""
	r = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ, **GIT_ENV))
	if r.returncode != 0:
		raise RuntimeError("git %s: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace")))
	return r.stdout.decode("utf-8", "replace")


def write(path, data):
	"""Write DATA (str or bytes) to PATH, creating folders."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb") as f:
		f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def read(path):
	"""Return the bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


def commit_all(repo, msg="c"):
	"""Stage everything in REPO and commit."""
	git(repo, "add", "-A")
	git(repo, "commit", "-q", "-m", msg)


def snapshot(repo):
	"""Return {relative path: sha1} of every file of the working tree of REPO (without .git), plus the staged diff text."""
	out = {}
	for dp, dn, fn in os.walk(repo):
		dn[:] = [d for d in dn if d != ".git"]
		for n in fn:
			p = os.path.join(dp, n)
			out[os.path.relpath(p, repo)] = hashlib.sha1(read(p)).hexdigest()
	out["<staged>"] = git(repo, "diff", "--cached", "--raw")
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
		git(self.R, "init", "-q")
		write(os.path.join(self.R, "a.txt"), LINES)
		write(os.path.join(self.R, "b.txt"), "b1\nb2\nb3\n")
		write(os.path.join(self.R, "c.txt"), "c\n")
		write(os.path.join(self.R, "bin.dat"), bytes(range(256)) * 8)
		write(os.path.join(self.R, "run.sh"), "#!/bin/sh\n")
		os.chmod(os.path.join(self.R, "run.sh"), 0o644)
		commit_all(self.R, "base")

	def copy(self, job):
		"""Create the copy JOB of the target and return its path."""
		rc, out = run("copy", job, "--source", self.R)
		self.assertEqual(rc, 0, out)
		return os.path.join(STATE, "copies", job, "repo")

	def merge(self, *jobs, extra=()):
		"""merge-copies JOBS into the target without tests."""
		return run("merge-copies", *jobs, "--target", self.R, "--no-test", *extra)

	def test_dirty_target_unrelated_work_survives(self):
		"""Staged and unstaged edits of the target to files the copy did not touch are still there byte-exact after the merge."""
		c = self.copy("j1")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(self.R, "b.txt"), "b1\nb2 staged\nb3\n")
		git(self.R, "add", "b.txt")
		write(os.path.join(self.R, "c.txt"), "c unstaged\n")
		write(os.path.join(self.R, "untracked.txt"), "mine\n")
		rc, out = self.merge("j1")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "b.txt")), b"b1\nb2 staged\nb3\n")
		self.assertEqual(read(os.path.join(self.R, "c.txt")), b"c unstaged\n")
		self.assertEqual(read(os.path.join(self.R, "untracked.txt")), b"mine\n")
		self.assertIn(b"line 3 copy", read(os.path.join(self.R, "a.txt")))
		self.assertIn("b.txt", git(self.R, "diff", "--cached", "--name-only"), "the staged edit was unstaged")

	def test_dirty_file_the_copy_touched_refuses_and_leaves_target_alone(self):
		"""An unstaged edit of a file the copy also changed stops the merge before any write: the target is byte-identical."""
		c = self.copy("j2")
		write(os.path.join(c, "a.txt"), LINES.replace("line 3\n", "line 3 copy\n"))
		write(os.path.join(c, "c.txt"), "c copy\n")
		write(os.path.join(self.R, "a.txt"), LINES + "local\n")
		before = snapshot(self.R)
		rc, out = self.merge("j2")
		self.assertEqual(rc, 1, out)
		self.assertIn("unstaged changes in a.txt", out)
		self.assertEqual(snapshot(self.R), before, "the target changed although the merge refused")

	def test_conflict_marks_one_file_other_files_clean_and_resume(self):
		"""A same-line conflict leaves markers in that file only; the other changed file arrives intact; after resolving, a rerun resumes."""
		c = self.copy("j3")
		write(os.path.join(c, "a.txt"), LINES.replace("line 2\n", "line 2 copy\n"))
		write(os.path.join(c, "b.txt"), "b1\nb2\nb3\nb4 copy\n")
		write(os.path.join(self.R, "a.txt"), LINES.replace("line 2\n", "line 2 target\n"))
		commit_all(self.R, "target edit")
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
		git(self.R, "add", "a.txt")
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

	def test_renamed_and_moved_in_target(self):
		"""A file the target renamed and a folder it moved: the copy's changes land at the new paths, nothing is recreated at the old ones."""
		write(os.path.join(self.R, "lib", "m.txt"), LINES)
		commit_all(self.R, "lib")
		c = self.copy("j7")
		write(os.path.join(c, "lib", "m.txt"), LINES.replace("line 5\n", "line 5 copy\n"))
		write(os.path.join(c, "lib", "added.txt"), "added\n")
		write(os.path.join(c, "b.txt"), "b1\nb2 copy\nb3\n")
		git(self.R, "mv", "lib", "src")
		git(self.R, "mv", "b.txt", "bee.txt")
		commit_all(self.R, "move")
		rc, out = self.merge("j7")
		self.assertEqual(rc, 0, out)
		self.assertIn(b"line 5 copy", read(os.path.join(self.R, "src", "m.txt")))
		self.assertEqual(read(os.path.join(self.R, "src", "added.txt")), b"added\n")
		self.assertEqual(read(os.path.join(self.R, "bee.txt")), b"b1\nb2 copy\nb3\n")
		self.assertFalse(os.path.exists(os.path.join(self.R, "lib")))
		self.assertFalse(os.path.exists(os.path.join(self.R, "b.txt")))

	def test_crlf_and_lone_cr_exact(self):
		"""A CRLF file with a lone CR keeps every byte when the copy edits it and the target moved it; an edit on a LF file stays LF."""
		win = b"one\r\ntwo\r\nthree\rstill three\r\nfour\r\n"
		write(os.path.join(self.R, "win.txt"), win)
		commit_all(self.R, "win")
		c = self.copy("j8")
		write(os.path.join(c, "win.txt"), win.replace(b"four", b"FOUR"))
		write(os.path.join(c, "b.txt"), "b1\nb2 copy\nb3\n")
		git(self.R, "mv", "win.txt", "win2.txt")
		commit_all(self.R, "mv win")
		rc, out = self.merge("j8")
		self.assertEqual(rc, 0, out)
		self.assertEqual(read(os.path.join(self.R, "win2.txt")), win.replace(b"four", b"FOUR"))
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


if __name__ == "__main__":
	unittest.main(verbosity=2)

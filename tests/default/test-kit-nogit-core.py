#!/usr/bin/env python3
"""No-git core paths: handover_age() (folder walk: files newer than the handover, skipped folders, file cap and time cap) and
`kit_cli.py update` (download of a zip through a file:// URL, offline error leaves nothing installed). PATH has no git.
Usage: python3 -I test-kit-nogit-core.py [KIT_ROOT]"""
import atexit
import contextlib, io, os, shutil, sys, tempfile, time, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitnogitcore-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
PROJ = os.path.join(TMP, "proj")
STATE = os.path.join(TMP, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
os.makedirs(os.path.join(PROJ, "docs"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
for k in [k for k in os.environ if k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))]:
	del os.environ[k]
os.environ.update(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
                  MASTER_NO_PLUGINS="1", MASTER_LEDGER_FILE=os.path.join(PROJ, "ledger.jsonl"))
M = tkit.load_path("kit_master_t179", os.path.join(PROJ, "session-master-kit", "master.py"), register=True)
CLI = tkit.load_path("kit_update_fixture", tkit.kit_path("kit_cli", root=ROOT))


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


def touch(rel, age):
	"""Create PROJ/REL with an mtime AGE seconds in the past."""
	p = os.path.join(PROJ, rel)
	os.makedirs(os.path.dirname(p), exist_ok=True)
	with open(p, "w") as f:
		f.write("x")
	os.utime(p, (time.time() - age, time.time() - age))


class HandoverAge(unittest.TestCase):
	"""handover_age() without git."""

	def setUp(self):
		"""Fresh handover (mtime 1000 s ago) and no other files."""
		for n in os.listdir(PROJ):
			if n not in (".claude", "session-master-kit"):
				shutil.rmtree(os.path.join(PROJ, n), ignore_errors=True)
		for dp, _d, fs in os.walk(PROJ):
			for f in fs:
				os.utime(os.path.join(dp, f), (time.time() - 9000,) * 2)	# the copied kit files count as old
		touch(M.HANDOVER, 1000)
		touch("old/a.txt", 5000)
		for n in ("HANDOVER_WALK_SECONDS", "HANDOVER_WALK_FILES"):
			self.addCleanup(setattr, M, n, getattr(M, n))

	def test_counts_only_newer_files(self):
		"""Files older than the handover and the handover itself are not counted; the shape is (minutes, changed, 0)."""
		touch("new/b.txt", 10)
		touch("new/c.txt", 20)
		mins, changed, other = M.handover_age()
		self.assertEqual((mins, changed, other), (16, 2, 0))
		self.assertFalse(M.HANDOVER_CAPPED)

	def test_skipped_folders(self):
		"""`.git`, `node_modules`, `__pycache__` and `.state` folders are not walked."""
		for d in (".git", "node_modules", "__pycache__", "x/.state"):
			touch(d + "/f.txt", 10)
		self.assertEqual(M.handover_age()[1], 0)

	def test_installed_kit(self):
		"""Only project-owned settings, plugins and briefs count inside an installed kit."""
		for i in range(M.STALE_FILES + 1):
			touch("session-master-kit/smk/update%d.py" % i, 10)
		for name in ("VERSION", "INSTRUCTIONS.md", "plugins/local.py", "briefs/job.md", "session-master.json"):
			touch("session-master-kit/" + name, 10)
		touch("src/session-master-kit/change.py", 10)
		self.assertEqual(M.handover_age()[1], 4)

	def test_kit_source_checkout(self):
		"""Kit development still counts changes to the package itself."""
		touch("tests/test-kit.sh", 5000)
		touch("session-master-kit/smk/change.py", 10)
		self.assertEqual(M.handover_age()[1], 1)

	def test_missing_handover(self):
		"""No handover file gives None."""
		os.remove(os.path.join(PROJ, M.HANDOVER))
		self.assertIsNone(M.handover_age())

	def test_file_cap(self):
		"""Past the file cap the walk stops and HANDOVER_CAPPED is set."""
		for i in range(30):
			touch("many/f%02d.txt" % i, 10)
		M.HANDOVER_WALK_FILES = 10
		mins, changed, _ = M.handover_age()
		self.assertTrue(M.HANDOVER_CAPPED)
		self.assertLessEqual(changed, 10)

	def test_time_cap(self):
		"""An exhausted time budget stops the walk (checked every 256 files)."""
		for i in range(300):
			touch("t/f%03d.txt" % i, 10)
		M.HANDOVER_WALK_SECONDS = -1
		M.handover_age()
		self.assertTrue(M.HANDOVER_CAPPED)


# no git in the search path
NO_GIT_PATH = "/nonexistent"


class UpdateFromArchive(unittest.TestCase):
	"""kit_cli.py update validates a local ZIP and hands it to a stub installer."""

	def run_update(self, url, *extra):
		"""Run `kit_cli.py update --dir <target>` with the update URL; return (exit code, output)."""
		out = io.StringIO()
		with patch.dict(os.environ, SESSION_MASTER_UPDATE_URL=url, PATH=NO_GIT_PATH), contextlib.redirect_stdout(out), \
		     patch.object(CLI.subprocess, "call", return_value=0) as self.install:
			rc = CLI.cmd_update(["--dir", self.target, *extra])
		return rc, out.getvalue()

	def setUp(self):
		"""Empty target project and a local ZIP containing inert fixture data."""
		self.target = os.path.join(TMP, "target-%d" % time.time_ns())
		os.makedirs(self.target)
		self.zip = os.path.join(TMP, "kit-%d.zip" % time.time_ns())
		with zipfile.ZipFile(self.zip, "w") as z:
			z.writestr("kit-main/session-master-kit/master.py", "fixture data")

	def test_installs_from_zip(self):
		"""Pass the extracted installer to the stub and clean up the temporary directory."""
		rc, out = self.run_update(Path(self.zip).as_uri())
		self.assertEqual(rc, 0, out)
		argv = self.install.call_args[0][0]
		self.assertEqual(argv[-2:], ["install", self.target])
		self.assertEqual(Path(argv[2]).parts[-2:], ("session-master-kit", "master.py"))
		self.assertFalse(Path(argv[2]).exists())

	def test_update_flags(self):
		"""Only supported flags reach the installer."""
		rc, out = self.run_update(Path(self.zip).as_uri(), "--no-self-test")
		self.assertEqual(rc, 0, out)
		self.assertIn("--no-self-test", self.install.call_args[0][0])
		with patch.object(CLI, "download_kit") as download, self.assertRaisesRegex(SystemExit, r"(?s)usage: update.*--rollback was removed"):
			self.run_update("file:///missing.zip", "--rollback")
		download.assert_not_called()
		self.install.assert_not_called()

	def test_unreachable_url_installs_nothing(self):
		"""A download that fails gives a clear message, exit 1 and no installed kit."""
		rc, out = self.run_update("file://" + os.path.join(TMP, "missing.zip"))
		self.assertEqual(rc, 1, out)
		self.assertIn("nothing installed", out)
		self.assertFalse(os.path.exists(os.path.join(self.target, "session-master-kit")))

	def test_bad_archive_installs_nothing(self):
		"""A file that is not a zip, or a zip without session-master-kit/master.py, installs nothing."""
		bad = os.path.join(TMP, "bad.zip")
		with open(bad, "w") as f:
			f.write("not a zip")
		rc, out = self.run_update("file://" + bad)
		self.assertEqual(rc, 1, out)
		empty = os.path.join(TMP, "empty.zip")
		with zipfile.ZipFile(empty, "w") as z:
			z.writestr("a/readme.txt", "x")
		rc, out = self.run_update("file://" + empty)
		self.assertEqual(rc, 1, out)
		self.assertFalse(os.path.exists(os.path.join(self.target, "session-master-kit")))


if __name__ == "__main__":
	unittest.main(verbosity=1)

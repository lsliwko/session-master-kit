#!/usr/bin/env python3
"""The record of the installed kit files: a changed file is named, put back and saved before an upgrade replaces it."""
import fcntl
import json
import os
import shutil
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

NAME = "todo-open.py"
# the template as 15.4.0 shipped it
TEMPLATE_15_4 = r'''{
  "hooks": {
    "BeforeTool": [
      {
        "matcher": "write_file|replace|run_shell_command",
        "hooks": [
          {
            "type": "command",
            "command": "sh \"$GEMINI_PROJECT_DIR/session-master-kit/hook.sh\" hook",
            "timeout": 8000
          },
          {
            "type": "command",
            "command": "sh \"$GEMINI_PROJECT_DIR/session-master-kit/hook.sh\" write-gate",
            "timeout": 8000
          }
        ]
      }
    ],
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "sh \"$GEMINI_PROJECT_DIR/session-master-kit/hook.sh\" session-hook",
            "timeout": 8000
          }
        ]
      }
    ],
    "BeforeAgent": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "sh \"$GEMINI_PROJECT_DIR/session-master-kit/hook.sh\" main-context",
            "timeout": 8000
          }
        ]
      }
    ],
    "PreCompress": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "sh \"$GEMINI_PROJECT_DIR/session-master-kit/hook.sh\" event-hook",
            "timeout": 8000
          }
        ]
      }
    ]
  }
}
'''


class Record(unittest.TestCase):
	"""An installed project."""

	def setUp(self):
		"""Install this checkout into a temporary project."""
		self.p = tkit.temp_project()
		self.dest = Path(self.p.proj) / "session-master-kit"
		self.install()
		self.original = (self.dest / NAME).read_bytes()

	def install(self, *args, src=None):
		"""Install the checkout (or the kit folder SRC) into the project -> output."""
		script = str(src / "master.py") if src else "master"
		rc, out, err = self.p.run(script, "install", self.p.proj, "--no-self-test", *args)
		self.assertEqual(rc, 0, out + err)
		return out + err

	def master(self, *args, stdin=None):
		"""Run the installed master.py -> (exit code, output)."""
		rc, out, err = self.p.run(str(self.dest / "master.py"), *args, stdin=stdin)
		return rc, out + err

	def session_start(self):
		"""Output of the session start hook."""
		return self.master("session-hook", stdin=json.dumps({"session_id": "s", "source": "startup", "cwd": self.p.proj}))[1]

	def saved(self):
		"""The contents of NAME in the replaced-* folders of the kit state."""
		state = tkit.kit_state(str(self.dest), self.p.env)
		return [f.read_bytes() for f in Path(state).glob("replaced-*/" + NAME)]

	def edit(self, data=b"# own change\n"):
		"""Change NAME by hand."""
		(self.dest / NAME).write_bytes(self.original + data)

	def test_fresh_install_and_line_ends_raise_no_alarm(self):
		"""Nothing is named after an install, after use, with only a new file time or with Windows line ends."""
		self.master("status")
		self.master("claim", "fixture")
		rc, out = self.master("kit-check")
		self.assertEqual((rc, out.strip()), (0, "kit-check: every kit file is as installed"))
		(self.dest / NAME).write_bytes(self.original.replace(b"\n", b"\r\n"))
		os.utime(self.dest / "VERSION", (1, 1))
		self.assertEqual(self.master("kit-check")[0], 0)
		self.assertNotIn("KIT FILES", self.session_start())

	def test_changes_are_named_and_put_back(self):
		"""Changed, missing and added files are named at check, session start and claim; restore saves the change first."""
		self.edit()
		(self.dest / "quotes-check.py").unlink()
		(self.dest / "extra.py").write_text("")
		rc, out = self.master("kit-check")
		self.assertEqual(rc, 1, out)
		for line in ("changed " + NAME, "missing quotes-check.py", "added extra.py"):
			self.assertIn(line, out)
		for text in (self.session_start(), self.master("claim", "fixture")[1]):
			self.assertIn("KIT FILES differ from the install: 1 changed, 1 missing, 1 added", text)
		rc, out = self.master("kit-restore", "--all", "--dry-run")
		self.assertEqual((rc, self.saved()), (0, []), out)
		self.assertNotEqual((self.dest / NAME).read_bytes(), self.original)
		rc, out = self.master("kit-restore", "session-master-kit/" + NAME, "quotes-check.py")
		self.assertEqual(rc, 0, out)
		self.assertEqual((self.dest / NAME).read_bytes(), self.original)
		self.assertTrue((self.dest / "quotes-check.py").is_file())
		self.assertEqual(self.saved(), [self.original + b"# own change\n"])
		rc, out = self.master("kit-check")
		self.assertEqual((rc, "added extra.py" in out, "changed" in out), (1, True, False), out)
		self.assertEqual(self.master("kit-restore", "nothing.py")[0], 1)

	def test_upgrade_saves_and_names_a_changed_file(self):
		"""The next install puts the kit's file back, after saving the change and naming it; the dry run only says so."""
		self.edit()
		out = self.install("--dry-run")
		self.assertIn("would replace your changed " + NAME, out)
		self.assertEqual(self.saved(), [])
		out = self.install()
		self.assertIn("your changed %s is saved as " % NAME, out)
		self.assertIn("plugin", out)
		self.assertEqual(self.saved(), [self.original + b"# own change\n"])
		self.assertEqual((self.dest / NAME).read_bytes(), self.original)
		self.assertEqual(self.master("kit-check")[0], 0)

	def test_newer_release_is_no_change(self):
		"""A file that a newer release changes is not taken for a change by the user."""
		newer = Path(self.p.tmp) / "newer" / "session-master-kit"
		tkit.copy_kit(str(newer))
		(newer / NAME).write_bytes(self.original + b"# next release\n")
		out = self.install(src=newer)
		self.assertNotIn("your changed", out)
		self.assertEqual(self.saved(), [])
		self.assertEqual(self.master("kit-check")[0], 0)

	def test_file_left_by_an_older_version_is_not_added(self):
		"""A file that only the installed older version had is not reported as added after the upgrade."""
		(self.dest / "left.py").write_text("")
		record = Path(tkit.kit_state(str(self.dest), self.p.env), "files.json")
		data = json.loads(record.read_text())
		data["files"]["left.py"] = data["files"][NAME]	# as the older version had recorded it
		record.write_text(json.dumps(data))
		self.install()
		self.assertEqual(self.master("kit-check")[0], 0)
		self.assertTrue((self.dest / "left.py").is_file())

	def test_other_version_is_said(self):
		"""A VERSION that does not match the record is named; it neither hides silently nor offers old originals."""
		(self.dest / "VERSION").write_text("1.0.0\n")
		self.assertIn("KIT FILES: VERSION says 1.0.0", self.session_start())
		self.assertEqual(self.master("kit-restore", "--all")[0], 1)

	def test_install_without_record_keeps_replaced_files(self):
		"""An installation of an older version has no record: every file that is replaced is kept, and there is no alarm before."""
		os.unlink(os.path.join(tkit.kit_state(str(self.dest), self.p.env), "files.json"))
		self.edit()
		self.assertNotIn("KIT FILES", self.session_start())
		out = self.install()
		self.assertIn("1 replaced file(s) are kept in", out)
		self.assertEqual(self.saved(), [self.original + b"# own change\n"])

	def state(self, name=""):
		"""The kit state folder, or NAME in it."""
		return Path(tkit.kit_state(str(self.dest), self.p.env), name)

	def rerecord(self, name):
		"""Enter NAME into the record, as an older version that shipped it would have."""
		data = json.loads(self.state("files.json").read_text())
		data["files"][name] = data["files"][NAME]
		self.state("files.json").write_text(json.dumps(data))

	def test_added_file_stays_reported_after_the_next_install(self):
		"""A file that somebody put into the kit is named after a reinstall too."""
		(self.dest / "smk/extra_mine.py").write_text("")
		self.install()
		self.install()
		rc, out = self.master("kit-check")
		self.assertEqual((rc, "added smk/extra_mine.py" in out), (1, True), out)

	def test_edited_or_removed_version_is_named_and_put_back(self):
		"""kit-check names a VERSION that differs; kit-restore VERSION puts it back, --all does not before that."""
		version = (self.dest / "VERSION").read_bytes()
		for damage in (lambda: (self.dest / "VERSION").write_text("9.9.9\n"), (self.dest / "VERSION").unlink):
			damage()
			rc, out = self.master("kit-check")
			self.assertEqual((rc, "VERSION says" in out), (1, True), out)
			self.assertEqual(self.master("kit-restore", "--all")[0], 1)
			self.assertEqual(self.master("kit-restore", NAME)[0], 1)
			rc, out = self.master("kit-restore", "VERSION")
			self.assertEqual(rc, 0, out)
			self.assertEqual((self.dest / "VERSION").read_bytes(), version)
			self.assertEqual(self.master("kit-check")[0], 0)

	def refused(self, *args):
		"""Run master.py ARGS: it says why in a line and no traceback -> output."""
		rc, out = self.master(*args)
		self.assertEqual((rc != 0, "Traceback" in out), (True, False), out)
		return out

	def test_damage_is_said_without_a_traceback(self):
		"""Lost or damaged originals, a folder in place of a file and a short row of the record."""
		self.edit()
		zipped = self.state("originals.zip")
		kept = zipped.read_bytes()
		zipped.unlink()
		self.refused("kit-restore", NAME)
		zipped.write_bytes(b"junk")
		self.refused("kit-restore", "--all")
		zipped.write_bytes(kept)
		(self.dest / NAME).unlink()
		(self.dest / NAME).mkdir()
		self.assertIn("folder stands", self.refused("kit-restore", "--all"))
		data = json.loads(self.state("files.json").read_text())
		data["files"][NAME] = data["files"][NAME][:2]
		self.state("files.json").write_text(json.dumps(data))
		self.assertIn("damaged", self.refused("kit-check"))
		self.refused("kit-restore", "--all")

	def test_damaged_original_is_not_written(self):
		"""An original that does not have the recorded content changes nothing."""
		self.edit()
		with zipfile.ZipFile(self.state("originals.zip"), "w") as archive:
			archive.writestr(NAME, b"other\n")
		self.assertIn("originals are damaged", self.refused("kit-restore", NAME))
		self.assertEqual((self.dest / NAME).read_bytes(), self.original + b"# own change\n")

	def test_no_restore_while_an_install_runs(self):
		"""The install lock or the marker of an unfinished install stops kit-restore; the start line stays silent."""
		self.edit()
		marker = self.state("install.pending")
		with open(marker, "a+") as held:
			held.write("upgrade")
			held.flush()
			self.assertNotIn("KIT FILES", self.session_start())
			self.assertIn("did not finish", self.refused("kit-restore", "--all"))
			fcntl.flock(held, fcntl.LOCK_EX)
			self.assertIn("is running", self.refused("kit-restore", "--all"))
		self.assertEqual((self.dest / NAME).read_bytes(), self.original + b"# own change\n")

	def test_shell_script_with_windows_line_ends_is_named(self):
		"""sh cannot run it, so it is a change."""
		name = sorted(json.loads(self.state("files.json").read_text())["files"].keys() & {p.relative_to(self.dest).as_posix() for p in self.dest.rglob("*.sh")})[0]
		(self.dest / name).write_bytes((self.dest / name).read_bytes().replace(b"\n", b"\r\n"))
		rc, out = self.master("kit-check")
		self.assertEqual((rc, "changed " + name in out), (1, True), out)

	def test_upgrade_saves_a_changed_file_that_left_the_kit(self):
		"""It is saved and named although the new version does not have it."""
		(self.dest / "left.py").write_text("mine\n")
		self.rerecord("left.py")
		newer = Path(self.p.tmp) / "newer" / "session-master-kit"
		tkit.copy_kit(str(newer))
		(newer / NAME).write_bytes(self.original + b"# next release\n")
		self.assertIn("your changed left.py is no longer in the kit", self.install("--dry-run", src=newer))
		self.assertIn("your changed left.py is saved as ", self.install(src=newer))
		self.assertEqual([f.read_text() for f in self.state().glob("replaced-*/left.py")], ["mine\n"])

	def test_upgrade_saves_an_added_file_that_it_overwrites(self):
		"""A file of the user's own that the new version ships under the same name."""
		newer = Path(self.p.tmp) / "newer" / "session-master-kit"
		tkit.copy_kit(str(newer))
		(newer / "smk/extra_mine.py").write_text("")
		(self.dest / "smk/extra_mine.py").write_text("# mine\n")
		out = self.install(src=newer)
		self.assertIn("your changed smk/extra_mine.py is saved as ", out)
		self.assertEqual([f.read_text() for f in self.state().glob("replaced-*/smk/extra_mine.py")], ["# mine\n"])

	def test_retired_template_is_removed_unless_changed(self):
		"""The gemini-cli hook template of 15.4.0 goes with the upgrade; a changed one stays and is named."""
		path = self.dest / "templates/hooks.gemini-cli.example.json"
		path.write_text(TEMPLATE_15_4)
		self.assertIn("moved away session-master-kit/templates/hooks.gemini-cli.example.json", self.install())
		self.assertFalse(path.exists())
		path.write_text(TEMPLATE_15_4 + "\n")
		out = self.install()
		self.assertTrue(path.exists())
		self.assertIn("templates/hooks.gemini-cli.example.json", out)


if __name__ == "__main__":
	unittest.main()

#!/usr/bin/env python3
"""Check installer previews and upgrade notices in temporary projects."""
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

master = tkit.load("master", register=True)
installer = master._submod("installer")


class InstallOutput(unittest.TestCase):
	"""Exercise both the preview and the copy without starting any services."""

	def setUp(self):
		"""Give each project a private state folder and a known hook provider."""
		project = tkit.temp_project()
		self.root = Path(project.proj)
		self.dest = self.root / tkit.KIT_FOLDER
		self.settings = self.root / ".claude" / "settings.json"
		for patch in (mock.patch.dict(os.environ, project.env, clear=True),
		              mock.patch.object(master, "session_provider", return_value="claude"),
		              mock.patch.object(installer, "running_processes")):
			patch.start()
			self.addCleanup(patch.stop)

	def install(self, dry=True, **options):
		"""Capture a successful noninteractive install or preview."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out), mock.patch("builtins.input", side_effect=AssertionError("unexpected prompt")):
			self.assertEqual(installer.install_kit(str(self.root), dry=dry, self_test=False, **options), 0)
		return out.getvalue()

	def test_removed_rollback(self):
		"""Reject the retired flag before considering any changes to the target."""
		from smk.cli import kit_commands
		err = io.StringIO()
		with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
			kit_commands.cmd_install("install", [str(self.root), "--rollback", "--dry-run"])
		self.assertEqual(caught.exception.code, 2)
		self.assertIn("--rollback was removed", err.getvalue())
		self.assertNotIn("missing or wrong", err.getvalue())
		self.assertFalse(self.dest.exists())

	def test_local_files(self):
		"""Preserve project rules, CRLF and private backup bytes across repeated installs."""
		path = self.root / ".gitignore"
		path.write_bytes(b"# local\r\ndocs/ledger.jsonl.flock")
		backup = tkit.write(str(self.settings) + ".bak", "private")
		self.assertIn("Would add to " + str(path), self.install())
		self.assertEqual(path.read_bytes(), b"# local\r\ndocs/ledger.jsonl.flock")
		self.install(dry=False)
		expected = (b"# local\r\ndocs/ledger.jsonl.flock\r\n/docs/ledger.jsonl.views.json\r\n"
		            b"/docs/model-quality.jsonl.flock\r\n/.claude/settings.json.bak\r\n/.claude/settings.json.bak.[0-9]*\r\n")
		self.assertEqual(path.read_bytes(), expected)
		self.assertNotIn("Added to " + str(path), self.install(dry=False))
		self.assertEqual(path.read_bytes(), expected)
		self.assertEqual(tkit.read(backup), "private")

	def test_custom_ignore(self):
		"""Escape pattern characters and omit files outside the project."""
		from smk.install.ledger_upgrade import Upgrade
		config = {"tooling": {"ledger_file": "local[1]/events"}, "model_quality": {"file": "../outside"}}
		upgrade = Upgrade(self.root, self.dest, config, self.root / "private")
		path = self.root / ".gitignore"
		with contextlib.redirect_stdout(io.StringIO()):
			installer._ignore_local_files(self.root, True, upgrade)
			self.assertFalse(path.exists())
			installer._ignore_local_files(self.root, False, upgrade)
		rules = tkit.read(path).splitlines()
		self.assertIn(r"/local\[1]/events.flock", rules)
		self.assertIn(r"/local\[1]/events.views.json", rules)
		self.assertNotIn("outside", tkit.read(path))

	def test_linked_ignore(self):
		"""Do not append project rules through a link."""
		path = self.root / ".gitignore"
		other = tkit.write(self.root / "private", "keep")
		try:
			path.symlink_to(other)
		except OSError as ex:
			self.skipTest(str(ex))
		with contextlib.redirect_stderr(io.StringIO()) as err:
			self.install(dry=False)
		self.assertIn("cannot update " + str(path), err.getvalue())
		self.assertTrue(path.is_symlink())
		self.assertEqual(tkit.read(other), "keep")

	def test_upgrade(self):
		"""List each retired path in both passes and discard temporary recovery files."""
		from smk.install import retired
		current = installer._kit_version(master.KIT_DIR)
		previous = "%d.0.0" % (installer._version_tuple(current)[0] - 1)
		guide = self.dest / ("UPGRADE-%s-%s.md" % (previous, current))
		tkit.write(self.dest / "VERSION", previous)
		log = tkit.write(self.root / "docs" / "smk-upgrade-log.md", "history")
		paths = ("first.py", "second.py", "old/a.py", "old/b.py")
		hashes = {rel: (installer._sha256(tkit.write(self.dest / rel, rel)),) for rel in paths}
		tkit.write(self.dest / "edited.py", "local")
		hashes["edited.py"] = hashes["first.py"]
		legacy = Path(installer._previous_dir(str(self.root), str(self.dest), legacy=True))
		backup = tkit.write(legacy / "manifest.json", "saved")
		with mock.patch.dict(retired.RETIRED, hashes, clear=True):
			preview = self.install()
			self.assertFalse(guide.exists())
			self.assertIn("would write " + str(guide), preview)
			self.assertIn("without --dry-run", preview)
			self.assertEqual(installer._kit_version(self.dest), previous)
			self.assertTrue(all((self.dest / rel).is_file() for rel in paths))
			result = self.install(dry=False)
		for text, verb in ((preview, "would move away"), (result, "moved away")):
			self.assertIn("without prompting", text)
			self.assertIn(str(guide), text)
			self.assertIn("Upgrade from %s to %s" % (previous, current), text)
			self.assertIn("unchanged by the installer): " + str(log), text)
			self.assertNotIn("would convert", text)
			moves = [line.split(" (retired")[0] for line in text.splitlines() if line.startswith(verb + " ")]
			self.assertCountEqual(moves, [verb + " " + tkit.KIT_FOLDER + "/" + rel for rel in paths])
		self.assertEqual(installer._kit_version(self.dest), current)
		self.assertEqual(tkit.read(log), "history")
		self.assertEqual(tkit.read(self.dest / "edited.py"), "local")
		store = Path(installer._previous_dir(str(self.root), str(self.dest)))
		for rel in paths:
			self.assertFalse((self.dest / rel).exists())
		self.assertFalse(store.exists())
		self.assertEqual(tkit.read(backup), "saved")
		self.assertTrue(guide.is_file())
		self.assertNotIn(guide.name, installer.kit_payload(str(self.dest)))
		self.assertNotIn("Upgrade notes", self.install(dry=False, prune=True))
		self.assertTrue(guide.is_file())

	def test_release_range(self):
		"""Keep complete migration blocks and behaviour changes across numeric version boundaries."""
		source = self.root / "source" / tkit.KIT_FOLDER
		for folder in (source, source.parent):
			tkit.write(folder / "VERSION", "2.0.0")
		tkit.write(source.parent / "CHANGELOG.md", """## Unreleased
- Future work
## 2.0.1
- Later patch
## 2.0.0 - 2020-03-01
### Upgrading from 1.10
- Keep the old hooks.
  Check every saved setting.

#### Additional steps
1. Update the launcher.
### Breaking changes
- Remove the legacy switch.
### Changed
- New default for retries.
## 1.10.0
### Added
- The first claim writes a project name.
### Upgrading from 1.9
- Review the chosen name.
### Fixed
- Preserve local hook settings.
## 1.9.1
- The timeout now defaults to ten seconds.
## 1.9.0
- Previous release
""")
		out = io.StringIO()
		guide = self.dest / "UPGRADE-1.9.0-2.0.0.md"
		with mock.patch.object(master, "KIT_DIR", str(source)), contextlib.redirect_stdout(out):
			installer._upgrade_notes(str(self.root), "1.9.0", False)
		notes = tkit.read(guide)
		for expected in ("Upgrading from 1.9", "Upgrading from 1.10", "Check every saved setting.", "Update the launcher.",
		                 "Remove the legacy switch.", "New default", "first claim", "Preserve local", "timeout now"):
			self.assertIn(expected, notes)
		self.assertLess(notes.index("Upgrading from 1.9"), notes.index("Upgrading from 1.10"))
		self.assertLess(notes.index("1.9.1"), notes.index("## 1.10.0\n"))
		for excluded in ("Future work", "Later patch", "Previous release"):
			self.assertNotIn(excluded, notes)
		lines = out.getvalue().splitlines()
		self.assertIn(str(guide), lines[0])
		self.assertIn(len(lines[1:]), (3, 4, 5))
		self.assertIn("Remove the legacy switch.", out.getvalue())
		self.assertIn("first claim", out.getvalue())
		self.assertNotIn("Check every saved setting.", out.getvalue())
		self.assertNotIn("###", out.getvalue())

	def test_blocking_hook_requirements(self):
		"""Show the full requirement before ordinary highlights whenever its release is crossed."""
		source = self.root / "source" / tkit.KIT_FOLDER
		tkit.write(source.parent / "CHANGELOG.md", "\n".join(
			"## %s\n### Breaking changes\n- Retire option %s." % (version, version)
			for version in ("12.5.0", "12.3.2", "12.3.1", "12.3.0", "12.2.1")))
		headline = ("12.4.0  Action required: code, test and full-rules briefs now require a STOP AFTER: line "
		            "(configurable via brief_hook.require_stop_after)")
		for previous, current, dry, required in (("12.2.0", "12.4.0", True, True),
		                                       ("12.2.0", "12.5.0", False, True),
		                                       ("12.4.0", "12.5.0", True, False),
		                                       ("12.2.0", "12.3.2", True, False)):
			with self.subTest(previous=previous, current=current, dry=dry):
				for folder in (source, source.parent):
					tkit.write(folder / "VERSION", current)
				out = io.StringIO()
				with mock.patch.object(master, "KIT_DIR", str(source)), contextlib.redirect_stdout(out):
					installer._upgrade_notes(str(self.root), previous, dry)
				self.assertEqual(out.getvalue().count(headline), int(required))
				if required:
					self.assertLess(out.getvalue().index(headline), out.getvalue().index("Retire option"))

	def test_existing_notes(self):
		"""Preserve local edits and skip downgrades and invalid version names."""
		source = self.root / "source" / tkit.KIT_FOLDER
		tkit.write(source / "VERSION", "2.0.0")
		path = tkit.write(self.dest / "UPGRADE-1.0.0-2.0.0.md", "local notes")
		out = io.StringIO()
		with mock.patch.object(master, "KIT_DIR", str(source)), contextlib.redirect_stdout(out):
			for previous in ("3.0.0", "1.0.0/other", "?"):
				installer._upgrade_notes(str(self.root), previous, False)
			self.assertEqual(out.getvalue(), "")
			installer._upgrade_notes(str(self.root), "1.0.0", False)
		self.assertIn("keeping existing file", out.getvalue())
		self.assertEqual(tkit.read(path), "local notes")

	def test_notes_write_failure(self):
		"""Warn when the guide cannot be saved without reporting a successful write."""
		out, err = io.StringIO(), io.StringIO()
		with mock.patch.object(installer, "_atomic_write", side_effect=OSError("read only")):
			with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
				installer._upgrade_notes(str(self.root), "0.0.1", False)
		self.assertIn("could not save upgrade notes", err.getvalue())
		self.assertNotIn("Upgrade notes:", out.getvalue())
		self.assertFalse(self.dest.exists())

	def test_packaged_upgrade(self):
		"""Read the wheel's versioned changelog and report missing data without inventing changes."""
		source = self.root / "package" / "session_master_kit"
		data = self.root / "share" / tkit.KIT_FOLDER
		tkit.write(source / "VERSION", "2.0.0")
		tkit.write(data / "VERSION", "2.0.0")
		tkit.write(data / "CHANGELOG.md", "## 2.0.0\n### Changed\n- Use the new default.")
		out = io.StringIO()
		with mock.patch.object(master, "KIT_DIR", str(source)), mock.patch.object(sys, "prefix", str(self.root)), contextlib.redirect_stdout(out):
			installer._upgrade_notes(str(self.root), "1.0.0", False)
			self.assertEqual(len(out.getvalue().splitlines()), 4)
			tkit.write(data / "VERSION", "1.0.0")
			installer._upgrade_notes(str(self.root), "1.1.0", False)
		self.assertIn("Use the new default.", tkit.read(self.dest / "UPGRADE-1.0.0-2.0.0.md"))
		self.assertNotIn("Use the new default.", tkit.read(self.dest / "UPGRADE-1.1.0-2.0.0.md"))
		self.assertIn("CHANGELOG.md in the kit checkout", out.getvalue())
		self.assertNotIn("smk-upgrade-log.md", out.getvalue())

	def test_hooks(self):
		"""Offer a template only when no settings were checked, and leave setup to its own preview."""
		out = self.install()
		self.assertIn("Claude example", out)
		self.assertNotIn("Upgrade notes", out)
		tkit.write(self.settings, "{}")
		out = self.install()
		self.assertEqual(out.count("--provider claude"), 1)
		self.assertNotIn("Claude example", out)
		self.assertNotIn("hooks: complete", out)
		self.assertEqual(tkit.read(self.settings), "{}")
		out = self.install(report_hooks=False)
		self.assertNotIn("Claude example", out)
		self.assertNotIn("without prompting", out)
		template = installer._PM.provider("claude").hook_template("claude")
		tkit.write(self.settings, tkit.read(Path(master.KIT_DIR) / "templates" / ("hooks.%s.example.json" % template)))
		out = self.install()
		self.assertIn("hooks: complete", out)
		self.assertNotIn("Claude example", out)

	def test_failed_removal(self):
		"""A failed removal must not also be reported as a successful move."""
		out, err = io.StringIO(), io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
			installer._remove_retired(str(self.dest), ["absent.py"])
		self.assertIn("absent.py stays", err.getvalue())
		self.assertNotIn("moved away", out.getvalue())


if __name__ == "__main__":
	unittest.main()

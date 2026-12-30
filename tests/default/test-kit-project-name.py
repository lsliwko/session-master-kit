#!/usr/bin/env python3
"""First-claim project names, configuration precedence and safe persistence."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
SOURCE_KIT = ROOT / "session-master-kit"
P = tkit.load_path("project_name_providers", Path(tkit.kit_path("providers", folder=SOURCE_KIT)))


class ProjectName(unittest.TestCase):
	"""Use temporary project folders and local Git config fixtures."""

	def setUp(self):
		"""Create an isolated project and its settings folder."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.temp = Path(temp.name)
		self.project = self.temp / "field-notes"
		self.kit = self.project / "session-master-kit"
		self.kit.mkdir(parents=True)
		self.settings = self.kit / "session-master-config.json"

	def store(self, kit=None):
		"""Run the same settings initializer as the claim command."""
		return P.store_project_name(str(self.project), str(kit or self.kit))

	def remote(self, url):
		"""Write local Git metadata, with origin after another remote."""
		git = self.project / ".git"
		git.mkdir()
		(git / "config").write_text('[remote "other"]\n\turl = other-project.git\n'
		                           '[remote "origin"]\n\turl = ' + url, encoding="utf-8")

	def test_readme_heading_preserves_json5_format(self):
		"""Prefer the first real heading and keep BOM, CRLF, comments and existing keys."""
		self.remote("https://example.test/team/remote-project.git")
		(self.project / "README.md").write_text('```md\n# Example\n```\n'
		    '## 🚀 **Signal Desk** [![Build](badge.svg)](checks) | ###\n# Later\n', encoding="utf-8")
		original = b"\xef\xbb\xbf// keep\r\n{\r\n\t// note\r\n\tanswer: 42,\r\n}\r\n"
		self.settings.write_bytes(original)
		self.assertEqual(self.store(), ("Signal Desk", str(self.settings)))
		self.assertEqual(self.settings.read_bytes(), original.replace(b"{", b'{\r\n\t"schema": 1,\r\n\t"project_name": "Signal Desk",', 1))
		self.assertEqual(P.load_config(str(self.project)), {"project_name": "Signal Desk", "answer": 42})

	def test_remote_name(self):
		"""Use the origin repository slug when the README heading has only badge markup."""
		(self.project / "README.md").write_text("![Build][badge]\n================\n", encoding="utf-8")
		self.remote('"host:team/remote_notes.git" # comment')
		self.assertEqual(self.store(), ("Remote Notes", str(self.settings)))
		self.assertEqual(json.loads(self.settings.read_bytes()), {"schema": 1, "project_name": "Remote Notes"})

	def test_worktree_remote_name(self):
		"""A linked checkout uses its repository's common Git configuration."""
		common = self.temp / "repo" / ".git"
		worktree = common / "worktrees" / "branch"
		worktree.mkdir(parents=True)
		(worktree / "commondir").write_text("../..\n", encoding="utf-8")
		(common / "config").write_text('[remote "upstream"]\nurl = https://example.test/org/shared_docs.git\n', encoding="utf-8")
		(self.project / ".git").write_text("gitdir: ../repo/.git/worktrees/branch\n", encoding="utf-8")
		self.assertEqual(self.store(), ("Shared Docs", str(self.settings)))

	def test_folder_name_in_legacy_file(self):
		"""Use the folder label and add it to the existing legacy settings file."""
		legacy = self.project / P.default_project_dir() / "session-master.json"
		legacy.parent.mkdir()
		legacy.write_bytes(b'{"answer":42}')
		self.assertEqual(self.store(), ("Field Notes", str(legacy)))
		self.assertEqual(legacy.read_bytes(), b'{"schema":1,"project_name":"Field Notes","answer":42}')
		self.assertFalse(self.settings.exists())

	def test_set_value_kept(self):
		"""An explicit project_name, even null, prevents a write across settings locations."""
		legacy = self.project / P.default_project_dir() / "session-master.json"
		legacy.parent.mkdir()
		self.settings.write_bytes(b'{"answer":42}')
		for value in (b'"My Custom Name"', b"null"):
			original = b'{"project_name": ' + value + b'}\n'
			legacy.write_bytes(original)
			self.assertIsNone(self.store())
			self.assertEqual(legacy.read_bytes(), original)
			self.assertEqual(self.settings.read_bytes(), b'{"answer":42}')

	def test_invalid_settings_untouched(self):
		"""Malformed files and top-level arrays stay byte-for-byte intact."""
		for content in (b'{"answer":', b"[]\n", b"\xff"):
			self.settings.write_bytes(content)
			self.assertIsNone(self.store())
			self.assertEqual(self.settings.read_bytes(), content)

	def test_unwritable_settings_untouched(self):
		"""An atomic replace denied by the filesystem leaves the settings and directory intact."""
		original = b'{"answer": 42}\n'
		self.settings.write_bytes(original)
		with mock.patch.object(tkit.project_module("config").PC, "replace_atomic", side_effect=PermissionError("read-only location")) as replace:
			self.assertIsNone(self.store())
		replace.assert_called_once()
		self.assertEqual(self.settings.read_bytes(), original)
		self.assertEqual(list(self.kit.iterdir()), [self.settings])

	def test_foreign_kit_settings_untouched(self):
		"""A shared kit used by a temporary project keeps its own settings file intact."""
		foreign = self.temp / "shared-kit"
		foreign.mkdir()
		settings = foreign / self.settings.name
		settings.write_bytes(b'{"answer":42}')
		self.assertIsNone(self.store(foreign))
		self.assertEqual(settings.read_bytes(), b'{"answer":42}')
		self.assertFalse(self.settings.exists())

	def claim_fixture(self):
		"""Give the temporary installation its own session and machine state."""
		shutil.copytree(SOURCE_KIT, self.kit, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
			".state", "__pycache__", "plugins", "briefs", *P.CONFIG_NAMES))
		env = {key: value for key, value in os.environ.items() if not key.startswith(
			("SESSION_MASTER", "MASTER_", "CLAUDE", "CODEX", "GEMINI", "SMK_"))}
		env.update(SESSION_MASTER_DIR=str(self.temp / "state"), SESSION_MASTER_PID=str(os.getpid()),
		           HOME=str(self.temp), USERPROFILE=str(self.temp), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		           MASTER_NO_PLUGINS="1", SESSION_MASTER_STATE_ROOT=str(self.temp / "root"))
		cmd = [sys.executable, "-I", "-X", "utf8", str(self.kit / "master.py")]
		return cmd, env

	def test_claim_prints_name_once(self):
		"""Read-only commands leave settings absent, the first claim writes, and a repeat keeps the label."""
		cmd, env = self.claim_fixture()
		subprocess.run(cmd + ["version"], cwd=self.project, env=env, capture_output=True, check=True)
		self.assertFalse(self.settings.exists())
		for count in (1, 0):
			run = subprocess.run(cmd + ["claim", "test"], cwd=self.project, env=env, capture_output=True, encoding="utf-8")
			self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
			self.assertEqual(run.stdout.count("Stored project name"), count, run.stdout)
			if count:
				self.assertIn("Stored project name 'Field Notes'. Change project_name in %s." % self.settings, run.stdout)
		self.assertEqual(json.loads(self.settings.read_bytes()), {"schema": 1, "project_name": "Field Notes"})

	def test_upgrade_with_live_master(self):
		"""An upgrade changes the displayed version immediately and leaves legacy settings intact on claim."""
		cmd, env = self.claim_fixture()
		legacy = self.kit / "session-master.json"
		original = b'{"answer":42}\r\n'
		legacy.write_bytes(original)
		(self.project / "README.md").write_bytes(b"# Obsolete title\n")
		version = self.kit / "VERSION"
		version.write_bytes(b"0.0.1\n")

		def run(argv):
			"""Run a command in this project and include its diagnostics on failure."""
			result = subprocess.run(argv, cwd=self.project, env=env, capture_output=True, encoding="utf-8")
			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
			return result.stdout

		run(cmd + ["claim", "test"])
		run([sys.executable, "-IB", str(SOURCE_KIT / "installer.py"), "install", str(self.project), "--no-self-test"])
		current = (SOURCE_KIT / "VERSION").read_text().strip()
		self.assertEqual(version.read_text().strip(), current)
		self.assertIn("kit " + current + ",", run(cmd + ["machine"]))
		self.assertEqual(json.loads(run(cmd + ["machine", "--json"]))["masters"][0]["kit"], current)
		record = self.temp / "root" / "machine" / "masters.json"
		self.assertEqual(json.loads(record.read_bytes())["masters"][0]["kit"], "0.0.1")
		self.assertNotIn("Stored project name", run(cmd + ["claim", "test"]))
		self.assertEqual(legacy.read_bytes(), original)
		self.assertFalse(self.settings.exists())


if __name__ == "__main__":
	unittest.main()

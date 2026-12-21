#!/usr/bin/env python3
"""Check the project icon search and its saving as dashboard.favicon on a first install."""
import contextlib
import io
import os
import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

master = tkit.load("master", register=True)
installer = master._submod("installer")
from smk.install import favicon  # noqa: E402
from smk.project import config as project_config  # noqa: E402


def png(size, height=None):
	"""Return a minimal PNG header of SIZE x HEIGHT pixels (the search reads only the header)."""
	ihdr = struct.pack(">IIBBBBB", size, height or size, 8, 6, 0, 0, 0)
	return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))


def ico(size):
	"""Return an ICO header with one SIZE x SIZE image."""
	return b"\x00\x00\x01\x00\x01\x00" + bytes([size % 256, size % 256]) + b"\x00" * 14


SVG = b"<svg xmlns='http://www.w3.org/2000/svg'/>"


class Search(unittest.TestCase):
	"""The search on its own."""

	def setUp(self):
		"""Use an empty project folder."""
		self.root = Path(tkit.temp_project().proj)

	def put(self, rel, data):
		"""Write DATA to the project-relative path REL."""
		path = self.root / rel
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(data)
		return path

	def test_favicon_found(self):
		"""A favicon in a usual place is the clear winner and is reported with forward slashes."""
		self.put("public/img/favicon.ico", ico(32))
		self.assertEqual(favicon.find(self.root)[0], "public/img/favicon.ico")

	def test_order(self):
		"""Favicon files beat logos, logos in the root beat deeper ones, square sizes beat odd ones, SVG beats PNG."""
		self.put("src/deep/logo.png", png(64))
		self.put("docs/logo.png", png(64))
		self.assertEqual(favicon.find(self.root)[0], "docs/logo.png")
		self.put("logo.png", png(64))
		self.assertEqual(favicon.find(self.root)[0], "logo.png")
		self.put("assets/favicon.png", png(32))
		self.assertEqual(favicon.find(self.root)[0], "assets/favicon.png")
		self.put("assets/favicon.svg", SVG)
		choice, found = favicon.find(self.root)
		self.assertEqual((choice, found[:2]), ("assets/favicon.svg", ["assets/favicon.svg", "assets/favicon.png"]))

	def test_sizes(self):
		"""A square 32 to 512 px picture beats a wide or huge one of the same name tier."""
		self.put("a/logo.png", png(1024))
		self.put("b/logo.png", png(200, 100))
		self.put("c/logo.png", png(128))
		self.assertEqual(favicon.find(self.root)[0], "c/logo.png")

	def test_skipped(self):
		"""Dependency, build, hidden, backup, kit folders and unreadable pictures are ignored."""
		for rel in ("node_modules/x/favicon.ico", ".git/favicon.ico", "build/favicon.ico", "venv/logo.png", "my-bak/logo.png",
		            "session-master-kit/favicon.ico", "backups/favicon.png"):
			self.put(rel, ico(32) if rel.endswith("ico") else png(64))
		self.put("broken/favicon.png", b"not a picture")
		self.put("huge/favicon.png", png(64) + b"0" * 300000)
		self.assertEqual(favicon.find(self.root), (None, []))

	def test_links(self):
		"""A link out of the project is not followed; a link to a folder is not entered."""
		other = Path(tkit.temp_project().proj)
		(other / "favicon.png").write_bytes(png(64))
		try:
			os.symlink(other / "favicon.png", self.root / "favicon.png")
			os.symlink(other, self.root / "linked")
		except (OSError, NotImplementedError):
			self.skipTest("no symbolic links")
		self.assertEqual(favicon.find(self.root), (None, []))

	def test_limits(self):
		"""Folders below the depth limit and entries beyond the count limit are not searched."""
		self.put("a/b/c/d/e/f/g/favicon.png", png(64))
		self.assertEqual(favicon.find(self.root)[0], None)
		self.put("z/favicon.png", png(64))
		with mock.patch.object(favicon, "MAX_ENTRIES", 2):
			self.assertEqual(favicon.find(self.root)[0], None)
		self.assertEqual(favicon.find(self.root)[0], "z/favicon.png")

	def test_tie_and_none(self):
		"""Equal candidates and no candidate give no choice; the listing is sorted."""
		self.assertEqual(favicon.find(self.root), (None, []))
		self.put("src/one/icon.png", png(64))
		self.put("src/two/icon.png", png(64))
		self.assertEqual(favicon.find(self.root), (None, ["src/one/icon.png", "src/two/icon.png"]))

	def test_same_result(self):
		"""Repeated searches agree."""
		for rel in ("a/logo.png", "b/logo.png", "favicon.ico"):
			self.put(rel, png(64) if rel.endswith("png") else ico(16))
		self.assertEqual(favicon.find(self.root), favicon.find(self.root))

	def test_windows_paths(self):
		"""Settings use forward slashes whatever the system separator."""
		self.assertEqual(favicon._posix("public\\img\\favicon.ico"), "public/img/favicon.ico")


class Install(unittest.TestCase):
	"""The first install, a repeated one and the preview."""

	def setUp(self):
		"""Give the project a private state folder."""
		project = tkit.temp_project()
		self.root = Path(project.proj)
		self.config = self.root / tkit.KIT_FOLDER / "session-master-config.json"
		for patch in (mock.patch.dict(os.environ, project.env, clear=True),
		              mock.patch.object(master, "session_provider", return_value="claude"),
		              mock.patch.object(installer, "running_processes")):
			patch.start()
			self.addCleanup(patch.stop)

	def install(self, dry=False):
		"""Run a noninteractive install or preview and return its output."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			self.assertEqual(installer.install_kit(str(self.root), dry=dry, self_test=False), 0)
		return out.getvalue()

	def value(self):
		"""Return the saved favicon setting or None."""
		if not self.config.is_file():
			return None
		return (project_config.json5_load(str(self.config)).get("dashboard") or {}).get("favicon")

	def test_saved_on_first_install_only(self):
		"""The first install saves the winner; an upgrade or repeat changes nothing."""
		(self.root / "public").mkdir()
		(self.root / "public" / "favicon.png").write_bytes(png(64))
		out = self.install()
		self.assertEqual(self.value(), "public/favicon.png")
		self.assertIn("public/favicon.png saved as dashboard.favicon", out)
		(self.root / "favicon.svg").write_bytes(SVG)
		self.config.write_text('{ dashboard: { favicon: "mine.png" } }\n')
		self.install()
		self.assertEqual(self.value(), "mine.png")
		self.config.write_text("{}\n")
		(self.root / tkit.KIT_FOLDER / "VERSION").write_text("0.0.1\n")
		self.install()
		self.assertIsNone(self.value())

	def test_existing_value_and_settings_kept(self):
		"""An existing setting and the comments of an existing file stay."""
		(self.root / "favicon.svg").write_bytes(SVG)
		self.config.parent.mkdir(parents=True)
		self.config.write_text('// mine\n{\n\tproject_name: "X",\n}\n')
		self.install()
		self.assertEqual(self.value(), "favicon.svg")
		text = self.config.read_text()
		self.assertIn("// mine", text)
		self.assertIn('project_name: "X"', text)

	def test_preset_not_replaced(self):
		"""A value set before the first install is never replaced."""
		(self.root / "favicon.svg").write_bytes(SVG)
		self.config.parent.mkdir(parents=True)
		self.config.write_text('{ dashboard: { favicon: "mine.png" } }\n')
		self.assertNotIn("saved as", self.install())
		self.assertEqual(self.value(), "mine.png")

	def test_dry_run(self):
		"""The preview names the choice and writes nothing."""
		(self.root / "favicon.ico").write_bytes(ico(32))
		self.assertIn("would save favicon.ico as dashboard.favicon", self.install(dry=True))
		self.assertFalse((self.root / tkit.KIT_FOLDER).exists())

	def test_no_icon_and_ties(self):
		"""Nothing found or an unclear choice saves nothing and prints the setting to use."""
		out = self.install()
		self.assertIn("no project icon found", out)
		self.assertIn("dashboard", out)
		self.assertIsNone(self.value())

	def test_ambiguous(self):
		"""Equal candidates are listed, none is saved."""
		for name in ("a", "b"):
			(self.root / "src" / name).mkdir(parents=True)
			(self.root / "src" / name / "logo.png").write_bytes(png(64))
		out = self.install()
		self.assertIn("src/a/logo.png, src/b/logo.png", out)
		self.assertIsNone(self.value())

	def test_unreadable_folder(self):
		"""A folder that cannot be listed never fails the install."""
		(self.root / "favicon.png").write_bytes(png(64))
		real = os.scandir
		def scandir(path):
			"""Fail for the locked folder and list every other folder normally."""
			if str(path).endswith("locked"):
				raise PermissionError(path)
			return real(path)
		(self.root / "locked").mkdir()
		with mock.patch.object(favicon.os, "scandir", scandir):
			self.install()
		self.assertEqual(self.value(), "favicon.png")


if __name__ == "__main__":
	unittest.main()

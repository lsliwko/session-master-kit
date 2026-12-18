"""Offline ZIP preflight with an inert payload, synthetic URL and stub installer."""
import contextlib
import hashlib
import io
import zipfile
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
project = tempfile.TemporaryDirectory()
os.environ.update(SESSION_MASTER_PROJECT_DIR=project.name, SESSION_MASTER_DIR=project.name, MASTER_NO_PLUGINS="1")

import kit_cli as cli

MASTER = "archive/session-master-kit/master.py"
SECRET = "fixture-secret-38"


class Updates(unittest.TestCase):
	"""Keep download and installer activity inside the test fixture."""

	def setUp(self):
		"""Generate a fresh archive and prevent installer execution in every case."""
		self.path = Path(project.name) / (SECRET + ".zip")
		self.archive()
		env = patch.dict(os.environ, SESSION_MASTER_UPDATE_URL=self.path.as_uri())
		env.start()
		self.addCleanup(env.stop)
		os.environ.pop("SESSION_MASTER_UPDATE_SHA256", None)
		stub = patch.object(cli.subprocess, "call", return_value=7)
		self.install = stub.start()
		self.addCleanup(stub.stop)

	def archive(self, *others):
		"""Write fixture data with optional extra members."""
		with zipfile.ZipFile(self.path, "w", compression=zipfile.ZIP_DEFLATED) as z:
			z.writestr(MASTER, "fixture data")
			for item in others:
				z.writestr(item, "extra")

	def update(self, expected, *args):
		"""Check status and ensure neither URL nor exception details are printed."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
			code = cli.cmd_update(["--dir", project.name, *args])
		self.assertNotIn(SECRET, out.getvalue())
		self.assertEqual(code, expected, out.getvalue())
		if expected != 7:
			self.install.assert_not_called()
		return out.getvalue()

	def test_digest(self):
		"""Check digest syntax and trusted pins before parsing. Explicit options take precedence."""
		digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
		os.environ["SESSION_MASTER_UPDATE_SHA256"] = "0" * 64
		with patch.object(cli.zipfile, "ZipFile") as parser:
			self.assertIn("mismatch", self.update(1))
			self.assertIn("64 hexadecimal", self.update(1, "--sha256", SECRET))
			parser.assert_not_called()
		self.update(0, "--sha256", digest, "--dry-run")
		self.update(7, "--sha256", digest.upper())
		self.install.assert_called_once()
		self.assertFalse(Path(self.install.call_args[0][0][2]).exists())

	def test_limits(self):
		"""Check stream bytes, file count, individual and aggregate expansion before dispatch."""
		self.archive("archive/data")
		for name, limit in (("MAX_DOWNLOAD", self.path.stat().st_size - 1), ("MAX_MEMBERS", 1),
		                    ("MAX_MEMBER", 11), ("MAX_EXPANDED", 16)):
			with self.subTest(name=name), patch.object(cli, name, limit):
				self.update(1)

	def test_actual_size(self):
		"""Reject a member stream that returns more than its declared size."""
		with patch.object(zipfile.ZipFile, "open", return_value=io.BytesIO(b"x" * 13)):
			self.assertIn("too large", self.update(1))

	def test_members(self):
		"""Reject aliases, escapes, links and multiple installer roots."""
		link = zipfile.ZipInfo("archive/link")
		link.external_attr = 0o120777 << 16
		for item in ("../outside", "/root", "C:/root", "dir\\name", "dir/./x", MASTER.upper(), "second/" + MASTER, link):
			with self.subTest(name=item):
				self.archive(item)
				self.update(1)

	def test_url(self):
		"""Credential-bearing URLs are only passed to a fake opener, including the error path."""
		os.environ["SESSION_MASTER_UPDATE_URL"] = "https://user:%s@example.invalid/?key=%s" % (SECRET, SECRET)
		with patch.object(cli.PC, "urlopen_https", side_effect=[OSError(SECRET), io.BytesIO(self.path.read_bytes())]):
			self.update(1)
			self.update(0, "--dry-run")


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1], verbosity=2)

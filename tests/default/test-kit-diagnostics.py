"""Offline developer diagnostics with local inputs and simulated CI responses."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zipfile
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_summary as ci  # noqa: E402
import preflight as pf  # noqa: E402
sys.path.pop(0)


class Diagnostics(unittest.TestCase):
	"""Run without test processes, installed projects or network access."""

	def setUp(self):
		"""Create an isolated directory and capture diagnostic output."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.output = io.StringIO()
		capture = redirect_stdout(self.output)
		capture.__enter__()
		self.addCleanup(capture.__exit__, None, None, None)

	def test_release_version(self):
		"""Require the checkout's README and first released heading to match VERSION."""
		pf.check_release_version(pf.ROOT)

	def test_release_drift(self):
		"""Reject a stale first release even when a later heading matches VERSION."""
		(self.root / "VERSION").write_bytes(b"2.0.0\n")
		readme = self.root / "README.md"
		readme.write_bytes(b"**Version 1.0.0**\n")
		changelog = self.root / "CHANGELOG.md"
		release = b"## 2.0.0 - 2025-01-01\n"
		changelog.write_bytes(b"## Unreleased\n## 3.0.0 - 2025-02-01\n" + release)
		with self.assertRaisesRegex(ValueError, "CHANGELOG.md"):
			pf.check_release_version(self.root, update_readme=True)
		changelog.write_bytes(release)
		with self.assertRaisesRegex(ValueError, "README.md"):
			pf.check_release_version(self.root)
		self.assertEqual(readme.read_bytes(), b"**Version 1.0.0**\n")

	def test_inventory_and_resume(self):
		"""Reuse only intact successful runs with matching inputs."""
		root = self.root / "source"
		for name in pf.TREES:
			(root / name).mkdir(parents=True)
		(root / "VERSION").write_bytes(b"2.0.0\n")
		(root / "CHANGELOG.md").write_bytes(b"## Unreleased\n\n## 2.0.0 - 2025-01-01\n")
		(root / "README.md").write_bytes(b"**Version 1.0.0** [Manual](manual.md)\r\n")
		file = root / "tests/test.py"
		file.write_bytes(b"one")
		args = SimpleNamespace(out=self.root / "out", pack=["smoke"], runner=None, timeout=10, resume=True)

		def execute(argv, log, timeout):
			"""Write a successful smoke summary without starting a process."""
			log.write_bytes(b"smoke: 1 PASS, 0 FAIL, 0 SKIP (0s)\n")
			return 0

		with patch.object(pf, "ROOT", root), patch.object(pf, "execute", side_effect=execute) as run:
			self.assertEqual(pf.run(args), 0)
			self.assertEqual((root / "README.md").read_bytes(), b"**Version 2.0.0** [Manual](manual.md)\r\n")
			file.touch()
			(root / "benchmark/.cache").mkdir()
			(root / "benchmark/.cache/generated").write_bytes(b"ignored")
			self.assertEqual(pf.run(args), 0)
			self.assertEqual(run.call_count, 1)
			file.write_bytes(b"two")
			pf.run(args)
			self.assertEqual(run.call_count, 2)
			(args.out / "smoke.log").write_bytes(b"partial")
			pf.run(args)
			self.assertEqual(run.call_count, 3)
			args.runner = '["example", "one argument"]'
			pf.run(args)
			self.assertEqual(run.call_args.args[0], ["example", "one argument", "smoke"])
			run.side_effect = lambda *a: 1
			args.resume = False
			self.assertEqual(pf.run(args), 1)
			args.resume = True
			self.assertEqual(pf.run(args), 1)
			with patch.object(pf, "fingerprint", side_effect=["before", "after"]), self.assertRaises(ValueError):
				pf.run(args)
			self.assertFalse((args.out / "smoke.json").exists())

	def test_device_receipts(self):
		"""Keep one log and verdict per target, and propagate failure from any device."""
		args = SimpleNamespace(out=self.root / "out", pack=["smoke"], runner=None, timeout=10, resume=False,
		                       jobs=2, device_runner=['["one"]', '["two"]'])
		def execute(argv, log, timeout):
			"""Simulate two independent targets and one local pack."""
			log.write_text("smoke: 1 PASS, 0 FAIL, 0 SKIP\n", encoding="utf-8")
			return int(argv[0] == "two")
		with patch.object(pf, "execute", side_effect=execute), patch.object(pf, "fingerprint", return_value="same"):
			self.assertEqual(pf.run(args), 1)
		receipts = {p.stem: json.loads(p.read_text())["status"] for p in args.out.glob("*.json")}
		self.assertEqual(receipts, {"smoke": "PASS", "device-1-smoke": "PASS", "device-2-smoke": "FAIL"})

	def test_partial_and_skipped(self):
		"""Distinguish unavailable runners from incomplete or failing runs."""
		log = self.root / "output"
		for data, code, status in [(b"", 77, "SKIP"), (b"", 124, "FAIL"), (b"PASS ok", 0, "FAIL"),
		                           (b"smoke: 1 PASS, 0 FAIL, 0 SKIP (interrupted", 0, "FAIL"),
		                           (b"smoke: 1 PASS, 0 FAIL, 2 SKIP", 0, "SKIP"), (b"smoke: 1 PASS, 1 FAIL, 0 SKIP", 0, "FAIL")]:
			log.write_bytes(data)
			self.assertEqual(pf.result("smoke", log, code, True), status)

	def test_payload(self):
		"""Report payload differences while ignoring local configuration and plugins."""
		src, dst = self.root / "source", self.root / "target"
		for folder in (src, dst):
			folder.mkdir()
			for name in ("VERSION", "master.py", "script.py"):
				(folder / name).write_bytes(b"same")
		(dst / "plugins").mkdir()
		(dst / "plugins/local.py").write_bytes(b"local")
		(dst / "session-master-config.json").write_bytes(b"{}")
		self.assertEqual(pf.verify(src, dst), 0)
		(dst / "script.py").rename(dst / "other.py")
		(dst / "master.py").write_bytes(b"edit")
		self.assertEqual(pf.verify(src, dst), 1)
		for line in ("missing script.py", "extra other.py", "changed master.py"):
			self.assertIn(line, self.output.getvalue())

	def test_notes(self):
		"""Collect unique multiline bullets from the requested section."""
		a, b = self.root / "a", self.root / "b"
		a.write_bytes(b"## CHANGELOG next\n* first\n  continuation\n## Other\n- private\n")
		b.write_bytes(b"## CHANGELOG prev\n- old\n## CHANGELOG next\n- first\n  continuation\n- second\nPrivate footer\n")
		pf.draft("next", [b, a, a])
		self.assertEqual(self.output.getvalue(), "## next (draft)\n- first\n  continuation\n- second\n")

	def test_archive(self):
		"""Count failure signatures without exposing log text or exceeding the size limit."""
		buf = io.BytesIO()
		with zipfile.ZipFile(buf, "w") as z:
			z.writestr("job.txt", "AssertionError: private\nFAIL example\nsmoke: 3 PASS, 0 FAIL, 1 SKIP")
			z.writestr("job/step.txt", "FAIL example")
		self.assertEqual(ci.signatures(buf.getvalue()), {"assertionerror": 1, "fail": 1})
		info = {"jobs": [{"name": "build", "conclusion": "failure", "steps": [{"name": "check", "conclusion": "failure"}]}]}
		self.assertEqual(ci.summarize(info, buf.getvalue()), 1)
		self.assertIn("failed step check", self.output.getvalue())
		self.assertNotIn("private", self.output.getvalue())
		with patch.object(ci, "LIMIT", 5), self.assertRaises(ValueError):
			ci.signatures(buf.getvalue())

	def test_hosted(self):
		"""Poll until completion and reject incomplete or duplicate job lists."""
		reply = [b'{"status":"in_progress"}', b'{"status":"completed","conclusion":"success"}',
		         json.dumps({"jobs": [{"name": "test", "conclusion": "success"}], "total_count": 1}).encode()]
		with patch.object(ci, "fetch", side_effect=reply) as get, patch.object(ci.time, "sleep") as wait:
			info, logs = ci.hosted("owner/repo", 42, 2, None, False)
			self.assertEqual(get.call_count, 3)
			wait.assert_called_once()
			self.assertEqual(ci.summarize(info, logs), 0)
			info["jobs"][0]["conclusion"] = None
			self.assertEqual(ci.summarize(info), 2)
			info["total_count"] = 2
			with self.assertRaises(ValueError):
				ci.summarize(info)
			info["jobs"] = [dict(name="test", id=1, conclusion="success")] * 2
			with self.assertRaises(ValueError):
				ci.summarize(info)

	def test_redirect(self):
		"""Keep credentials off redirected log requests."""
		redirect = HTTPError("https://api.example", 302, "", {"Location": "https://logs.example/path"}, None)
		with patch.object(ci.pc, "urlopen_https", side_effect=[redirect, io.BytesIO(b"zip")]) as get:
			self.assertEqual(ci.fetch("https://api.example", "fixture", archive=True), b"zip")
			self.assertNotIn("Authorization", get.call_args.kwargs["headers"])


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

"""Exercise question path links through the dashboard without sockets or desktop windows."""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger_fixture as lf
import dashfix as F
from dash_request import Client


class QuestionPaths(unittest.TestCase):
	"""Check message rendering, authorization and desktop dispatch in an isolated project."""

	@classmethod
	def setUpClass(cls):
		"""Seed a question and reply with real file, folder and rejected path references."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT,
		                ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		cls.project = Path(F.PROJ).resolve()
		cls.home = Path(F.ENV["HOME"])
		cls.home.mkdir()
		cls.folder = cls.project / "docs"
		cls.folder.mkdir()
		(cls.project / "out").mkdir()
		(cls.project / "build").mkdir()
		cls.report = cls.folder / "status (final).md"
		cls.report.write_text("status", encoding="utf-8")
		cls.picture = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
		(cls.folder / "sample.gif").write_bytes(cls.picture)
		(cls.folder / "page.html").write_bytes(b"<script>alert(1)</script>")
		(cls.folder / "vector.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
		(cls.folder / "binary.bin").write_bytes(b"a\x00b")
		with (cls.folder / "large.txt").open("wb") as stream:
			stream.truncate(8 * 1024 * 1024 + 1)
		(cls.folder / ".hidden.txt").write_text("hidden entry", encoding="utf-8")
		(cls.folder / ".hidden").mkdir()
		(cls.folder / ".hidden" / "visible.txt").write_text("hidden folder entry", encoding="utf-8")
		(cls.folder / "API_KEY.txt").write_text("secret entry", encoding="utf-8")
		(cls.folder / "release.env").write_text("secret entry", encoding="utf-8")
		cls.absolute = cls.project / "absolute.txt"
		cls.absolute.write_text("absolute", encoding="utf-8")
		(cls.home / "home.txt").write_text("home", encoding="utf-8")
		cls.outside = Path(F.TMP).resolve() / "outside.txt"
		cls.outside.write_text("outside", encoding="utf-8")
		for name in ("private.txt", "tool.command", "tool.sh", "tool.py", "tool.bat", "tool.exe", "shortcut.lnk", "task.desktop"):
			(cls.project / name).write_text("fixture", encoding="utf-8")
		(cls.project / "renamed.txt").write_text("#!/bin/sh\n", encoding="utf-8")
		(cls.project / "Demo.app" / "Contents").mkdir(parents=True)
		(cls.project / "Demo.app" / "Contents" / "readme.txt").write_text("inside", encoding="utf-8")
		cls.prompt = (f'Open docs, [report](<docs/{cls.report.name}>), and "{cls.absolute}".\n'
		              f'Also [File URI]({cls.absolute.as_uri()}) and [external](https://example.invalid/private.txt).')
		cls.reply = (f"I can't open ~/home.txt, but it's mentioned. Refuse missing.txt and '{cls.outside}'. "
		             "Open gone.txt, tool.command, tool.sh, tool.py, tool.bat, tool.exe, shortcut.lnk, task.desktop, "
		             "renamed.txt, Demo.app and Demo.app/Contents/readme.txt.")
		lf.append(F.ENV["MASTER_LEDGER_FILE"],
			{"kind": "q", "id": 1, "event": "ask", "text": cls.prompt},
			{"kind": "q", "id": 1, "event": "reply", "text": cls.reply},
			{"kind": "q", "id": 2, "event": "ask", "text": "See private.txt."},
			{"kind": "q", "id": 3, "event": "ask",
			 "text": "See docs/sample.gif docs/page.html docs/vector.svg docs/binary.bin docs/large.txt "
			         "docs/.hidden.txt docs/.hidden docs/.hidden/visible.txt docs/API_KEY.txt docs/release.env docs/alias.txt."},
			{"kind": "q", "id": 4, "event": "ask", "text": "Was it already commented out in the earliest version?"},
			{"kind": "q", "id": 4, "event": "reply", "text": "Yes, we can build it with that line commented out."},
			{"kind": "q", "id": 5, "event": "ask", "text": 'Compare ./out, out/, [output](out) and "out".'},
		)
		isolated_env = patch.dict(os.environ, F.ENV)
		isolated_env.start()
		cls.addClassCleanup(isolated_env.stop)
		cls.client = Client(F.KIT)
		cls.pc = cls.client.api.D.M.PC
		_, _, raw = cls.client.request("GET", "/api/v2/meta")
		cls.server_id = json.loads(raw)["data"]["server_id"]

	def setUp(self):
		"""Intercept every request to open a desktop path."""
		self.native_open = self.pc.open_desktop_path
		opener = patch.object(self.pc, "open_desktop_path")
		self.opened = opener.start()
		self.addCleanup(opener.stop)

	def request(self, reference, status=200, *, question=1, headers=None, **body):
		"""Send a JSON open request with the normal dashboard origin and server ID."""
		data = dict({"server_id": self.server_id, "reference": reference}, **body)
		request_headers = {"Origin": "http://127.0.0.1:8000", "Content-Type": "application/json"}
		request_headers.update(headers or {})
		code, _, raw = self.client.request("POST", f"/api/v2/questions/{question}/open-path",
		                                  request_headers, json.dumps(data).encode())
		self.assertEqual(code, status, raw)
		return json.loads(raw)

	def test_parts_and_open(self):
		"""Link paths in the question and reply while keeping the raw message text intact."""
		code, _, raw = self.client.request("GET", "/api/v2/questions/Q1")
		self.assertEqual(code, 200, raw)
		prompt, reply = json.loads(raw)["data"]["messages"]
		self.assertEqual((prompt["text"], reply["text"]), (self.prompt, self.reply))
		self.assertEqual([(p["text"], p["reference"]) for p in prompt["parts"] if "reference" in p], [
			("docs", "docs"), ("report", "docs/" + self.report.name),
			(str(self.absolute), str(self.absolute)), ("File URI", self.absolute.as_uri()),
		])
		reply_links = [p["reference"] for p in reply["parts"] if "reference" in p]
		self.assertIn("~/home.txt", reply_links)
		self.assertNotIn("missing.txt", reply_links)
		self.assertNotIn(str(self.outside), reply_links)
		for ref, path, directory in (("docs", self.folder, True),
		                              ("docs/" + self.report.name, self.report, False),
		                              (str(self.absolute), self.absolute, False),
		                              (self.absolute.as_uri(), self.absolute, False),
		                              ("~/home.txt", (self.home / "home.txt").resolve(), False)):
			with self.subTest(ref=ref):
				self.assertEqual(self.request(ref)["data"]["action"], "opened")
				self.opened.assert_called_with(path, directory=directory)

	def test_folder_names_in_prose(self):
		"""Ordinary words in a question or reply neither link nor authorize a matching folder."""
		code, _, raw = self.client.request("GET", "/api/v2/questions/Q4")
		self.assertEqual(code, 200, raw)
		prompt, reply = json.loads(raw)["data"]["messages"]
		for message in (prompt, reply):
			with self.subTest(text=message["text"]):
				self.assertEqual(message["parts"], [{"text": message["text"]}])
		for ref in ("out", "build"):
			with self.subTest(preview=ref):
				self.preview(ref, 404, question=4)
			with self.subTest(open_path=ref):
				self.request(ref, 404, question=4)
		self.opened.assert_not_called()

	def test_explicit_folder_references(self):
		"""Keep explicit references to the same folder clickable."""
		code, _, raw = self.client.request("GET", "/api/v2/questions/Q5")
		self.assertEqual(code, 200, raw)
		prompt, = json.loads(raw)["data"]["messages"]
		self.assertEqual([(p["text"], p["reference"]) for p in prompt["parts"] if "reference" in p], [
			("./out", "./out"), ("out/", "out/"), ("output", "out"), ("out", "out"),
		])
		for ref in ("./out", "out/", "out"):
			self.request(ref, question=5)
			self.opened.assert_called_with(self.project / "out", directory=True)

	def test_refusals(self):
		"""Reject paths from other questions, missing targets, out-of-scope targets and forged writes."""
		for reference in ("private.txt", "docs/", "docs/status", "missing.txt", "gone.txt", str(self.outside)):
			with self.subTest(reference=reference):
				self.request(reference, 404)
		self.request("docs", 404, question=2)
		self.request("docs", 404, question=999)
		self.request(None, 400)
		self.request("docs", 400, path="private.txt")
		self.request("docs", 403, headers={"Origin": "http://example.invalid"})
		self.request("docs", 403, headers={"Origin": ""})
		self.request("docs", 403, headers={"Host": "example.invalid"})
		self.request("docs", 409, server_id="stale")
		self.request("docs", 415, headers={"Content-Type": "text/plain"})
		self.assertEqual(self.client.request("GET", "/api/v2/questions/1/open-path")[0], 405)
		self.opened.assert_not_called()

	def preview(self, reference, status=200, *, question=1):
		"""Request the exact saved reference through the regular dashboard GET handler."""
		query = urlencode({"reference": reference})
		code, headers, raw = self.client.request("GET", f"/api/v2/questions/{question}/file?{query}")
		self.assertEqual(code, status, raw)
		self.assertEqual(headers["Cache-Control"], "no-store")
		self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
		self.opened.assert_not_called()
		return headers["Content-Type"], raw

	def test_preview_text(self):
		"""Serve relative, file URI and home-relative references as plain text."""
		for ref, expected in (("docs/" + self.report.name, b"status"), (self.absolute.as_uri(), b"absolute"),
		                      ("~/home.txt", b"home")):
			with self.subTest(ref=ref):
				self.assertEqual(self.preview(ref), ("text/plain; charset=utf-8", expected))

	def test_preview_picture(self):
		"""Serve a referenced GIF with its image media type and original bytes."""
		self.assertEqual(self.preview("docs/sample.gif", question=3), ("image/gif", self.picture))

	def test_preview_folder(self):
		"""List visible folder entries as plain text."""
		mime, body = self.preview("docs")
		self.assertEqual(mime, "text/plain; charset=utf-8")
		self.assertEqual(body.splitlines(), [
			b"binary.bin", b"large.txt", b"page.html", b"sample.gif", b"status (final).md", b"vector.svg",
		])

	def test_preview_hidden_and_secret_names(self):
		"""Reject hidden and secret paths even when the question references them."""
		for ref in ("docs/.hidden.txt", "docs/.hidden", "docs/.hidden/visible.txt", "docs/API_KEY.txt", "docs/release.env"):
			with self.subTest(ref=ref):
				self.assertEqual(self.preview(ref, 404, question=3),
				                 ("text/plain; charset=utf-8", b"This path is unavailable for browser preview.\n"))

	def test_preview_unmentioned(self):
		"""Reject previews for files absent from the selected question."""
		self.assertIn(b"not in the question", self.preview("private.txt", 404)[1])

	def test_preview_outside_scope(self):
		"""Reject previews for referenced paths outside the permitted roots."""
		self.assertIn(b"unavailable", self.preview(str(self.outside), 404)[1])

	def test_preview_markup_as_text(self):
		"""Serve HTML and SVG source bytes as plain text."""
		for name in ("page.html", "vector.svg"):
			with self.subTest(name=name):
				self.assertEqual(self.preview("docs/" + name, question=3),
				                 ("text/plain; charset=utf-8", (self.folder / name).read_bytes()))

	def test_preview_binary_and_large_files(self):
		"""Explain when a binary type or file size prevents a preview."""
		for name, message in (("binary.bin", b"file type is unavailable"), ("large.txt", b"8 MiB preview limit")):
			with self.subTest(name=name):
				mime, body = self.preview("docs/" + name, question=3)
				self.assertEqual(mime, "text/plain; charset=utf-8")
				self.assertIn(message, body)

	def test_preview_symlink_to_hidden_path(self):
		"""Reject a visible symlink that resolves into a hidden directory."""
		link = self.folder / "alias.txt"
		try:
			link.symlink_to(self.folder / ".hidden" / "visible.txt")
		except OSError as ex:
			self.skipTest("symlinks unavailable: %s" % ex)
		self.addCleanup(link.unlink)
		self.assertIn(b"unavailable", self.preview("docs/alias.txt", 404, question=3)[1])

	def test_preview_invalid_query_and_host(self):
		"""Reject malformed preview queries and unauthorized hosts."""
		path = "/api/v2/questions/1/file"
		for query in ("", "?reference=", "?reference=docs&reference=", "?reference=docs&other="):
			with self.subTest(query=query):
				self.assertEqual(self.client.request("GET", path + query)[0], 400)
		self.assertEqual(self.client.request("GET", path + "?reference=docs", {"Host": "example.invalid"})[0], 403)

	def test_reveals_launchable_paths(self):
		"""Reveal the containing folders of known launchers, executable bits, scripts and packages."""
		for path in ("tool.command", "tool.sh", "tool.py", "tool.bat", "tool.exe", "shortcut.lnk",
		             "task.desktop", "renamed.txt", "Demo.app", "Demo.app/Contents/readme.txt"):
			with self.subTest(path=path):
				self.assertEqual(self.request(path)["data"]["action"], "revealed")
				self.opened.assert_called_with(self.project, directory=True)
		self.assertEqual(self.pc.desktop_reveal_folder(self.absolute, self.absolute, 0o100755), self.project)

	def test_resolves_symlinks_at_click(self):
		"""Allow a contained symlink while refusing the same reference after it points outside."""
		link = self.project / "gone.txt"
		try:
			link.symlink_to(self.absolute)
		except OSError as ex:
			self.skipTest("symlinks unavailable: %s" % ex)
		self.addCleanup(link.unlink, missing_ok=True)
		self.request("gone.txt")
		self.opened.assert_called_once_with(self.absolute, directory=False)
		self.opened.reset_mock()
		link.unlink()
		link.symlink_to(self.outside)
		self.request("gone.txt", 404)
		self.opened.assert_not_called()

	def test_platform_openers(self):
		"""Inspect native desktop arguments with every launcher mocked."""
		with patch.object(self.pc, "PLATFORM", "win32"), patch.object(os, "startfile", create=True) as open_file:
			self.native_open(self.folder, directory=True)
			open_file.assert_called_once_with(str(self.folder), "explore")
			open_file.reset_mock()
			self.native_open(self.report, directory=False)
			open_file.assert_called_once_with(str(self.report), "open")
		with patch.object(self.pc.subprocess, "Popen") as spawn:
			with patch.object(self.pc, "PLATFORM", "darwin"):
				self.native_open(self.folder, directory=True)
				self.assertEqual(spawn.call_args.args[0], ["/usr/bin/open", "-a", "Finder", str(self.folder)])
			with patch.object(self.pc, "PLATFORM", "linux"):
				self.native_open(self.report, directory=False)
				self.assertEqual(spawn.call_args.args[0], ["xdg-open", str(self.report)])

	def test_local_path_syntax(self):
		"""Refuse Windows device names, streams and remote paths before accessing the filesystem."""
		with patch.object(self.pc, "PLATFORM", "win32"):
			self.assertEqual(self.pc.local_desktop_path("file:///C:/Work/My%20File.txt"), "C:/Work/My File.txt")
			for invalid in (r"\\host\share\a.txt", r"\\.\C:\a.txt", r"C:relative.txt", "file://host/C:/a.txt",
			                r"C:\Work\NUL.txt", r"C:\Work\file.txt:stream", "https://example.invalid/a.txt"):
				with self.subTest(path=invalid), self.assertRaises(ValueError):
					self.pc.local_desktop_path(invalid)


if __name__ == "__main__":
	unittest.main()

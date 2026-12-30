"""Offline checks for picture approvals, decision exports and question bookmarks."""
import base64
import errno
import json
import os
from pathlib import Path
import re
import shutil
import sys
import unittest
from unittest.mock import patch
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client
from fixture_cli import run


GIF = base64.b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAA=")


class QuestionDecisions(unittest.TestCase):
	"""Exercise real CLI and REST entry points in a private fixture without a server."""

	@classmethod
	def setUpClass(cls):
		"""Copy only the kit and seed the two task and question views with an empty ledger."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT,
		                ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		for name in ("A variant.gif", "B variant.gif", "C variant.gif"):
			(Path(F.PROJ) / name).write_bytes(GIF)

	def request(self, path="", body=None, status=200, method=None):
		"""Call the Questions API and check the status before decoding the response."""
		code, _, raw = self.client.request(method or ("GET" if body is None else "POST"), "/api/v2/questions" + path,
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
			b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw)
		return json.loads(raw)["data" if code < 400 else "error"]

	def add(self, title, prompt, *flags):
		"""Create a master question and return its assigned number."""
		if "--topic" in flags:	# these tests are about exports, not about reuse
			flags += ("--new-topic",)
		_, out = F.cli("q-add", "--title", title, *flags, prompt, check=True)
		return int(re.search(r"added Q(\d+)", out)[1])

	def auto(self, n, value):
		"""Set and return a saved export state through REST."""
		path = f"/{n}"
		return self.request(path + "/export", {"auto": value, "revision": self.request(path)["revision"]})["decision_export"]

	def text(self, path):
		"""Read an export as UTF-8 Markdown."""
		return path.read_text(encoding="utf-8")

	def shown(self, path):
		"""The path the kit shows for a file of the fixture project."""
		return path.relative_to(F.PROJ).as_posix()

	def stale(self, path):
		"""Simulate an interrupted export while preserving the file's ownership marker."""
		path.write_text(self.text(path).splitlines()[0] + "\nStale\n", encoding="utf-8")

	def test_imported_topic(self):
		"""An imported question without a project line shows its latest topic throughout its lifetime."""
		ledger = self.client.api.D.M._submod("ledger")
		n = max((int(e["id"]) for e in ledger.ledger_events(False) if e.get("kind") == "q" and str(e.get("id")).isdigit()), default=0) + 1
		ledger.ledger_append([{"kind": "q", "id": n, "event": "add", "title": "Imported", "text": "Choose?",
		                     "raw": f"### Q{n} | Imported\n- Question: Choose?\n- Status: open\n", "imported": True}])
		F.cli("q-topic", n, "Imported label", "--new-topic", check=True)
		self.assertIn("- Topic: Imported label", F.cli("q-show", n, check=True)[1])
		self.assertEqual(self.request(f"/{n}")["topic"], "Imported label")
		self.assertEqual(next(q for q in self.request()["open"] if q["id"] == n)["topic"], "Imported label")
		F.cli("q-answer", n, "Yes", check=True)
		self.assertEqual(next(q for q in self.request()["other"] if q["id"] == n)["topic"], "Imported label")

	def test_merge(self):
		"""A batch keeps the original file and includes existing decisions at the destination."""
		a, b = [self.add(title, "Choose?", "--topic", "Source") for title in ("First merged", "Second merged")]
		c = self.add("Existing", "Choose?", "--topic", "Target")
		file = Path(F.PROJ) / self.auto(a, "on")["path"]
		for n in (a, b, c):
			F.cli("q-answer", n, f"Choice {n}", check=True)
		F.cli("q-topic", "--merge", "Source", "Target", check=True)
		for n in (a, b, c):
			self.assertEqual(self.request(f"/{n}")["topic"], "Target")
			self.assertIn(f"> Choice {n}", self.text(file))
		self.assertIn("# Decisions for Target", self.text(file))
		self.assertIn(self.shown(file), F.cli("q-show", c, check=True)[1])
		self.assertNotIn("Source", self.settings().read_text(encoding="utf-8"))

	def test_merge_two_exports(self):
		"""The destination remains live and the old file keeps its decisions."""
		a, b = [self.add(label, "Choose?", "--topic", label) for label in ("Earlier", "Later")]
		old, new = [Path(F.PROJ) / self.auto(n, "on")["path"] for n in (a, b)]
		F.cli("q-answer", a, "Preserve this", check=True)
		before = old.read_bytes()
		F.cli("q-topic", "--merge", "Earlier", "Later", check=True)
		self.assertEqual(old.read_bytes(), before)
		self.assertIn("> Preserve this", self.text(new))
		self.assertFalse(self.record(a)["enabled"])

	def test_auto_toggle(self):
		"""Default off, foreign file protection, CLI and REST state, and resuming the same file."""
		topic = "Toggle"
		n = self.add("First", "First prompt", "--topic", topic)
		other = self.add("Second", "Second prompt", "--topic", topic)
		root = Path(F.PROJ)
		folder = root / "docs" / "decisions"
		folder.mkdir(parents=True, exist_ok=True)
		foreign = folder / f"decisions-Q{n}.md"
		foreign.write_bytes(b"Independent notes")
		(root / f"decisions-Q{n}-2.md").write_bytes(b"Top folder notes")	# takes no name in the decisions folder
		before = self.request(f"/{n}")
		self.assertFalse(before["decision_export"]["enabled"])
		self.request(f"/{n}/export", {"auto": True, "revision": before["revision"]}, 400)
		self.request(f"/{n}/export", {"auto": "on", "revision": before["revision"] + 1}, 409)
		self.assertEqual(self.auto(n, "on")["path"], f"docs/decisions/decisions-Q{n}-2.md")
		info = self.request(f"/{other}")["decision_export"]
		file = root / info["path"]
		self.assertEqual(info, {"enabled": True, "path": f"docs/decisions/decisions-Q{n}-2.md", "warning": ""})
		self.assertIn("generated by Session Master Kit and will be overwritten", self.text(file).splitlines()[1])
		self.assertEqual(foreign.read_bytes(), b"Independent notes")
		self.assertEqual((root / f"decisions-Q{n}-2.md").read_bytes(), b"Top folder notes")
		self.assertEqual(next(q for q in self.request()["open"] if q["id"] == other)["decision_export"], info)
		self.assertIn(f"Export decisions: on · docs/decisions/decisions-Q{n}-2.md", F.cli("q-show", n, check=True)[1])
		self.assertFalse(self.auto(other, "off")["enabled"])
		saved = file.read_bytes()
		F.cli("q-answer", n, "First answer", check=True)
		self.assertEqual(file.read_bytes(), saved)
		self.assertEqual(self.auto(other, "on"), info)
		self.assertIn("> First answer", self.text(file))
		file.write_bytes(b"New independent notes")
		F.cli("q-answer", other, "Second answer", check=True)
		next_file = folder / f"decisions-Q{n}-3.md"
		self.assertEqual(file.read_bytes(), b"New independent notes")
		self.assertEqual(self.request(f"/{n}")["decision_export"]["path"], next_file.relative_to(root).as_posix())
		self.assertIn("> Second answer", self.text(next_file))

	def settings(self):
		"""The export settings file of the fixture."""
		return Path(tkit.side(F.ENV["MASTER_LEDGER_FILE"], ".decision-exports.json", F.ENV))

	def record(self, n, **change):
		"""The stored settings of the export named after Q<n>, after applying CHANGE (None removes a field)."""
		rows = json.loads(self.settings().read_text(encoding="utf-8"))
		record, = [r for r in rows.values() if r["stem"] == f"decisions-Q{n}"]
		if change:
			for field, value in change.items():
				record.pop(field, None) if value is None else record.update({field: value})
			self.settings().write_text(json.dumps(rows), encoding="utf-8")
		return record

	def legacy(self, n):
		"""Leave what an earlier version leaves: the export at the root only, settings without the fields of the move."""
		name = self.record(n)["path"]
		old = Path(F.PROJ) / name
		current = Path(F.PROJ) / "docs/decisions" / name
		if current.is_file() and not current.samefile(old if old.exists() else current.parent):
			current.replace(old)
		self.record(n, moved=None)
		return old

	def exported(self, title):
		"""A question with an enabled export: its number and file."""
		n = self.add(title, title + " prompt", "--topic", title)
		return n, Path(F.PROJ) / self.auto(n, "on")["path"]

	def test_auto_move(self):
		"""The one root file the record names moves on the next write; every other file stays."""
		n, new = self.exported("Move")
		root = Path(F.PROJ)
		old = self.legacy(n)
		marker = self.text(old).splitlines()[0]
		others = [root / f"decisions-Q{n}-{tail}.md" for tail in ("2", "3", "notes")]
		for other in others:
			other.write_text(marker + "\nKept by hand\n", encoding="utf-8")
		kept = {p: p.read_bytes() for p in others}
		F.cli("q-answer", n, "Moved answer", check=True)
		self.assertFalse(old.exists())
		self.assertIn("> Moved answer", self.text(new))
		self.assertEqual({p: p.read_bytes() for p in kept}, kept)
		self.assertEqual((self.record(n)["moved"], "old" in self.record(n)), (True, False))
		# Once moved, a marked copy at the root under the same name is someone's copy.
		old.write_bytes(new.read_bytes())
		self.auto(n, "on")
		F.cli("q-reopen", n, "Again", check=True)
		F.cli("q-answer", n, "Later answer", check=True)
		self.assertTrue(old.exists())
		old.unlink()

	def test_auto_move_stopped(self):
		"""Stopped between writing the new file and removing the root copy: the next write finishes, with nothing to rewrite."""
		n, new = self.exported("Stopped move")
		old = Path(F.PROJ) / new.name
		old.write_bytes(new.read_bytes())
		self.record(n, moved=None)
		self.assertEqual(self.request(f"/{n}")["decision_export"]["path"], self.shown(new))
		self.auto(n, "on")
		self.assertFalse(old.exists())
		self.assertTrue(self.record(n)["moved"])
		self.assertTrue(new.is_file())

	def test_auto_move_renamed(self):
		"""A taken name in the decisions folder gives the export another one; the root copy under the first name still moves."""
		n, new = self.exported("Renamed move")
		old = self.legacy(n)
		new.write_bytes(b"Independent notes")
		F.cli("q-answer", n, "Answer", check=True)
		self.assertFalse(old.exists())
		self.assertEqual(new.read_bytes(), b"Independent notes")
		self.assertIn("> Answer", self.text(new.with_name(f"decisions-Q{n}-2.md")))

	def test_auto_move_renamed_later(self):
		"""The name at the root is remembered when the write under the new name fails and succeeds only later."""
		n, new = self.exported("Retried move")
		old = self.legacy(n)
		new.write_bytes(b"Independent notes")
		topics = self.client.api.D.M._submod("question_topics")
		with mock.patch.object(topics, "_publish", side_effect=OSError("full")), \
		     mock.patch.object(topics, "_write_locked", lambda operation: operation()):
			topics.set_auto(n, True)
		self.assertTrue(old.exists())
		self.auto(n, "on")
		self.assertFalse(old.exists())

	def test_auto_move_failure(self):
		"""The root copy stays when the new file cannot be written."""
		n, new = self.exported("Blocked move")
		old = self.legacy(n)
		saved = old.read_bytes()
		folder, aside = new.parent, new.parent.with_name("decisions-aside")
		folder.rename(aside)
		try:
			folder.write_bytes(b"not a folder")
			F.cli("q-answer", n, "Blocked answer", check=True)
			self.assertEqual(old.read_bytes(), saved)
			info = self.request(f"/{n}")["decision_export"]
			self.assertIn(f"Could not write docs/decisions/{new.name}", info["warning"])
			self.assertEqual(info["path"], old.name)
		finally:
			folder.unlink()
			aside.rename(folder)

	def test_auto_single_project_keeps_settings(self):
		"""With one project, settings stay under their label when the topic's question takes another one."""
		n, new = self.exported("Single label")
		before = json.loads(self.settings().read_text(encoding="utf-8"))
		F.cli("q-edit", n, "--project", "Another label", check=True)
		F.cli("q-answer", n, "Answer", check=True)
		self.assertEqual(json.loads(self.settings().read_text(encoding="utf-8")), before)
		self.assertEqual(self.request(f"/{n}")["decision_export"]["warning"], "")

	def test_one_off_without_hard_links(self):
		"""A one-off export needs no hard links, never replaces a file and leaves no staging file."""
		n = self.add("No links", "No links prompt", "--topic", "No links")
		topics = self.client.api.D.M._submod("question_topics")
		folder = Path(F.PROJ) / "docs/decisions"
		refused = OSError(errno.ENOTSUP, "Operation not supported")
		with mock.patch.object(topics, "_write_locked", lambda operation: operation()):
			with mock.patch.object(os, "link", side_effect=refused):
				first = topics.export(n)["path"]
			self.assertIn("No links", self.text(Path(F.PROJ) / first))

			def taken(src, dst, **kw):
				"""Another writer takes the name just as the link is refused."""
				if not dst.name.endswith("-3.md"):
					dst.write_bytes(b"Independent notes")
				raise refused

			with mock.patch.object(topics.M.PC, "move_exclusive", taken):
				last = topics.export(n)["path"]
		self.assertTrue(last.endswith("-3.md"), last)
		self.assertEqual((folder / f"decisions-Q{n}-2.md").read_bytes(), b"Independent notes")
		self.assertIn("No links", self.text(Path(F.PROJ) / last))
		self.assertEqual([*folder.glob(".decisions-export-*"), *Path(topics.M.STATE).glob(".decisions-export-*")], [])

	def test_one_off_dangling_link(self):
		"""Without hard links, a link to a missing file that takes the name during the write is not replaced."""
		n = self.add("Dangling", "Dangling prompt", "--topic", "Dangling")
		topics = self.client.api.D.M._submod("question_topics")
		folder = Path(F.PROJ) / "docs/decisions"
		folder.mkdir(parents=True, exist_ok=True)
		probe = folder / "probe"
		try:
			probe.symlink_to("missing.md")
		except OSError as ex:
			self.skipTest(f"no links: {ex}")
		probe.unlink()
		link = folder / f"decisions-Q{n}.md"

		def taken(src, dst, **kw):
			"""Another writer makes the link just as the hard link is refused."""
			if dst == link:
				link.symlink_to("missing.md")
			raise OSError(errno.ENOTSUP, "Operation not supported")

		with mock.patch.object(topics, "_write_locked", lambda operation: operation()), \
		     mock.patch.object(topics.M.PC, "move_exclusive", taken):
			shown = topics.export(n)["path"]
		self.assertEqual(shown, f"docs/decisions/decisions-Q{n}-2.md")
		self.assertEqual(os.readlink(link), "missing.md")
		self.assertIn("Dangling", self.text(Path(F.PROJ) / shown))

	def test_auto_without_hard_links(self):
		"""A new continuous export needs hard links: without them it warns and writes nothing, later it is written."""
		n = self.add("Auto links", "Auto links prompt", "--topic", "Auto links")
		topics = self.client.api.D.M._submod("question_topics")
		file = Path(F.PROJ) / f"docs/decisions/decisions-Q{n}.md"
		with mock.patch.object(topics, "_write_locked", lambda operation: operation()):
			with mock.patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "Operation not supported")):
				info = topics.set_auto(n, True)["decision_export"]
			self.assertTrue(info["enabled"])
			self.assertIn(f"Could not write docs/decisions/{file.name}", info["warning"])
			self.assertEqual([*file.parent.glob(f"decisions-Q{n}*"), *Path(topics.M.STATE).glob(".decisions-export-*")], [])
			self.assertEqual(topics.set_auto(n, True)["decision_export"]["warning"], "")
		self.assertIn("Auto links", self.text(file))

	def test_auto_shown_before_move(self):
		"""The shown path names the file that exists, for an enabled and a disabled export."""
		n, new = self.exported("Shown")
		self.legacy(n)
		for enabled in (True, False):
			self.record(n, enabled=enabled)
			self.assertEqual(self.request(f"/{n}")["decision_export"]["path"], new.name)
			row = next(q for q in self.request()["open"] if q["id"] == n)
			self.assertEqual(row["decision_export"]["path"], new.name)
		self.record(n, enabled=True)
		self.assertIn(f"on · {new.name}", F.cli("q-show", n, check=True)[1])
		# A file of someone else at the root is not the export, and the move leaves it there.
		(Path(F.PROJ) / new.name).write_bytes(b"Independent notes")
		self.assertEqual(self.request(f"/{n}")["decision_export"]["path"], self.shown(new))
		F.cli("q-answer", n, "Answer", check=True)
		self.assertIn("> Answer", self.text(new))
		self.assertEqual((Path(F.PROJ) / new.name).read_bytes(), b"Independent notes")

	@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid(), "needs a file the user cannot read")
	def test_auto_unreadable_root_file(self):
		"""An unreadable file at the root is someone else's: kept, and no warning."""
		n, new = self.exported("Unreadable")
		old = self.legacy(n)
		old.write_bytes(b"Locked notes")
		old.chmod(0)
		self.addCleanup(old.unlink)
		F.cli("q-answer", n, "Answer", check=True)
		self.assertEqual(self.request(f"/{n}")["decision_export"], {"enabled": True, "path": self.shown(new), "warning": ""})
		self.assertIn("> Answer", self.text(new))
		old.chmod(0o600)
		self.assertEqual(old.read_bytes(), b"Locked notes")

	def test_auto_staging(self):
		"""Files are built outside the repo; what a stopped write left is removed, and nothing else."""
		n, new = self.exported("Staging")
		topics = self.client.api.D.M._submod("question_topics")
		state = Path(topics.M.STATE)
		self.assertEqual(topics._staging(new.parent), state)
		# without a usable state folder: the temporary folder of the project, outside every project the folder itself
		place = topics.M.PC.TEMP_PLACE and topics.M.PC.TEMP_PLACE(new.parent / "x")
		beside = Path(place or new.parent)
		with mock.patch.object(topics.M, "STATE", str(state / "absent")):
			self.assertEqual(topics._staging(new.parent), beside)
		real = os.stat

		def other_volume(path, *args, **kw):
			"""Give the decisions folder, but not its parent, another volume number."""
			found = real(path, *args, **kw)
			return os.stat_result((*found[:2], found.st_dev + 1, *found[3:10])) if str(path) == str(new.parent) else found

		with mock.patch.object(Path, "stat", lambda path, **kw: other_volume(str(path), **kw)):	# os.stat stays real for the temp place
			self.assertEqual(topics._staging(new.parent), beside)
		if os.name == "posix":
			self.assertEqual(new.stat().st_mode & 0o777, 0o600)
		stuck, sub = new.parent / ".decisions-export-stuck.tmp", new.parent / "sub"	# a folder cannot be removed as a file
		for made in (stuck, sub):
			made.mkdir()
			self.addCleanup(shutil.rmtree, made)
		kept = [new.parent / ".decisions-export-notes.md", sub / ".decisions-export-1.tmp"]
		for path in kept:
			path.write_bytes(b"Independent notes")
			self.addCleanup(path.unlink)
		left = [state / ".decisions-export-0.tmp", new.parent / ".decisions-export-1.tmp"]
		notes = new.parent / ".decisions-notes.tmp"
		for path in (*left, notes):
			path.write_bytes(b"left")
		F.cli("q-answer", n, "Answer", check=True)
		self.assertEqual([p for p in left if p.exists()], [])
		self.assertTrue(notes.exists())
		self.assertIn("> Answer", self.text(new))
		self.assertEqual(self.request(f"/{n}")["decision_export"]["warning"], "")
		self.assertEqual([p.read_bytes() for p in kept], [b"Independent notes"] * 2)
		for path in left:
			path.write_bytes(b"left")
		self.request(f"/{n}/export", {"revision": self.request(f"/{n}")["revision"]})
		self.assertEqual([p for p in left if p.exists()], [])

	def test_one_off_published_whole(self):
		"""A one-off export that stops half way leaves no file, and its staging file is not in the repo."""
		n = self.add("One-off", "One-off prompt", "--topic", "One-off")
		topics = self.client.api.D.M._submod("question_topics")
		folder, seen = Path(F.PROJ) / "docs/decisions", []

		def stop(fd):
			"""Fail after the data was written and before the file is published."""
			seen.extend(Path(F.PROJ).rglob(".decisions-export-*"))
			raise OSError("stopped")

		with mock.patch.object(topics.os, "fsync", stop):
			with self.assertRaises(topics.KitError), mock.patch.object(topics, "_write_locked", lambda operation: operation()):
				topics.export(n)
		self.assertEqual(seen, [])
		self.assertEqual(list(Path(topics.M.STATE).glob(".decisions-export-*")), [])
		self.assertFalse((folder / f"decisions-Q{n}.md").exists())
		with mock.patch.object(topics, "_write_locked", lambda operation: operation()):
			made = Path(F.PROJ) / topics.export(n)["path"]
		if os.name == "posix":
			mask = os.umask(0)
			os.umask(mask)
			self.assertEqual(made.stat().st_mode & 0o777, 0o666 & ~mask)

	def test_auto_across_mounts(self):
		"""State folder and project on two mounts of one volume: files are built beside their target, whole and without leftovers."""
		n = self.add("Mounts", "Mounts prompt", "--topic", "Mounts")
		topics = self.client.api.D.M._submod("question_topics")
		state, folder = Path(topics.M.STATE), Path(F.PROJ) / "docs/decisions"

		def crossing(real, inside=None):
			"""REAL that stops at the mount, and with the error INSIDE also within the project."""
			def call(src, dst, *args, **kw):
				"""Fail as the system does."""
				if Path(src).is_relative_to(state) != Path(dst).is_relative_to(state):
					raise OSError(errno.EXDEV, "Invalid cross-device link", str(src), None, str(dst))
				if inside and Path(dst).is_relative_to(folder):
					raise OSError(inside, "Operation not supported")
				return real(src, dst, *args, **kw)
			return call

		def left():
			"""Staging files in both places."""
			return [*state.glob(".decisions-export-*"), *folder.glob(".decisions-export-*")]

		with mock.patch.object(topics, "_write_locked", lambda operation: operation()), \
		     mock.patch.object(os, "replace", crossing(os.replace)), mock.patch.object(os, "rename", crossing(os.rename)):
			for refused in (errno.ENOTSUP, errno.EXDEV):
				with mock.patch.object(os, "link", crossing(os.link, refused)):
					info = topics.set_auto(n, True)["decision_export"]
					self.assertIn("Could not write docs/decisions/", info["warning"])
					self.assertEqual([*folder.glob(f"decisions-Q{n}*"), *left()], [])
					made = Path(F.PROJ) / topics.export(n)["path"]	# a one-off export needs no hard links
					self.assertIn("Mounts", self.text(made))
					made.unlink()
			with mock.patch.object(os, "link", crossing(os.link)):
				made = Path(F.PROJ) / topics.export(n)["path"]
				self.assertIn("Mounts", self.text(made))
				self.assertEqual(left(), [])
				info = topics.set_auto(n, True)["decision_export"]
				self.assertEqual(info["warning"], "")
				file = Path(F.PROJ) / info["path"]
				self.assertIn("Mounts", self.text(file))
				self.stale(file)
				self.assertEqual(topics.set_auto(n, True)["decision_export"], info)
				self.assertNotIn("Stale", self.text(file))
				self.assertEqual(left(), [])
				if os.name == "posix":
					mask = os.umask(0)
					os.umask(mask)
					self.assertEqual([p.stat().st_mode & 0o777 for p in (file, made)], [0o600, 0o666 & ~mask])

	def test_decision_folder_on_its_own_mount(self):
		"""The decisions folder is a mount of its own: files are built inside it, and a name taken meanwhile is still not replaced."""
		n = self.add("Own mount", "Own mount prompt", "--topic", "Own mount")
		topics = self.client.api.D.M._submod("question_topics")
		folder = Path(F.PROJ) / "docs/decisions"

		def crossing(real):
			"""REAL that stops at the border of the folder."""
			def call(src, dst, *args, **kw):
				"""Fail as the system does."""
				if Path(src).is_relative_to(folder) != Path(dst).is_relative_to(folder):
					raise OSError(errno.EXDEV, "Invalid cross-device link", str(src), None, str(dst))
				return real(src, dst, *args, **kw)
			return call

		file, real, calls = folder / f"decisions-Q{n}.md", os.fsync, []

		def taken(fd):
			"""Another program creates the file while the export is built the second time."""
			real(fd)
			calls.append(fd)
			if len(calls) == 2:
				file.write_bytes(b"Independent notes")

		with mock.patch.object(topics, "_write_locked", lambda operation: operation()), mock.patch.object(os, "link", crossing(os.link)), \
		     mock.patch.object(os, "replace", crossing(os.replace)), mock.patch.object(os, "rename", crossing(os.rename)):
			with mock.patch.object(topics.os, "fsync", taken):
				self.assertEqual(topics.export(n)["path"], f"docs/decisions/decisions-Q{n}-2.md")
			self.assertEqual(file.read_bytes(), b"Independent notes")
			self.assertEqual(topics.set_auto(n, True)["decision_export"]["warning"], "")

	def test_one_off_name_taken(self):
		"""A file that takes the name while a one-off export is written is not replaced."""
		n = self.add("Taken", "Taken prompt", "--topic", "Taken")
		topics = self.client.api.D.M._submod("question_topics")
		file, real = Path(F.PROJ) / f"docs/decisions/decisions-Q{n}.md", os.fsync

		def taken(fd):
			"""Another program creates the file before the export is published."""
			real(fd)
			file.write_bytes(b"Independent notes")

		with mock.patch.object(topics, "_write_locked", lambda operation: operation()), mock.patch.object(topics.os, "fsync", taken):
			self.assertEqual(topics.export(n)["path"], f"docs/decisions/decisions-Q{n}-2.md")
		self.assertEqual(file.read_bytes(), b"Independent notes")

	def test_auto_name_after_move(self):
		"""A moved export that takes another name does not remember a root file again."""
		n, new = self.exported("Name after move")
		new.write_bytes(b"Independent notes")
		F.cli("q-answer", n, "Answer", check=True)
		record = self.record(n)
		self.assertEqual((record["path"], record["moved"]), (f"decisions-Q{n}-2.md", True))
		self.assertNotIn("old", record)

	def test_auto_move_retried(self):
		"""A root copy that cannot be removed is reported and removed by the next write."""
		n, new = self.exported("Locked copy")
		old = self.legacy(n)
		topics = self.client.api.D.M._submod("question_topics")
		real = Path.unlink

		def locked(path, *args, **kw):
			"""Refuse to remove the root copy."""
			if path == old:
				raise OSError(errno.EBUSY, "locked")
			return real(path, *args, **kw)

		with mock.patch.object(topics, "_write_locked", lambda operation: operation()):
			with mock.patch.object(Path, "unlink", locked):
				self.assertIn("Could not remove the old export", topics.set_auto(n, True)["decision_export"]["warning"])
			self.assertTrue(old.exists() and new.exists())
			self.assertEqual(topics.set_auto(n, True)["decision_export"]["warning"], "")
		self.assertFalse(old.exists())

	def test_auto_linked_folder(self):
		"""A decisions folder that is the top folder keeps its only file."""
		n = self.add("Linked", "Linked prompt", "--topic", "Linked")
		folder = Path(F.PROJ) / "docs" / "decisions"
		folder.parent.mkdir(exist_ok=True)
		aside = folder.with_name("decisions-aside")
		if folder.exists():
			folder.rename(aside)
			self.addCleanup(aside.rename, folder)
		try:
			folder.symlink_to(Path(F.PROJ), target_is_directory=True)
		except OSError as ex:
			self.skipTest(f"no links: {ex}")
		self.addCleanup(folder.unlink)
		self.auto(n, "on")
		file = Path(F.PROJ) / f"decisions-Q{n}.md"
		self.legacy(n)
		F.cli("q-answer", n, "Linked answer", check=True)
		self.assertIn("> Linked answer", self.text(file))
		self.assertTrue((Path(F.PROJ) / f"decisions-Q{n}.md").is_file())

	def test_auto_membership(self):
		"""Membership changes refresh both files and a label rename keeps the assigned name."""
		a = self.add("First", "Alpha prompt", "--topic", "Alpha")
		b = self.add("Second", "Beta prompt", "--topic", "Beta")
		file_a = Path(F.PROJ) / self.auto(a, "on")["path"]
		file_b = Path(F.PROJ) / self.auto(b, "on")["path"]
		F.cli("q-answer", a, "Alpha answer", check=True)
		# Moving the lower-numbered question into Beta must keep Beta's filename.
		self.request(f"/{a}/topic", {"revision": self.request(f"/{a}")["revision"], "topic": "Beta"})
		self.assertIn("No decisions recorded yet.", self.text(file_a))
		self.assertIn("> Alpha answer", self.text(file_b))
		self.assertEqual(self.request(f"/{a}")["decision_export"]["path"], self.shown(file_b))
		revision = self.request(f"/{a}")["revision"]
		self.request(f"/{a}/topic", {"revision": revision, "topic": ""})
		self.assertIn("No decisions recorded yet.", self.text(file_b))
		self.assertNotIn("decision_export", self.request(f"/{a}"))
		self.request(f"/{b}/topic", {"revision": self.request(f"/{b}")["revision"], "topic": "Renamed"})
		self.assertEqual(self.request(f"/{b}")["decision_export"]["path"], self.shown(file_b))
		self.assertIn("# Decisions for Renamed", self.text(file_b))

	def test_auto_master_writes(self):
		"""Edit, answer, reopen and approval all use the automatic writer."""
		n = self.add("Original", "Original prompt", "--topic", "Reviews")
		path = f"/{n}"
		file = Path(F.PROJ) / self.auto(n, "on")["path"]
		self.stale(file)
		F.cli("q-edit", n, "--title", "Edited", "--text", "Edited prompt", check=True)
		self.assertNotIn("Stale", self.text(file))
		current = self.request(path)
		self.request(path + "/answer", {"answer": "Accepted", "revision": current["revision"], "prompt": current["prompt"], "chosen": None})
		self.assertIn("Edited prompt", self.text(file))
		self.assertIn("Accepted", self.text(file))
		os.utime(file, (946684800, 946684800))
		stamp = file.stat().st_mtime_ns
		F.cli("q-reopen", n, "Pending details", check=True)
		self.assertEqual(file.stat().st_mtime_ns, stamp)
		self.assertNotIn("Pending details", self.text(file))
		self.stale(file)
		review = self.add("Approval", "Approve image", "--approval", "--picture", "A variant.gif", "--topic", "Reviews")
		self.assertNotIn("Stale", self.text(file))
		self.request(f"/{review}/review", {"action": "approve", "option": "A", "revision": self.request(f"/{review}")["revision"]})
		self.assertIn("Approved A", self.text(file))

	def test_auto_author_writes(self):
		"""REST author chat and CLI master replies automatically save decisions."""
		n = self.request("", {"text": "Author prompt", "project": "First", "topic": "Author chat"}, 201)["question_id"]
		path = f"/{n}"
		file = Path(F.PROJ) / self.auto(n, "on")["path"]
		F.cli("q-reply", n, "First reply", check=True)
		self.assertIn("> First reply", self.text(file))
		self.stale(file)
		self.request(path + "/followup", {"text": "Second prompt", "revision": self.request(path)["revision"]})
		self.assertNotIn("Stale", self.text(file))
		F.cli("q-reply", n, "Second reply", check=True)
		self.assertIn("> Second reply", self.text(file))
		self.stale(file)
		self.request(path + "/close", {"revision": self.request(path)["revision"]})
		self.assertNotIn("Stale", self.text(file))
		self.stale(file)
		self.request("", {"text": "New chat", "project": "First", "topic": "Author chat"}, 201)
		self.assertNotIn("Stale", self.text(file))

	def test_auto_archive(self):
		"""Archiving retries the export and leaves the archived topic available to REST."""
		n = self.add("Archive export", "Archive prompt", "--topic", "Archive export")
		file = Path(F.PROJ) / self.auto(n, "on")["path"]
		F.cli("q-answer", n, "--date", "2020-01-02", "Archived answer", check=True)
		F.cli("claim", "reviewer", check=True)
		F.cli("q-handled", n, check=True)
		F.cli("q-done", n, "finished", check=True)
		self.stale(file)
		F.cli("archive-state", "--only", "ledger", "--older-than", 0, check=True)
		self.assertIn("> Archived answer", self.text(file))
		self.assertFalse(self.request(f"/{n}")["can_set_project"])
		self.assertEqual(self.request(f"/{n}")["decision_export"]["path"], self.shown(file))
		self.assertFalse(self.auto(n, "off")["enabled"])
		self.assertEqual(self.auto(n, "on")["path"], self.shown(file))

	def test_auto_prompt_hook(self):
		"""A question answer from a prompt hook runs through the same export writer."""
		n = self.add("Hook decision", "Hook prompt", "--topic", "Hook")
		file = Path(F.PROJ) / self.auto(n, "on")["path"]
		plugin = Path(F.KIT) / "plugins" / "answer_fixture.py"
		plugin.parent.mkdir(exist_ok=True)
		self.addCleanup(plugin.unlink, missing_ok=True)
		plugin.write_text(
			"from __main__ import _submod\n\n"
			"def register(api):\n"
			f"    api.on_prompt(lambda prompt, data: _submod('ledger').q_answer({n}, prompt, track=False))\n",
			encoding="utf-8",
		)
		result = run([sys.executable, "-I", F.MASTER, "prompt-hook"], cwd=F.PROJ, env=F.ENV,
		             input=json.dumps({"prompt": "Answer from hook", "hook_event_name": "UserPromptSubmit"}))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("> Answer from hook", self.text(file))

	def test_approval(self):
		"""The explicit attachment order defines the letters even when the prompt mentions them in reverse."""
		n = self.add("Choose layout", 'Compare "C variant.gif" to "A variant.gif".', "--approval", "--topic", "Layout",
		             "--picture", "A variant.gif", "--picture", "B variant.gif", "--picture", "C variant.gif")
		path = f"/{n}"
		q = self.request(path)
		self.assertTrue(q["approval"])
		self.assertEqual([(p["option"], p["name"]) for p in q["pictures"]],
		                 [(letter, f"{letter} variant.gif") for letter in "ABC"])
		self.assertEqual(q["options"], [])
		self.assertEqual(next(q for q in self.request()["open"] if q["id"] == n)["topic"], "Layout")
		review = path + "/review"
		self.request(path + "/answer", {"answer": "B"}, 409)
		self.request(review, {"action": "approve", "option": "B"}, 400)
		self.request(review, {"action": "approve", "option": "D", "revision": q["revision"]}, 422)
		self.request(review, {"action": "approve", "option": "B", "revision": q["revision"], "note": "Readable"})
		result = self.request(path)
		self.assertFalse(result["open"])
		self.assertFalse(result["answer_handled"])
		self.assertEqual(result["messages"][-1]["decision"],
		                 {"action": "approve", "option": "B", "picture": "B variant.gif", "note": "Readable"})
		self.assertIn("Approved B (B variant.gif)", F.cli("q-show", n, check=True)[1])
		self.assertIn(f"Picture review for Q{n}: approve", F.cli("inbox", check=True)[1])
		self.request(review, {"action": "redo", "note": "Late", "revision": q["revision"]}, 409)

	def test_all_pictures(self):
		"""A single decision covers the proposal, with no individual choice or partial approval."""
		flags = ("--title", "Proposal", "--picture", "A variant.gif", "--picture", "B variant.gif")
		self.assertNotEqual(F.cli("q-add", *flags, "--all-pictures", "Review?")[0], 0)
		_, out = F.cli("q-add", *flags, "--approval", "--all-pictures", "Review?", check=True)
		self.assertIn("all pictures together", out)
		n = int(re.search(r"added Q(\d+)", out)[1])
		q = self.request(f"/{n}")
		self.assertTrue(q["all_pictures"])
		self.assertEqual(q["cli"], "")	# picture approvals are answered in the dashboard
		body = {"action": "approve", "revision": q["revision"]}
		self.request(f"/{n}/review", dict(body, option="A"), 422)
		self.request(f"/{n}/review", body)
		self.assertEqual(self.request(f"/{n}")["messages"][-1]["decision"],
		                 {"action": "approve", "pictures": ["A variant.gif", "B variant.gif"], "note": ""})
		_, out = F.cli("q-add", *flags, "--approval", "Pick one.", check=True)
		self.assertIn("choose one picture (A/B)", out)

	def test_bookmark_archive(self):
		"""A master question stays available through archiving, unbookmarking and bookmarking again."""
		n = self.add("Archived bookmark", "Initial prompt")
		path = f"/{n}"
		open_question = self.request(path)
		self.request(path + "/bookmark", {"bookmarked": True}, method="PATCH")
		row = next(q for q in self.request()["open"] if q["id"] == n)
		self.assertTrue(row["bookmarked"])
		self.assertEqual(row["exchange_count"], 1)
		self.request(path + "/answer", {"answer": "Proceed", "revision": open_question["revision"], "prompt": open_question["prompt"], "chosen": None})
		F.cli("q-reopen", n, "Second prompt", check=True)
		self.assertEqual(self.request(path)["exchange_count"], 2)
		F.cli("q-answer", n, "--date", "2020-01-02", "Approved", check=True)
		F.cli("claim", "reviewer", check=True)
		F.cli("q-handled", n, check=True)
		F.cli("q-done", n, "finished", check=True)
		before = self.request(path)
		self.assertRegex(F.cli("archive-state", "--only", "ledger", "--older-than", 0, check=True)[1], r"archived [1-9]\d* closed item")
		archived = self.request(path)
		self.assertEqual(archived["revision"], before["revision"])
		self.assertEqual(archived["exchange_count"], 2)
		self.assertTrue(archived["can_bookmark"])
		self.assertTrue(next(q for q in self.request()["other"] if q["id"] == n)["bookmarked"])
		self.request(path + "/bookmark", {"bookmarked": False}, method="PATCH")
		self.assertFalse(self.request(path)["bookmarked"])
		self.assertNotIn(n, [q["id"] for q in self.request()["other"]])
		self.request(path + "/bookmark", {"bookmarked": True}, method="PATCH")
		self.assertIn(n, [q["id"] for q in self.request()["other"]])
		self.assertEqual(self.request(path)["revision"], before["revision"])

	def test_bookmark_chat(self):
		"""Bookmarking preserves the revision, the master inbox and the number of exchanges."""
		n = self.request("", {"text": "First question", "project": "First"}, 201)["question_id"]
		path = f"/{n}"
		master = self.client.api.D.M
		inbox_before = master.read_inbox()
		before = self.request(path)
		for body in ({}, {"bookmarked": 1}, {"bookmarked": "true"}, {"bookmarked": True, "revision": 1}):
			self.request(path + "/bookmark", body, 400, "PATCH")
		self.request("/999999999/bookmark", {"bookmarked": True}, 404, "PATCH")
		self.assertEqual(self.request(path + "/bookmark", {"bookmarked": True}, method="PATCH"),
		                 {"question_id": n, "bookmarked": True})
		self.assertEqual(master.read_inbox(), inbox_before)
		self.assertEqual(self.request(path), dict(before, bookmarked=True))
		F.cli("q-reply", n, "First reply", check=True)
		answered = next(q for q in self.request()["other"] if q["id"] == n)
		self.assertEqual((answered["turn"], answered["bookmarked"], answered["exchange_count"]), ("answered", True, 1))
		self.request(path + "/followup", {"text": "Second question", "revision": answered["revision"]})
		self.assertEqual(self.request(path)["exchange_count"], 2)
		F.cli("q-reply", n, "Second reply", check=True)
		q = self.request(path)
		self.request(path + "/close", {"revision": q["revision"]})
		q = self.request(path)
		self.assertEqual(q["exchange_count"], 2)
		self.request(path + "/bookmark", {"bookmarked": False}, method="PATCH")
		self.assertEqual(self.request(path), dict(q, bookmarked=False))

	def test_bookmark_view_preference(self):
		"""The saved Questions filter accepts a boolean and round-trips after a separate read."""
		path = "/api/v2/view-settings"
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		for value, expected in ((True, 200), ("true", 400), (False, 200)):
			layout = {"opts": {"questions": {"onlyBookmarks": value}}}
			code, _, raw = self.client.request("PATCH", path, headers, json.dumps({"layout": layout}).encode())
			self.assertEqual(code, expected, raw)
			if expected == 200:
				code, _, raw = self.client.request("GET", path)
				self.assertEqual(code, 200, raw)
				self.assertEqual(json.loads(raw)["data"]["layout"], layout)

	def test_redo(self):
		"""Missing choices stay labelled, and redo requires a note and releases the linked task."""
		picture = Path(F.PROJ) / "temporary.gif"
		picture.write_bytes(GIF)
		F.cli("t-add", "--title", "Review task", "Wait for the decision", check=True)
		n = self.add("Review variant", "Review this picture", "--approval", "--picture", picture.name)
		F.cli("t-block", 1, "--on", f"Q{n}", check=True)
		picture.unlink()
		path = f"/{n}"
		q = self.request(path)
		self.assertEqual(q["blocking_tasks"], [1])
		self.assertEqual([(p["option"], p["available"]) for p in q["pictures"]], [("A", False)])
		self.request(path + "/review", {"action": "approve", "option": "A", "revision": q["revision"]}, 422)
		self.request(path + "/review", {"action": "redo", "note": " ", "revision": q["revision"]}, 422)
		self.request(path + "/review", {"action": "redo", "note": "Use a wider margin", "revision": q["revision"]})
		self.assertEqual(self.request(path)["messages"][-1]["decision"], {"action": "redo", "note": "Use a wider margin"})
		self.assertFalse(self.request(path)["answer_handled"])
		self.assertIn(f"Picture review for Q{n}: redo", F.cli("inbox", check=True)[1])
		self.assertNotIn("BLOCKED", F.cli("t-show", 1, check=True)[1])
		self.assertNotEqual(F.cli("q-add", "--title", "No choices", "--approval", "Review?")[0], 0)

	def test_topic_export_literal_underline(self):
		"""Setext heading underlines in prompts and decisions remain literal text."""
		n = self.add("Choice", "Pick one\n===", "--topic", "Choices")
		F.cli("q-answer", n, "First\n===", check=True)
		self.request(f"/{n}/export", {"revision": self.request(f"/{n}")["revision"]})
		saved = self.text(Path(F.PROJ) / "docs/decisions" / f"decisions-Q{n}.md")
		self.assertIn("> Pick one\n> " + r"\=\=\=", saved)
		self.assertIn("> First\n> " + r"\=\=\=", saved)

	def test_topic_export(self):
		"""Exports combine both conversation directions and archived decisions within one project."""
		topic = "Plan [spring]"
		n = self.add("Earlier question", "Archived prompt", "--topic", topic, "--project", "First")
		F.cli("q-answer", n, "--date", "2020-01-02", "Archived answer", check=True)
		F.cli("q-handled", n, check=True)
		F.cli("archive-state", "--only", "ledger", "--older-than", 1, check=True)
		other = self.add("Outside group", "Other project prompt", "--topic", topic, "--project", "Second")
		F.cli("q-answer", other, "Other project answer", check=True)
		author = self.request("", {"text": "Author prompt", "project": "First", "topic": topic}, 201)["question_id"]
		F.cli("q-reply", author, "Current answer\nSecond line", check=True)
		path = f"/{author}"
		q = self.request(path)
		self.request(path + "/followup", {"text": "Pending prompt", "revision": q["revision"]})
		result = self.request(path + "/export", {"revision": q["revision"] + 1})
		self.assertEqual(result["decisions"], 2)
		file = Path(F.PROJ) / result["path"]
		saved = file.read_text(encoding="utf-8")
		self.assertEqual(result["path"], f"docs/decisions/decisions-Q{n}.md")
		self.assertTrue(result["message"].endswith(" to " + result["path"]), result)
		self.assertIn(r"# Decisions for Plan \[spring\]", saved)
		self.assertIn("> Archived answer", saved)
		self.assertIn("> Current answer\n> Second line", saved)
		self.assertNotIn("Other project", saved)
		self.assertNotIn("Pending prompt", saved)
		self.assertEqual(self.request(path + "/export", {"revision": self.request(path)["revision"]})["path"], f"docs/decisions/decisions-Q{n}-2.md")
		self.assertEqual(file.read_text(encoding="utf-8"), saved)

	def test_topic_edits(self):
		"""A topic edit preserves the conversation and rejects malformed or stale requests."""
		n = self.request("", {"text": "Question for the master", "project": "First"}, 201)["question_id"]
		path = f"/{n}"
		before = self.request(path)
		self.request(path + "/topic", {"topic": "two\nlines", "revision": before["revision"]}, 422)
		self.request(path + "/topic", {"topic": "Delivery", "revision": before["revision"]})
		self.request(path + "/topic", {"topic": "Stale", "revision": before["revision"]}, 409)
		q = self.request(path)
		self.assertEqual(q["topic"], "Delivery")
		self.assertEqual(q["messages"], before["messages"])
		self.assertEqual(q["turn"], before["turn"])
		self.request(path + "/topic", {"topic": "", "revision": q["revision"]})
		self.assertEqual(self.request(path)["topic"], "")


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

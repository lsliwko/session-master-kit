"""Every project folder keeps its own copy of its ledger history: what is written where, damage, moves, problems, check and restore."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import unittest.mock
from ledger_fixture import legacy
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

STAMP = "2026-01-01T10:00:00+0000"


class Case(unittest.TestCase):
	"""A home and two added projects over temporary folders; the ledger runs in this process with a stand-in for the master."""

	def setUp(self):
		"""Load a private ledger package; the copies are on."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		for name in ("local/docs", "one", "two", "state"):
			(self.root / name).mkdir(parents=True)
		patch = mock.patch.dict(os.environ)
		patch.start()
		self.addCleanup(patch.stop)
		for name in [n for n in os.environ if n.startswith("MASTER_") or n == "SESSION_MASTER_PROJECT_ID"]:
			del os.environ[name]
		self.start()

	def start(self, blocked=None, **tooling):
		"""A new process: load the ledger with the setting on, or with other TOOLING; BLOCKED names another master."""
		config = {"projects": {"one": {"folder": "../one"}, "two": {"folder": "../two", "folders": {"tasks": "records"}}},
		          "tooling": tooling or {"project_history": True}}
		master = tkit.project_master(self.root / "local", self.root / "state", config=config, TOOLING=config["tooling"], KIT_FOLDER="session-master-kit",
		                             LOCK_WAIT=5, master_blocks=lambda me, locked=False: blocked, session_pid=os.getpid,
		                             _read_json=lambda path, default: json.loads(Path(path).read_text(encoding="utf-8")) if os.path.exists(path) else default)	# the lists
		self.ledger = tkit.load("ledger", attrs={"M": master})
		self.path = self.ledger.ledger_path()
		self.revisions = self.module("revisions")
		self.folders = {"home": self.root / "local/docs/history", "one": self.root / "one/docs/tasks/history", "two": self.root / "two/records/history"}

	def module(self, name):
		"""The module NAME of the loaded ledger package."""
		return self.ledger._load(name)

	def write(self, put, ts=STAMP, finished=False):
		"""Save one revision, with FINISHED in the form that the task and question commands use (the whole revision); returns what was
		printed on stderr."""
		err, fields = io.StringIO(), dict(by="tester", project="home", ts=ts, op="set", put=put)
		def save():
			"""Both forms of the call."""
			if finished:
				return self.revisions.publish(self.path, legacy(self.revisions.load(self.path), **fields))
			with unittest.mock.patch.object(self.revisions, "entry", legacy):
				return self.revisions.publish(self.path, **fields)
		with contextlib.redirect_stderr(err):
			self.ledger._with_ledger_lock(save)
		return err.getvalue()

	def compare(self):
		"""Compare all copies as `claim` does; returns the lines about problems."""
		with contextlib.redirect_stderr(io.StringIO()):
			return self.ledger.copies_lines(compare=True)

	def fill(self):
		"""Entries of all projects, one revision of two projects, an agent run and an archive mark."""
		self.write({"T1": task("home", "home text"), "next/T": 9})
		self.write({"T2": task("one", "text of one")})
		self.write({"T3": task("two", "text of two")})
		self.write({"T2/check/4.0": note("both, one"), "T3/check/4.1": note("both, two")})
		self.write({"R:run1": {"run_id": "run1", "agent": "a", "tasks": [2], "project_id": "home"}, "R:run1/usage": {"tokens": 5}})
		self.write({"T1/check/6.0": note("home again")})
		self.write({"archive/T2": {"ts": STAMP, "project_id": "one"}})

	def lines(self, key):
		"""All lines of the copy of KEY in the order of its parts."""
		return [line for part in sorted(self.folders[key].glob("*.jsonl")) for line in part.read_bytes().splitlines()]

	def holders(self, text):
		"""The projects whose copy has TEXT."""
		return [key for key in self.folders if any(text in line for line in self.lines(key))]

	def saved(self):
		"""The lines of the ledger."""
		return Path(self.path).read_bytes().splitlines()

	def edit(self, key, old, new):
		"""Change text of the first part of the copy KEY without a trace in its size and time."""
		part = self.folders[key] / "history-0001.jsonl"
		before, data = part.stat(), part.read_bytes()
		with open(part, "r+b") as f:
			f.write(data.replace(old, new, 1))
		os.utime(part, ns=(before.st_atime_ns, before.st_mtime_ns))
		return data

	def check(self):
		"""The read-only proof; fails with its report unless every copy is complete."""
		lines, good = self.module("project_history").check()
		self.assertTrue(good, "\n".join(lines))
		return lines


def task(project, text):
	"""The value of a task that belongs to PROJECT."""
	return {"added": "2026-01-01", "source": "test", "session": "test", "title": text, "text": text, "stage": "open", "after": [], "project_id": project, "ts": STAMP, "order": [1, 0]}


def note(text):
	"""One dated fact of a task."""
	return {"text": text, "ts": STAMP, "order": [1, 0]}


class Writing(Case):
	"""What a write adds to which copy, and when."""

	def test_lines_of_each_project(self):
		"""Whole lines stay unchanged; a revision of two projects gives each its own part; no text reaches another project."""
		self.fill()
		saved = self.saved()
		self.assertEqual(self.lines("home"), [saved[0], saved[5]])
		self.assertEqual([self.lines("one")[i] for i in (0, 2, 3)], [saved[1], saved[4], saved[6]])
		self.assertEqual([json.loads(self.lines(key)[1]) for key in ("one", "two")],
		                 [dict(json.loads(saved[3]), put={ref: json.loads(saved[3])["put"][ref]}, part=[2, [at]]) for at, ref in enumerate(("T2/check/4.0", "T3/check/4.1"))])
		for key, others in (("home", ("one", "two")), ("one", ("two",)), ("two", ("text of one", "both, one"))):
			self.assertFalse([line for line in self.lines(key) for text in others if text.encode() in line], key)
		self.assertEqual((self.folders["one"] / ".gitattributes").read_bytes(), b"*.jsonl -text merge=union\n")
		self.assertIn("all copies together: the same as the ledger, byte for byte (7 revisions)", self.check())

	def test_findings_go_by_their_tasks(self):
		"""A finding and its verdicts are in the copies of its tasks' projects and follow a task that moves."""
		self.fill()
		self.write({"V:1": {"id": 1, "tasks": [2], "claim": "secret one"}})
		self.write({"V:1/1": {"verdict": "accepted", "reason": "secret verdict"}})
		self.assertEqual([self.holders(text) for text in (b"secret one", b"secret verdict")], [["one"], ["one"]])
		self.check()
		self.write({"T2": task("two", "text of two, moved")})
		self.assertEqual([self.holders(text) for text in (b"secret one", b"secret verdict")], [["one", "two"], ["one", "two"]])
		self.check()
		moved = [line for key in self.folders for line in self.lines(key) if line.startswith(b'{"moved"')]
		self.assertFalse([line for line in moved if b'"V:' in line], moved)	# a finding follows its tasks and is never moved itself
		self.write({"V:2": {"id": 2, "tasks": [70], "claim": "early finding"}})
		self.write({"T70": task("one", "70")})
		self.assertEqual(self.holders(b"early finding"), ["home", "one"])	# recorded before its task was
		self.check()
		rows = [(None, None, {"put": {"V:7": {}, "V:7/1": {}}})]
		self.assertEqual(self.module("project_lines")._next_ids(rows), self.revisions.State().next_ids)

	def test_owners(self):
		"""A memory entry belongs to its own project, a run to the projects of all its tasks, and a task that names no project to the home."""
		self.fill()
		self.write({"M4": {"project_id": "one", "text": "a memory"}})
		self.write({"T8": {"title": "old", "stage": "open"}})
		self.write({"R:run2": {"run_id": "run2", "agent": "a", "tasks": [3, 8], "project_id": "one"}})
		self.assertEqual([self.holders(text) for text in (b"a memory", b'"R:run2"')], [["one"], ["home", "two"]])
		self.check()

	def test_nothing_else_is_written(self):
		"""A project folder gets the copy only; the mark is beside the ledger database of the home."""
		self.fill()
		self.assertEqual(sorted(p.name for p in (self.root / "one").rglob("*") if p.is_file()), [".gitattributes", "history-0001.jsonl"])
		self.assertEqual(len(list((self.root / "local/.smk/db").glob("*.copies.json"))), 1)

	def test_ledger_first(self):
		"""A write that fails in the ledger leaves every copy as it was."""
		self.fill()
		before = {key: self.lines(key) for key in self.folders}
		with mock.patch.object(self.module("database"), "_append", side_effect=OSError("no space")), self.assertRaises(OSError):
			self.write({"T2/check/8.0": note("lost")})
		self.assertEqual({key: self.lines(key) for key in self.folders}, before)
		self.write({"T2/check/8.0": note("kept")})
		self.check()

	def test_append_without_reading(self):
		"""While the mark fits, a write reads no copy; after any change of a file, or in a new process on a changed one, it compares."""
		self.fill()
		history = self.module("project_history")
		with mock.patch.object(history, "compare", side_effect=AssertionError("compared")):
			self.assertEqual(self.write({"T2/check/8.0": note("fast")}), "")
		part = self.folders["one"] / "history-0001.jsonl"
		part.write_bytes(b"".join(part.read_bytes().splitlines(True)[2:]))
		self.write({"T3/check/9.0": note("other project")})
		self.check()

	def test_off(self):
		"""Without the setting nothing is written or loaded, and a ledger named by the environment never touches a project."""
		self.start(project_history=False)
		self.fill()
		self.assertNotIn("smk.ledger.project_history", self.ledger._OWN)
		self.assertEqual(self.ledger.copies_lines(compare=True), [])
		with self.assertRaisesRegex(Exception, "tooling.project_history"):
			self.ledger.ledger_copies()
		self.start()
		os.environ["MASTER_LEDGER_FILE"] = self.path = str(self.root / "local/docs/other.jsonl")
		self.fill()
		self.assertEqual([path for key in self.folders for path in self.folders[key].glob("*")], [])
		self.assertEqual(list((self.root / "local/.smk/db").glob("*.copies.json")), [])

	def test_switched_on_later(self):
		"""The first write with the setting copies the whole history."""
		self.start(project_history=False)
		self.fill()
		self.start()
		self.assertEqual(self.ledger.copies_lines(), ["PROJECT COPIES: not written yet -> master.py ledger-copies"])
		self.write({"T1/check/8.0": note("first with copies")})
		self.assertEqual(len(self.lines("one")), 4)
		self.check()

	def test_project_added_later(self):
		"""The first write after a project was registered gives it its whole history."""
		config = self.ledger._load("host").up("PROJECT_RECORD").registry
		row = config.rows.pop("two")
		self.fill()
		self.assertFalse(self.folders["two"].exists())
		config.rows["two"] = row
		self.write({"T1/check/8.0": note("next")})
		self.assertEqual((len(self.lines("two")), self.ledger.copies_lines()), (2, []))
		self.check()

	def test_compare_is_complete(self):
		"""A comparison reads every line, runs under the ledger lock, is for the master only and stays out of a source checkout."""
		self.fill()
		history, store = self.module("project_history"), self.module("store")
		held, real = [], history._compare_one
		def spy(*args, **kw):
			"""Note whether the lock is held."""
			held.append(store._LEDGER_LOCK_HELD[0])
			return real(*args, **kw)
		self.edit("one", b"text of one", b"TEXT of one")
		self.assertEqual(self.ledger.copies_lines(), [])
		with mock.patch.object(history, "_compare_one", spy), contextlib.redirect_stderr(io.StringIO()):
			self.assertIn("differs from revision 2", self.ledger.copies_lines(compare=True)[0])
			history.check()
		self.assertEqual(held, [1] * 6)
		with mock.patch.object(store, "kit_checkout_guard", side_effect=self.module("project_history").KitError("a checkout")):
			self.assertEqual(self.ledger.copies_lines(compare=True), ["PROJECT COPIES: not compared (a checkout)"])
		self.start(blocked="another session")
		with self.assertRaisesRegex(Exception, "written only by the master"):
			self.ledger.ledger_copies()

	def test_parts(self):
		"""A full part is followed by a new one, also within one large addition."""
		with mock.patch.object(self.module("project_history"), "PART_BYTES", 300):
			self.fill()
			self.assertGreater(len(list(self.folders["one"].glob("*.jsonl"))), 1)
			shutil.rmtree(self.folders["one"])
			self.write({"T1/check/8.0": note("next")})
			self.assertGreater(len(list(self.folders["one"].glob("*.jsonl"))), 1)
		self.check()

	def test_full_part(self):
		"""A part that is exactly full is closed, new lines go to the newest part, and no size limit leads to an endless addition."""
		self.fill()
		history, folder = self.module("project_history"), self.folders["one"]
		def count(limit, n):
			"""Add one line with the limit LIMIT; returns the number of lines in every part."""
			with mock.patch.object(history, "PART_BYTES", limit):
				self.assertEqual(self.write({"T2/check/%d.0" % n: note("more")}), "")
			return [len(part.read_bytes().splitlines()) for part in sorted(folder.glob("*.jsonl"))]
		self.assertEqual(count((folder / "history-0001.jsonl").stat().st_size, 8), [4, 1])
		self.assertEqual(count(10 ** 6, 9), [4, 2])
		self.assertEqual([count(limit, 10 + i)[2:] for i, limit in enumerate((1, 0, -1))], [[1], [1, 1], [1, 1, 1]])
		self.check()


class Damage(Case):
	"""Copies that lag, are damaged, changed or gone."""

	def test_repaired_by_the_next_write(self):
		"""A cut line, a missing block, doubled lines, a missing part and a missing folder: only missing lines are added."""
		self.fill()
		part, folder = self.folders["one"] / "history-0001.jsonl", self.folders["one"]
		def cut(at):
			"""Cut the file off AT bytes."""
			return lambda: os.truncate(part, at)
		size = part.stat().st_size
		moved = b'{"moved":{"T2":"one'
		damages = {"cut": cut(size - 7), "cut number": cut(size - len(self.lines("one")[-1]) + 9), "cut inside a part": cut(len(self.lines("one")[0]) + 200),
		           "no line end": cut(size - 1), "block": lambda: part.write_bytes(b"".join(part.read_bytes().splitlines(True)[2:])),
		           "doubled": lambda: part.write_bytes(part.read_bytes() * 2), "cut moved line": lambda: part.write_bytes(part.read_bytes() + moved),
		           "cut doubled line": lambda: part.write_bytes(part.read_bytes() + self.lines("one")[0][:40]),
		           "gone": part.unlink, "folder": lambda: shutil.rmtree(folder)}
		for i, (name, damage) in enumerate(damages.items()):
			with self.subTest(name):
				damage()
				before = part.read_bytes() if part.exists() else b""
				self.assertEqual(self.write({"T1/check/%d.0" % (8 + i): note(name)}), "")
				after = part.read_bytes()
				self.assertTrue(after.startswith(before[:before.rfind(b"\n") + 1]), "a line was changed")
				self.assertTrue(after.endswith(b"\n"), "the next line would be joined to the cut one")
				self.check()

	def test_cut_at_every_byte(self):
		"""A last line of any kind, the newest revision included, is dropped wherever it was cut off and comes back complete."""
		self.fill()
		self.write({"T4": task("one", "moves")})
		self.write({"T4": task("two", "moves"), "T2/check/9.0": note("nine")})
		self.write({"T1/check/10.0": note("ten")})
		history, checked = self.module("project_history"), 0
		copies, ledger = history._copies(), history._Ledger(self.path)
		for key in self.folders:
			part, lines = self.folders[key] / "history-0001.jsonl", self.lines(key)
			for i, line in enumerate(lines):
				rest = b"".join(other + b"\n" for other in lines[:i] + lines[i + 1:])
				needed = key != "one" or b'{"T4":{' not in line	# the former project of T4 does not get it again
				for at in range(1, len(line) + 1):
					part.write_bytes(rest + line[:at])
					problem = history._compare_one(copies[key], ledger)[1]["problem"]
					again = [json.loads(x) for x in part.read_bytes()[len(rest):].splitlines()]
					self.assertEqual((problem, part.read_bytes()[:len(rest)] == rest, len(again)), ("", True, needed), (key, i, at))
					self.assertEqual([dict(row, n=0) for row in again], [dict(json.loads(line), n=0)] * needed)
					checked += 1
		self.assertGreater(checked, 1500)
		self.check()

	def test_never_overwritten(self):
		"""A changed line, a file or a last line that is not from the ledger, a later revision and a link freeze this copy only."""
		self.fill()
		part = self.folders["one"] / "history-0001.jsonl"
		good, elsewhere = part.read_bytes(), self.root / "elsewhere"
		later = json.dumps(dict(json.loads(self.saved()[0]), n=999)).encode()
		def link():
			"""Put a link to a file outside the project in the place of the part."""
			elsewhere.write_bytes(good)
			part.unlink()
			part.symlink_to(elsewhere)
		def content(data):
			"""Replace the part."""
			return lambda: part.write_bytes(data)
		cases = {"changed": (content(good.replace(b"text of one", b"TEXT of one", 1)), "differs from revision 2"),
		         "changed part line": (content(good.replace(b"both, one", b"BOTH, one", 1)), "differs from revision 4"),
		         "foreign": (content(b"a list of my own\n"), "is not from the ledger"), "foreign JSON": (content(b'{"n":1}\n'), "is not from the ledger"),
		         "foreign last line": (content(good + b"my note"), "is not from the ledger"),
		         "changed last line": (content(good[:-30] + b"mine"), "is not from the ledger"),
		         "later": (content(good + later + b"\n"), "has revision 999, but the ledger ends at"), "link": (link, "is no regular file")}
		for i, (name, (damage, words)) in enumerate(cases.items()):
			with self.subTest(name):
				if name == "link" and os.name == "nt":
					self.skipTest("links need a privilege")
				written = os.stat(part)
				damage()
				if name != "link":	# a later edit has a later time; a coarse file clock (4 ms steps) can give it the time of the last write
					os.utime(part, ns=(written.st_atime_ns, written.st_mtime_ns + 10 ** 9))
				before = part.read_bytes()
				self.assertIn(words, self.write({"T2/check/%d.0" % (8 + 2 * i): note(name), "T1/check/%d.0" % (8 + 2 * i): note(name)}))
				self.assertEqual(self.write({"T2/check/%d.0" % (9 + 2 * i): note(name)}), "", "reported twice")
				self.assertEqual(part.read_bytes(), before)
				self.assertIn(name.encode(), self.lines("home")[-1], "the other copies go on")
				state = self.ledger.copies_lines()
				self.assertTrue(len(state) == 1 and "one" in state[0] and words in state[0], state)
				lines, complete = self.module("project_history").check()
				self.assertFalse(complete)
				self.assertFalse([line for line in lines if line.startswith("one alone")], "facts of a copy that was not read")
				with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
					self.assertEqual((self.ledger.ledger_copies(check_only=True), self.ledger.ledger_copies()), (1, 1), "exit codes")
				part.unlink()
				part.write_bytes(good)
				self.write({"T1/check/%d.5" % (9 + 2 * i): note("corrected")})
				self.assertEqual(self.ledger.copies_lines(), [])
				self.check()
				good = part.read_bytes()
		with contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual((self.ledger.ledger_copies(check_only=True), self.ledger.ledger_copies()), (0, 0), "exit codes")

	def test_lines_of_another_project(self):
		"""A line with a key that never belonged to the project freezes the copy and is named; lines of its own past stay valid."""
		self.fill()
		self.write({"next/Q": 5, "next/M": 3})
		self.write({"T2": task("two", "text of one")})
		self.write({"T2/check/10.0": note("ten")})
		saved, part = self.saved(), self.folders["one"] / "history-0001.jsonl"
		good, home = part.read_bytes(), self.lines("home")
		cases = {"whole line": (saved[2], "T3"), "part": (self.lines("two")[1], "T3/check/4.1"), "line of two projects": (saved[3], "T3/check/4.1"),
		         "line of the home": (saved[5], "T1/check/6.0"), "counters": (saved[7], "next/M"), "note": (b'{"moved":{"T3":"home"},"n":5}', "T3"),
		         "the move away": (saved[8], "T2"), "after the move": (saved[9], "T2/check/10.0")}
		for i, (name, (line, key)) in enumerate(cases.items()):
			with self.subTest(name):
				part.write_bytes(good + line + b"\n")
				words = "has %s, which never belonged to this project" % key
				self.assertIn("one: line %d of %s %s" % (len(good.splitlines()) + 1, part, words), self.write({"T1/check/%d.0" % (20 + i): note(name)}))
				self.assertEqual(part.read_bytes(), good + line + b"\n")
				self.assertIn(words, "".join(self.ledger.copies_lines()))
				lines, complete = self.module("project_history").check()
				self.assertEqual((complete, any(words in line for line in lines)), (False, True), lines)
				part.write_bytes(good)
				self.assertEqual(self.compare(), [])
				self.check()
		self.assertEqual((part.read_bytes(), self.lines("home")[:len(home)]), (good, home))

	def test_exchanged_folders(self):
		"""Two folders exchanged in the settings, or a new project that starts as a copy of another one: nothing is added to either file."""
		self.fill()
		rows = self.ledger._load("host").up("PROJECT_RECORD").registry.rows
		before = {key: self.lines(key) for key in self.folders}
		rows["one"], rows["two"] = rows["two"], rows["one"]
		self.write({"T2/check/8.0": note("a"), "T3/check/8.1": note("b")})
		self.assertEqual({key: self.lines(key) for key in ("one", "two")}, {key: before[key] for key in ("one", "two")})
		self.assertEqual([line.split(": ")[1] for line in self.ledger.copies_lines()], ["one", "two"])
		rows["one"], rows["two"] = rows["two"], rows["one"]
		self.write({"T1/check/9.0": note("back")})
		self.check()
		shutil.copytree(self.root / "one", self.root / "three")
		rows["three"], copied = {"folder": str(self.root / "three"), "name": "three"}, self.lines("one")
		self.assertIn("three: line 1 of ", self.write({"T9": task("three", "text of three")}))
		self.folders["three"] = self.root / "three/docs/tasks/history"
		self.assertEqual((self.lines("three"), self.holders(b"text of three")), (copied, []))
		self.assertEqual([line.split(": ")[1] for line in self.compare()], ["three"])
		self.assertFalse(self.module("project_history").check()[1])

	def test_line_numbers(self):
		"""A line one revision ahead of the ledger, or with a number that is no integer, freezes the copy and is named."""
		self.fill()
		part, line = self.folders["one"] / "history-0001.jsonl", self.lines("one")[0]
		good, ahead = part.read_bytes(), len(self.saved()) + 1
		for name, data, words in (("revision ahead", line.replace(b'"n":2,', b'"n":%d,' % ahead), "has revision %d, but the ledger ends at %d" % (ahead, ahead - 1)),
		                          ("note ahead", b'{"moved":{"T2":"two"},"n":%d}' % ahead, "has revision %d, but" % ahead),
		                          *((word % n.decode(), word.encode() % n, "is not from the ledger") for n in (b"1.5", b"true", b'"3"')
		                            for word in ('{"moved":{"T2":"two"},"n":%s}', '{"v":2,"n":%s,"put":{"T2":1}}'))):
			with self.subTest(name):
				self.assertNotEqual(data, line)
				part.write_bytes(good + data + b"\n")
				problem = self.compare()[0]
				self.assertIn("one: line 5 of ", problem)
				self.assertIn(words, problem)
				self.assertEqual(part.read_bytes(), good + data + b"\n")

	def test_lost_ledger_is_named(self):
		"""`ledger-copies` without the ledger file names the missing ledger and leaves every copy as it is."""
		self.fill()
		before = {key: self.lines(key) for key in self.folders}
		os.unlink(self.path)
		err = io.StringIO()
		with self.assertRaisesRegex(Exception, "Missing project ledger"), contextlib.redirect_stderr(err):
			self.ledger.ledger_copies()
		self.assertEqual(err.getvalue(), "", "no copy is called damaged")
		self.assertEqual({key: self.lines(key) for key in self.folders}, before)

	def test_attributes(self):
		"""A missing, empty or cut-off .gitattributes is written again by the next write of any project and by a comparison that adds no
		line; one with other content and a link are the user's own."""
		self.fill()
		file, i = self.folders["one"] / ".gitattributes", 10
		whole = file.read_bytes()
		for data in (None, b"", whole[:12]):
			for compare in (False, True):
				with self.subTest(data=data, compare=compare):
					file.unlink() if data is None else file.write_bytes(data)
					lines, good = self.module("project_history").check()
					self.assertEqual((good, "one: 4 revisions, its .gitattributes is missing or cut off" in lines), (False, True), lines)
					self.assertFalse(self.compare() if compare else self.write({"T1/check/%d.0" % i: note("next")}))
					self.assertEqual(file.read_bytes(), whole)
					self.check()
					i += 1
		file.unlink()
		os.truncate(self.folders["one"] / "history-0001.jsonl", 20)
		self.assertIn("one: 0 revisions, 4 lines behind the ledger", self.module("project_history").check()[0])
		files, real = self.module("project_history").PC.state_files(), self.module("project_history").PC.state_files()._read_bytes
		def refuse(path):
			"""Refuse the .gitattributes."""
			if Path(path) == file:
				raise PermissionError(13, "refused")
			return real(path)
		file.write_bytes(b"")
		with mock.patch.object(files, "_read_bytes", refuse):
			self.assertEqual((self.compare(), file.read_bytes()), ([], b""), "one that cannot be read stays")
		shutil.rmtree(self.folders["one"])
		self.folders["one"].mkdir()
		file.write_bytes(b"")	# a writer stopped here
		self.write({"T1/check/30.0": note("next")})
		self.assertEqual((file.read_bytes(), len(self.lines("one"))), (whole, 4))
		for own in (whole[:-1].replace(b" merge=union", b"\n"), b"mine\n" + whole):
			file.write_bytes(own)
			self.write({"T2/check/%d.0" % i: note("next")})
			self.assertEqual((self.compare(), file.read_bytes()), ([], own))
			self.check()
			i += 1
		if os.name != "nt":
			file.unlink()
			file.symlink_to(self.root / "elsewhere")
			self.write({"T2/check/%d.0" % i: note("next")})
			self.assertEqual((self.compare(), (self.root / "elsewhere").exists()), ([], False))

	def test_every_change_is_seen(self):
		"""The mark holds the size and the identity of a file too: a replaced or shortened one with the same time is compared."""
		self.fill()
		part = self.folders["one"] / "history-0001.jsonl"
		data, stat, other = part.read_bytes(), part.stat(), part.with_name("other")
		other.write_bytes(data.replace(b"text of one", b"TEXT of one"))
		os.utime(other, ns=(stat.st_atime_ns, stat.st_mtime_ns))
		os.replace(other, part)
		self.assertIn("differs from revision 2", self.write({"T1/check/8.0": note("replaced")}))
		part.write_bytes(data)
		self.assertEqual(self.compare(), [])
		stat = part.stat()
		os.truncate(part, data.index(b"\n") + 1)
		os.utime(part, ns=(stat.st_atime_ns, stat.st_mtime_ns))
		self.write({"T1/check/9.0": note("shortened")})
		self.check()

	def test_damaged_mark(self):
		"""A mark with other content counts as none: the next write compares and renews it."""
		self.fill()
		mark = next((self.root / "local/.smk/db").glob("*.copies.json"))
		for i in range(7):
			good = json.loads(mark.read_text())
			bad = ({"n": good["n"]}, dict(good, copies=[]), dict(good, copies=dict(good["copies"], one=3)), dict(good, copies=dict(good["copies"], one={})),
			       dict(good, copies=dict(good["copies"], one={"files": good["copies"]["one"]["files"]})), dict(good, copies=dict(good["copies"], one={"problem": ""})),
			       {"n": good["n"], "copies": good["copies"]})[i]
			with self.subTest(bad=bad):
				mark.write_text(json.dumps(bad))
				self.assertEqual(self.write({"T5": task("three", "not registered"), "T2/check/%d.0" % (8 + i): note("next")}), "")
				self.assertEqual(len(self.lines("one")), 5 + i)
				self.assertEqual(self.ledger.copies_lines(), ["PROJECT COPIES: three: not a registered project; its history is only in the ledger"])

	def test_file_put_back_during_a_write(self):
		"""Another program puts an older file back before, during or after an addition: that is reported, nothing is cut or filled, and the next
		undisturbed write completes the copy."""
		self.fill()
		history, part = self.module("project_history"), self.folders["one"] / "history-0001.jsonl"
		old = part.read_bytes()
		def put_back():
			"""What a checkout does: a new file with the older content."""
			part.with_name("new").write_bytes(old)
			os.replace(part.with_name("new"), part)
		def disturbed(real, first):
			"""The function REAL with the exchange of the file of `one` before it (FIRST) or after it."""
			def call(copy, *args):
				"""The exchange counts for one copy."""
				if copy.key == "one" and first:
					put_back()
				done = real(copy, *args)
				if copy.key == "one" and not first:
					put_back()
				return done
			return call
		places = {"before": (history, "_write", True), "during": (history.Copy, "append", True), "after": (history.Copy, "append", False)}
		for i, (name, (place, function, first)) in enumerate(places.items()):
			for compare in (False, True):
				with self.subTest(name, compare=compare):
					n = 10 * (i + 1) + 5 * compare
					self.assertEqual(self.write({"T2/check/%d.0" % n: note("a longer copy")}), "")
					if compare:
						os.truncate(part, part.stat().st_size - 9)
					with mock.patch.object(place, function, disturbed(getattr(place, function), first)):
						said = "".join(self.compare()) if compare else self.write({"T2/check/%d.1" % n: note("disturbed")})
					self.assertIn("one: was changed by another program during the write", said)
					self.assertTrue(part.read_bytes().startswith(old))
					self.assertEqual(part.read_bytes()[len(old):].count(b"\n"), int(name == "during"))
					self.assertEqual(self.write({"T1/check/%d.2" % n: note("undisturbed")}), "")
					self.assertEqual(self.ledger.copies_lines(), [])
					self.check()

	def test_part_in_other_letter_case(self):
		"""A part that was renamed to other letter case stays the part it is, also where the file system tells both names apart."""
		self.fill()
		folder = self.folders["one"]
		(folder / "history-0001.jsonl").rename(folder / "aside")
		part = (folder / "aside").rename(folder / "History-0001.jsonl")
		size = part.stat().st_size
		for _ in range(3):
			self.assertEqual((self.module("project_history").refresh()[0]["one"], part.stat().st_size), (0, size))
		self.write({"T2/check/8.0": note("next")})
		self.assertEqual((sorted(os.listdir(folder)), len(self.lines("one"))), ([".gitattributes", "History-0001.jsonl"], 5))
		self.check()

	def test_missing_project(self):
		"""The folder of a missing project is never created; one warning; everything is added when it is back."""
		self.fill()
		os.rename(self.root / "one", self.root / "away")
		self.assertIn("one: the project folder", self.write({"T2/check/8.0": note("a")}))
		self.assertEqual(self.write({"T2/check/9.0": note("b")}), "")
		self.assertFalse((self.root / "one").exists())
		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			self.assertIn("is missing", self.ledger.copies_lines(compare=True)[0])
		self.assertEqual(err.getvalue(), "")
		os.rename(self.root / "away", self.root / "one")
		self.write({"T1/check/10.0": note("c")})
		self.check()
		shutil.rmtree(self.root / "one")
		self.write({"T1/check/11.0": note("d")})
		(self.root / "one").mkdir()
		self.write({"T1/check/12.0": note("back, but empty")})
		self.check()

	def test_unreadable_folder(self):
		"""A folder that cannot be listed is reported, not taken for an empty one: what is missing afterwards is added at once."""
		self.fill()
		real = os.listdir
		def refuse(path="."):
			"""Refuse the history of `one`."""
			if Path(path) == self.folders["one"]:
				raise PermissionError(13, "refused")
			return real(path)
		with mock.patch.object(os, "listdir", refuse):
			self.assertIn("one: could not be read", self.write({"T2/check/8.0": note("a")}))
			self.assertEqual(len(self.ledger.copies_lines()), 1)
		for name in real(self.folders["one"]):
			(self.folders["one"] / name).unlink()
		self.write({"T1/check/9.0": note("b")})
		self.check()

	def test_failed_read(self):
		"""Copies that cannot be read are reported and tried again after a minute, also when the clock was set back meanwhile."""
		self.fill()
		history = self.module("project_history")
		for i, step in enumerate((100, -100)):
			clock = history.time.time()
			with mock.patch.object(history.Copy, "read", side_effect=PermissionError(13, "refused")):
				self.assertEqual(["could not be read" in line for line in self.compare()], [True] * 3)
			with mock.patch.object(history, "compare", side_effect=AssertionError("compared")):
				self.assertEqual(self.write({"T2/check/%d.0" % (8 + 2 * i): note("a")}), "")
			self.assertEqual(len(self.ledger.copies_lines()), 3)
			with mock.patch.object(history.time, "time", return_value=clock + step):
				self.write({"T1/check/%d.0" % (9 + 2 * i): note("b")})
			self.assertEqual(self.ledger.copies_lines(), [])
			self.check()

	def test_check_without_entries(self):
		"""A project without entries gets no folder; a copy with a problem fails the proof there too, and so do other facts."""
		self.write({"T1": task("home", "home text")})
		self.check()
		self.assertEqual((self.compare(), self.folders["one"].exists()), ([], False))
		with mock.patch.object(self.module("project_history"), "_alone", return_value={}):
			lines, good = self.module("project_history").check()
		self.assertEqual((good, "home alone: NOT the same facts as the ledger" in lines), (False, True))
		os.rename(self.root / "one", self.root / "away")
		self.assertFalse(self.module("project_history").check()[1])

	@unittest.skipIf(os.name == "nt", "links need a privilege")
	def test_folder_outside_the_project(self):
		"""A records folder that leads out of the project is reported; nothing is written there."""
		(self.root / "elsewhere").mkdir()
		(self.root / "one/docs").symlink_to(self.root / "elsewhere")
		self.write({"T1": task("home", "home text"), "T2": task("one", "text of one")})
		self.assertEqual(list((self.root / "elsewhere").iterdir()), [])
		self.assertEqual(len(self.lines("home")), 1)
		self.assertIn("PROJECT COPIES: one: ", "".join(self.ledger.copies_lines()))
		self.assertFalse(self.module("project_history").check()[1])
		(self.root / "one/docs").unlink()
		(self.root / "one/docs/tasks").mkdir(parents=True)
		self.folders["one"].symlink_to(self.root / "elsewhere")	# only the last folder is a link
		self.write({"T2/check/2.0": note("next")})
		self.assertEqual(list((self.root / "elsewhere").iterdir()), [])
		self.assertIn("PROJECT COPIES: one: ", "".join(self.ledger.copies_lines()))

	def test_failed_write(self):
		"""A full disk is the problem of one copy: the write is saved, the others go on, and a later write tries again."""
		self.fill()
		history = self.module("project_history")
		real, clock = history.Copy.append, history.time.time()
		def full(copy, lines):
			"""Half a line reaches the file of `one`."""
			if copy.key != "one":
				return real(copy, lines)
			with open(copy.parts()[-1], "ab") as f:
				f.write(lines[0][:20])
			raise OSError("disk full")
		with mock.patch.object(history.Copy, "append", full):
			self.assertIn("disk full", self.write({"T2/check/8.0": note("a"), "T3/check/8.1": note("a")}))
		self.assertEqual(json.loads(self.lines("two")[-1])["n"], 8)
		self.assertIn("disk full", self.ledger.copies_lines()[0])
		with mock.patch.object(history, "compare", side_effect=AssertionError("compared")):
			self.assertEqual(self.write({"T2/check/9.0": note("b")}), "")
		with mock.patch.object(history.time, "time", return_value=clock + 100):
			self.write({"T1/check/10.0": note("c")})
		self.check()

	def test_stopped_between_ledger_and_copies(self):
		"""Whatever goes wrong after the save does not fail the write, and the next one brings the copies up."""
		self.fill()
		with mock.patch.object(self.module("project_history"), "_copies", side_effect=RuntimeError("stop")):
			self.assertIn("RuntimeError: stop", self.write({"T2/check/8.0": note("a")}))
		self.assertEqual(len(self.saved()), 8)
		self.assertEqual(self.module("project_history").check()[1], False)
		self.write({"T1/check/9.0": note("b")})
		self.check()
		with mock.patch.object(self.module("project_history").database, "_connect", side_effect=self.module("project_history").sqlite3.Error("busy")):
			self.assertIsNone(self.module("project_history")._before("x", {"T2": 1}))
		with mock.patch.object(self.module("project_history"), "_before", return_value=None):
			self.assertEqual(self.write({"T2": task("two", "text of one")}), "")
		self.check()

	def test_stopped_before_the_database(self):
		"""A writer stops after the ledger line of a move, before the database has it: the next write of that entry goes to its new project
		only, with and without a comparison in between."""
		self.fill()
		database = self.module("database")
		append = database._append
		def stop(*args):
			"""The line is in the ledger, then the process ends."""
			append(*args)
			raise KeyboardInterrupt
		for i, (compare, owner) in enumerate(((True, "two"), (False, "one"), (True, "home"))):
			with self.subTest(owner):
				with mock.patch.object(database, "_append", stop), mock.patch.object(database.busy, "cut_back"), \
				     self.assertRaises(KeyboardInterrupt):	# an ended process takes nothing back
					self.write({"T2": task(owner, "text of one")})
				if compare:
					self.assertEqual(self.compare(), [])
				text = "text only for " + owner
				self.write({"T2/check/%d.0" % (10 + i): note(text)})
				self.assertEqual(self.holders(text.encode()), [owner])
				self.check()


class Moving(Case):
	"""An entry that changes its project, and entries of a project without a folder."""

	def facts(self, key):
		"""The facts of T2 that the copy of KEY alone gives."""
		history = self.module("project_history")
		rows = history._rows([(str(p), p.read_bytes()) for p in sorted(self.folders[key].glob("*.jsonl"))], [])
		state = self.revisions.replay(history._filled(history._alone(rows), len(self.saved())))
		return [fact for fact in self.module("records").facts(state) if (fact["kind"], fact["id"]) == ("t", 2)]

	def test_whole_history_follows(self):
		"""The new project gets every earlier line, all runs included; the former one keeps its lines and notes the new owner."""
		self.fill()
		self.write({"R:run2": {"run_id": "run2", "agent": "b", "tasks": [2], "project_id": "home"}})
		old = self.lines("one")
		self.write({"T2": task("two", "text of one")})
		self.assertEqual(self.lines("one"), old + [json.dumps({"moved": {"T2": "two"}, "n": 9, "v": 3}, separators=(",", ":")).encode()])
		whole = self.module("records").facts(self.revisions.load(self.path))
		self.assertEqual(self.facts("two"), [fact for fact in whole if (fact["kind"], fact["id"]) == ("t", 2)])
		self.assertEqual([self.holders(run) for run in (b'"R:run1"', b'"R:run2"')], [["one", "two"]] * 2)
		self.check()
		self.write({"T2": task("one", "text of one")})
		self.assertEqual([json.loads(line)["moved"] for line in self.lines("one") if b'"moved"' in line], [{"T2": "two"}, {"T2": "one"}])
		self.check()

	def test_moved_after_its_first_revision(self):
		"""An entry that belonged to a project at the first revision only leaves a valid copy there, and comes back whole to one that holds
		nothing but the note of its move."""
		self.write({"T1": task("one", "short stay")})
		self.write({"T1": task("two", "short stay")})
		self.assertEqual((self.compare(), len(self.lines("one"))), ([], 2))
		(self.folders["one"] / "history-0001.jsonl").write_bytes(self.lines("one")[-1] + b"\n")
		self.write({"T1": task("one", "short stay")})
		self.assertIn(self.saved()[0], self.lines("one"))
		self.check()

	def test_fact_before_its_entry(self):
		"""A fact that is older than its entry was the home's until then; a comparison brings it to the project of the entry."""
		self.fill()
		self.write({"T7/check/8.0": note("early")})
		self.assertEqual((self.compare(), self.holders(b"early")), ([], ["home"]))
		self.write({"T7": task("one", "seven")})
		self.assertEqual((self.compare(), self.holders(b"early")), ([], ["home", "one"]))
		self.assertIn("one alone: the same facts as the ledger", self.module("project_history").check()[0])

	def test_facts_saved_before_their_entry(self):
		"""Facts that are older than their task, question or run reach its project with the write that adds it; other new entries need no
		comparison."""
		self.fill()
		self.write({"T70/assessment/8.0": note("early 70"), "R:run4/files": ["early run"], "R:run5/files": ["early free run"]})
		self.write({"T80/assessment/8.0": note("early 80")})
		with mock.patch.object(self.module("project_history"), "compare", side_effect=AssertionError("compared")):
			self.assertEqual(self.write({"T7": task("one", "seven"), "T8": task("two", "eight")}), "")
		for put, text, owners in (({"T70": task("one", "70")}, b"early 70", ["home", "one"]), ({"T80": task("home", "80")}, b"early 80", ["home"]),
		                          ({"R:run4": {"run_id": "run4", "agent": "a", "tasks": [3], "project_id": "home"}}, b"early run", ["home", "two"]),
		                          ({"R:run5": {"run_id": "run5", "agent": "a", "project_id": "one"}}, b"early free run", ["home", "one"])):
			with self.subTest(text):
				self.assertEqual((self.write(put), self.holders(text)), ("", owners))
				self.check()

	def test_finished_revision(self):
		"""The task and question commands hand over the whole revision: a move is seen there too."""
		self.fill()
		self.write({"T2": task("two", "text of one")}, finished=True)
		self.assertIn(b'{"moved":{"T2":"two"},"n":8,"v":3}', self.lines("one"))
		self.write({"T2/check/9.0": note("only for two")}, finished=True)
		self.assertEqual(self.holders(b"only for two"), ["two"])
		self.check()

	def test_only_the_note_is_left(self):
		"""An entry comes back to a copy that holds nothing but the note of its move: the later note names the owner again."""
		self.fill()
		self.write({"T2": task("two", "text of one")})
		(self.folders["one"] / "history-0001.jsonl").write_bytes(self.lines("one")[-1] + b"\n")
		self.write({"T2": task("one", "text of one")})
		self.assertEqual([json.loads(line)["moved"] for line in self.lines("one") if b'"moved"' in line], [{"T2": "two"}, {"T2": "one"}])
		self.check()

	def test_run_before_its_task(self):
		"""A run that names a task before it exists follows it into its project with the write that adds the task; other new tasks need no
		comparison."""
		self.fill()
		self.write({"R:run3": {"run_id": "run3", "agent": "a", "tasks": [5], "project_id": "home"},
		            "R:run3/usage": {"tokens": 5, "charged": False}, "R:run3/files": ["a"]})	# no task to charge yet
		self.assertEqual(self.holders(b'"R:run3"'), ["home"])
		history, database = self.module("project_history"), self.module("store")._database_for(self.path)
		self.assertEqual([sorted(history._before(database, {ref: task("one", "new")})) for ref in ("T5", "T55")], [["R:run3"], []])
		with mock.patch.object(history, "compare", side_effect=AssertionError("compared")):
			self.assertEqual(self.write({"T55": task("one", "no run")}), "")
		self.assertEqual(self.write({"T5": task("one", "late")}), "")
		self.assertEqual((self.holders(b'"R:run3"'), self.holders(b'"R:run3/usage"')), (["home", "one"], ["home", "one"]))
		self.check()

	def test_move_that_is_gone(self):
		"""The ledger went back before a move and got another revision with that number: the later note of the owner counts."""
		self.fill()
		before = Path(self.path).read_bytes()
		self.write({"T2": task("two", "text of one")})
		Path(self.path).write_bytes(before)
		for database in (self.root / "local/.smk/db").glob("*.sqlite"):
			database.unlink()
		self.start()
		self.assertIn("two: line", self.write({"T1/check/8.0": note("another revision 8")}))
		self.assertEqual([json.loads(line) for line in self.lines("one")[-2:]], [{"moved": {"T2": key}, "n": 8, "v": 3} for key in ("two", "one")])
		self.assertEqual(self.module("project_history").refresh()[0], {"home": 0, "one": 0, "two": 0})
		self.assertEqual({fact.get("project_id") for fact in self.facts("one") if fact["event"] == "add"}, {"one"})

	def test_run_gets_a_task(self):
		"""A run that is linked to a task later belongs to that project with its earlier lines."""
		self.fill()
		self.write({"R:run2": {"run_id": "run2", "agent": "b", "project_id": "home"}})
		self.write({"R:run2": {"run_id": "run2", "agent": "b", "tasks": [3], "project_id": "home"}})
		self.assertEqual(len([line for line in self.lines("two") if b'"R:run2"' in line]), 2)
		self.check()

	def test_unregistered_project(self):
		"""Entries of a project that is not registered stay in the ledger only, and that is reported."""
		self.fill()
		self.write({"T5": task("three", "text of three")})
		for compare in (False, True):
			self.assertEqual(self.ledger.copies_lines(compare), ["PROJECT COPIES: three: not a registered project; its history is only in the ledger"])
		self.assertFalse([key for key in self.folders if any(b"text of three" in line for line in self.lines(key))])
		lines, good = self.module("project_history").check()
		self.assertFalse(good)
		self.assertIn("three: not a registered project; 1 revisions are only in the ledger", lines)

	def test_many_lines_into_parts(self):
		"""One addition of many lines fills each new part before the next one starts."""
		history = self.module("project_history")
		copy = history.Copy("x", str(self.root), str(self.root / "parts"))
		with mock.patch.object(history, "PART_BYTES", 10):
			copy.append([b"aaaa"] * 5)
		self.assertEqual([(part.name, part.stat().st_size) for part in sorted((self.root / "parts").glob("*.jsonl"))],
		                 [("history-0001.jsonl", 10), ("history-0002.jsonl", 10), ("history-0003.jsonl", 5)])


class Restore(Case):
	"""A new ledger from the copies."""

	def restore(self, only=None):
		"""Restore into a new file; returns (its bytes, the report)."""
		out = str(self.root / ("restored-%s.jsonl" % only))
		return Path(out), "\n".join(self.module("project_history").restore(out, only))

	def test_all(self):
		"""All copies give the ledger byte for byte, without a ledger or a state folder."""
		self.fill()
		self.write({"T2": task("two", "text of one")})
		whole = Path(self.path).read_bytes()
		os.unlink(self.path)
		shutil.rmtree(self.root / "state")
		self.start()
		out, report = self.restore()
		self.assertEqual(out.read_bytes(), whole)
		self.assertNotIn("WARNING", report)
		with self.assertRaisesRegex(Exception, "exists"):
			self.restore()
		self.assertEqual(out.read_bytes(), whole)

	def test_one_project(self):
		"""One copy gives all facts of its project; the next numbers are the highest of all copies."""
		self.fill()
		self.write({"T2": task("two", "text of one"), "Q7": {"title": "q", "project_id": "home"}, "next/M": 4})
		home = self.revisions.replay(self.saved())
		history = self.module("project_history")
		for key in self.folders:
			with self.subTest(key):
				out, report = self.restore(key)
				state = self.revisions.replay(out.read_bytes().splitlines())
				self.assertEqual(history._facts(state, key), history._facts(home, key))
				self.assertEqual(state.next_ids, dict(T=9, Q=8, M=4), report)
		with self.assertRaisesRegex(Exception, "unknown project: three; known: home, one, two"):
			self.restore("three")

	def test_out_is_taken(self):
		"""A folder or a dangling link as OUT is refused like a file."""
		self.fill()
		(self.root / "folder").mkdir()
		taken = [self.root / "folder"]
		if os.name != "nt":
			(self.root / "dangling").symlink_to(self.root / "nowhere")
			taken.append(self.root / "dangling")
		for out in taken:
			with self.subTest(out.name), self.assertRaisesRegex(Exception, "exists; name a new file"):
				self.module("project_history").restore(str(out))
		self.assertFalse((self.root / "nowhere").exists())

	def test_placeholders(self):
		"""An empty revision has the time of the one before it, at the beginning that of the first known one."""
		for i, project in enumerate(("home", "one", "home", "one", "home", "home", "one")):
			self.write({"T%d" % (i + 1): task(project, "text")}, ts="2026-01-0%dT10:00:00+0000" % (i + 1))
		rows = [json.loads(line) for line in self.restore("one")[0].read_bytes().splitlines()]
		self.assertEqual([(row["op"], row["ts"][9]) for row in rows], [("gap", "2"), ("set", "2"), ("gap", "2"), ("set", "4"), ("gap", "4"), ("gap", "4"),
		                                                              ("set", "7"), ("restore", "7")])

	def test_strange_lines(self):
		"""A restore refuses a line that has not the exact form of a revision, a part or a note, and names it; a comparison freezes the copy."""
		self.fill()
		part, line, cut = self.folders["one"] / "history-0001.jsonl", self.lines("one")[0], self.lines("one")[1]
		good = part.read_bytes()
		self.assertIn(b'"part":[2,[0]]', cut)
		cases = {"version": line.replace(b'"v":2', b'"v":1'), "merge marker": b"<<<<<<< " + line, "no keys": line[:line.index(b'"put":')] + b'"put":{}}',
		         "note with number 0": b'{"moved":{"T2":"two"},"n":0}', "note with more": b'{"moved":{"T2":"two"},"n":3,"by":"me"}',
		         "note without a name": b'{"moved":{"T2":2},"n":3}'}
		pair = json.loads(self.saved()[3])
		cases["one place twice"] = self.revisions.encode(dict(pair, part=[2, [1, 1]]))[:-1]
		cases["places out of order"] = self.revisions.encode(dict(pair, part=[2, [1, 0]]))[:-1]
		for at in (b"[2,[0,1]]", b"[2,[]]", b"[2,[2]]", b"[2,[-1]]", b"[2,[true]]", b"[1,[1]]", b"[2]", b"2"):
			cases["part " + at.decode()] = cut.replace(b"[2,[0]]", at)
		for name, data in cases.items():
			with self.subTest(name):
				part.write_bytes(good + data + b"\n")
				with self.assertRaisesRegex(Exception, "Line 5 of .*history-0001.jsonl is no line of a project history"):
					self.restore()
				self.assertFalse((self.root / "restored-None.jsonl").exists())
				self.assertIn("one: line 5 of ", self.compare()[0])
				self.assertEqual(part.read_bytes(), good + data + b"\n")

	def test_unusable_copies(self):
		"""A place outside the project is not read, wherever the command runs; a link and no copy at all are refused with a message."""
		self.fill()
		one, two = self.folders["one"], self.folders["two"]
		if os.name != "nt":
			two.rename(self.root / "moved")
			two.symlink_to(self.root / "moved")
			with contextlib.chdir(one):	# a folder with parts
				out, report = self.restore()
			self.assertIn("no copy of two was found (the history of two must lie inside its project", report)
			self.assertIn("1 revisions are only partly known, the first is 4", report)
			out.unlink()
			part = one / "history-0001.jsonl"
			part.rename(self.root / "part")
			part.symlink_to(self.root / "part")
			with self.assertRaisesRegex(Exception, "A copy could not be read: .* is no regular file"):
				self.restore()
			part.unlink()
			two.unlink()
		for folder in self.folders.values():
			shutil.rmtree(folder, ignore_errors=True)
		with self.assertRaisesRegex(Exception, "There is no copy to restore from"):
			self.restore()

	def test_restore_waits_for_writers(self):
		"""With a ledger the copies are read under its lock, all at one moment."""
		self.fill()
		history, store, held = self.module("project_history"), self.module("store"), []
		read = history.Copy.read
		def spy(copy):
			"""Note whether the lock is held."""
			held.append(store._LEDGER_LOCK_HELD[0])
			return read(copy)
		with mock.patch.object(history.Copy, "read", spy):
			self.restore()
		self.assertEqual(held, [1] * 3)

	def test_incomplete(self):
		"""A missing copy and a cut-off line are named, their numbers become empty placeholders; copies that disagree are refused."""
		self.fill()
		shutil.rmtree(self.root / "two")
		part = self.folders["one"] / "history-0001.jsonl"
		os.truncate(part, part.stat().st_size - 5)
		out, report = self.restore()
		rows = [json.loads(line) for line in out.read_bytes().splitlines()]
		self.assertEqual([row["op"] for row in rows], ["set", "set", "gap", "set", "set", "set"])
		self.assertEqual(rows[3]["put"], {"T2/check/4.0": note("both, one")})
		for words in ("no copy of two was found", "is cut off", "1 revisions are only partly known, the first is 4", "1 of them empty placeholders"):
			self.assertIn(words, report)
		out.unlink()
		first = self.lines("home")[0].replace(b"home text", b"other text")
		part.write_bytes(part.read_bytes()[:part.read_bytes().rfind(b"\n") + 1] + first + b"\n")
		with self.assertRaisesRegex(Exception, "The copies disagree about revision 1 "):
			self.restore()
		self.assertFalse(out.exists())

	def test_copies_that_do_not_fit(self):
		"""A restore from incomplete copies names every copy that does not fit the new ledger; writing requires complete history."""
		self.fill()
		self.write({"T1": task("two", "home text")})	# the note in the home's copy names a revision that only `two` holds
		complete = Path(self.path).read_bytes()
		shutil.rmtree(self.root / "two")
		out, report = self.restore()
		for key, words in (("home", "has revision 8, but the ledger ends at 7"), ("one", "differs from revision 4")):
			self.assertRegex(report, "the copy of %s does not fit the new ledger .*%s.* move %s away" % (key, words, self.folders[key]))
		self.assertEqual(report.count("does not fit"), 2)
		os.replace(out, self.path)
		shutil.rmtree(self.root / "local/.smk/db")
		self.start()
		(self.root / "two").mkdir()
		for key in ("home", "one"):
			self.folders[key].rename(self.root / ("away-" + key))
		self.assertEqual(self.compare(), [])
		damaged = Path(self.path).read_bytes()
		with self.assertRaisesRegex(Exception, "Incomplete ledger history"):
			self.write({"T3/check/9.0": note("refused"), "T2/check/9.0": note("refused")})
		self.assertEqual(Path(self.path).read_bytes(), damaged)
		self.assertEqual(self.holders(b"refused"), [])
		for key in ("home", "one", "two"):
			if self.folders[key].exists():
				self.folders[key].rename(self.root / ("partial-" + key))
		Path(self.path).write_bytes(complete)
		shutil.rmtree(self.root / "local/.smk/db")
		self.start()
		self.assertEqual(self.compare(), [])
		self.write({"T9/check/9.0": note("goes on"), "T2/check/9.0": note("goes on")})
		self.assertEqual(self.holders(b"goes on"), ["home", "one"])	# T9 is unknown, so it is the home's
		self.check()
		report = self.restore("one")[1]
		self.assertEqual(report.count("does not fit"), 3)
		for key in ("home", "one", "two"):
			self.assertIn(f"the copy of {key} does not fit", report)

	def test_disagreeing_parts(self):
		"""The parts of one revision must fit together, and to the whole line when a copy has it."""
		self.fill()
		one, two = self.folders["one"] / "history-0001.jsonl", self.folders["two"] / "history-0001.jsonl"
		good, other = one.read_bytes(), two.read_bytes()
		line = [json.loads(line) for line in good.splitlines()][1]
		cases = {"other head": good.replace(b'"n":4,"by":"tester"', b'"n":4,"by":"nobody"'), "other count": good.replace(b'"part":[2,', b'"part":[3,'),
		         "other value": good + self.revisions.encode(dict(line, put={"T2/check/4.0": note("changed")}))}
		for name, data in cases.items():
			with self.subTest(name):
				self.assertNotEqual(data, good)
				one.write_bytes(data)
				with self.assertRaisesRegex(Exception, "The copies disagree about revision 4"):
					self.restore()
		whole = self.saved()[3] + b"\n"
		one.write_bytes(good.replace(b"both, one", b"BOTH, one"))
		two.write_bytes(other + whole)
		with self.assertRaisesRegex(Exception, "The copies disagree about revision 4"):
			self.restore()

	def test_parts_that_contradict_the_revision(self):
		"""One key at two places, or a part with another head, count or place than the whole line, is no complete revision."""
		together, encode = self.module("project_lines")._together, self.revisions.encode
		whole = dict(v=2, n=4, by="me", project="home", ts=STAMP, op="add", put={"T1": {"a": 1}, "T2": {"b": 2}})

		def part(at, put, **head):
			return ("place", b"", dict(whole, put=put, part=[2, at], **head))
		line = ("place", encode(whole)[:-1], whole)
		first, second = part([0], {"T1": {"a": 1}}), part([1], {"T2": {"b": 2}})

		def copy(rows):
			return [(place, raw, json.loads(json.dumps(row))) for place, raw, row in rows]
		for rows in ([first, second], [second, first], [first, first, second], [line, first], [second, line]):
			self.assertEqual(together(copy(rows)), ({4: line[1]}, []))
		self.assertEqual(together(copy([second]))[1], [4])
		for rows in ([first, part([1], {"T1": {"a": 2}})], [line, part([0], {"T1": {"a": 1}}, by="you")], [line, part([1], {"T1": {"a": 1}})],
		             [line, ("place", b"", dict(first[2], part=[3, [0]]))]):
			for order in (rows, rows[::-1]):
				with self.assertRaisesRegex(Exception, "The copies disagree about revision 4"):
					together(copy(order))


class Commands(Case):
	"""The command and the lines other commands print, through a kit installed in the home."""

	def test_arguments(self):
		"""Only the documented forms reach the ledger, each with its own values; the exit code is that of the report."""
		with mock.patch.dict(sys.modules, {"smk.cli.checks": mock.Mock(), "smk.cli.options": mock.Mock()}):	# not used here; they need a whole kit
			commands = tkit.load_path("commands_alone", tkit.kit_path("smk/cli/item_commands.py"))
		run = mock.Mock(return_value=1)
		with mock.patch.object(commands, "_submod", return_value=mock.Mock(ledger_copies=run)):
			for args, call in ((), dict(check_only=False)), (("--check",), dict(check_only=True)), (("--restore", "x"), dict(out="x", only=None)), \
			                  (("--restore", "x", "--only", "one"), dict(out="x", only="one")), (("--restore", ""), dict(out="", only=None)):
				run.reset_mock()
				with self.assertRaises(SystemExit) as end:
					commands.cmd_ledger_copies("ledger-copies", list(args))
				self.assertEqual((end.exception.code, run.call_args), (1, mock.call(**call)), args)
			run.reset_mock()
			for args in (["--chec"], ["--resto", "x"], ["--restore"], ["--check", "x"], ["--restore", "x", "--project", "one"], ["--restore", "x", "--only"],
			             ["--resto", "x", "--only", "one"], ["--restore", "x", "--only", "one", "y"]):
				self.assertIs(commands.cmd_ledger_copies("ledger-copies", args), commands.table.NO_MATCH, args)
			run.assert_not_called()
		self.fill()
		shutil.rmtree(self.folders["one"])
		for only in (None, "one"):
			with self.assertRaisesRegex(Exception, "is empty; name a new file"):
				self.ledger.ledger_copies(out="", only=only)
		self.assertFalse(self.folders["one"].exists(), "an empty name is no comparison")

	def test_commands(self):
		"""claim compares, a real command writes the copy, status-all names a missing project, ledger-copies checks and catches up."""
		home, state = self.root / "local", self.root / "state"
		tkit.copy_kit(str(home / "session-master-kit"))
		config = {"projects": {"one": {"folder": "../one", "name": "One"}, "two": {"folder": "../two"}}, "tooling": {"project_history": True}}
		(home / "session-master-kit/session-master-config.json").write_text(json.dumps(config))
		env = tkit.fixture_env(str(self.root), SESSION_MASTER_DIR=str(state), SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
		                       MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		def run(*args):
			"""One command of the installed kit: (exit code, output)."""
			done = tkit.run_script(str(home / "session-master-kit/master.py"), *args, env=env, cwd=str(home))
			return done[0], done[1] + done[2]
		os.rename(self.root / "two", self.root / "away")
		self.fill()
		good = self.edit("home", b"home text", b"HOME text")
		out = run("claim", "tester")[1]
		for words in ("PROJECT COPIES: two: the project folder", "PROJECT COPIES: home: line 1 of "):
			self.assertIn(words, out)
		(self.folders["home"] / "history-0001.jsonl").write_bytes(good)
		self.assertEqual(run("t-add", "--title", "New", "--project", "One", "a new task")[0], 0)
		self.assertIn(b"a new task", self.lines("one")[-1])
		self.assertIn("PROJECT COPIES: two: the project folder", run("status-all")[1])
		os.rename(self.root / "away", self.root / "two")
		code, out = run("ledger-copies")
		self.assertEqual((code, "two: 2 lines added" in out), (0, True), out)
		self.assertEqual(run("ledger-copies", "--check")[0], 0)
		part = self.root / "two/docs/tasks/history/history-0001.jsonl"
		part.unlink()
		self.assertEqual((run("ledger-copies", "--check")[0], part.exists()), (1, False), "--check only reads")
		self.assertEqual((run("archive-state", "--only", "ledger")[0], part.exists()), (0, False), "nothing to archive, no comparison")
		self.assertEqual((run("t-done", "1", "ready")[0], part.exists()), (0, True))
		self.edit("one", b"text of one", b"TEXT of one")
		self.assertIn("PROJECT COPIES: one: line 1 of ", run("archive-state", "--only", "ledger", "--older-than", "0")[1])


if __name__ == "__main__":
	unittest.main()

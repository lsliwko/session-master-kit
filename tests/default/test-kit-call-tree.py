#!/usr/bin/env python3
"""Code search: files that can hold a name, callers by class, the call tree, call sites of the readers, and the hints after a grep."""
import argparse
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
from smk import readers  # noqa: E402
from smk.readers.scan import Syntax  # noqa: E402
from smk.search import calls, catalog, code_search, copy_index, data_index, file_words, grep_hint, grep_words, index_use, method_tree, moved  # noqa: E402

SOURCES = {
	"src/Circle.java": "class Circle extends Shape {\n  int area() { return 1; }\n  int own() { return area(); }\n}\n",
	"src/Field.java": "class Field {\n  int area() { return 2; }\n  int all() { return area(); }\n}\n",
	"src/Shape.java": "abstract class Shape {\n  abstract int area();\n  int twice() { return area() + this.area(); }\n}\n",
	"src/User.java": ("class User {\n  private Circle circle = Maker.make();\n  int a(Field f) { return circle.area() + f.area(); }\n"
	                  "  int b() { return find().area(); }\n  int top() { return a(null) + b(); }\n}\n"),
	"src/UserTest.java": "class UserTest {\n  void testTop() { new User().top(); new User().top(); }\n}\n",
	"src/loop.py": "def ping():\n    pong()\n\n\ndef pong():\n    ping()\n    pong()\n",
}


class Index(unittest.TestCase):
	"""A small index made with the readers and stored by the indexer's own code."""

	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.root = os.path.realpath(folder.name)
		self.c = sqlite3.connect(os.path.join(self.root, "index.db"))
		self.addCleanup(self.c.close)
		self.c.executescript(moved.SCHEMA["code"] + ";" + data_index.SOURCE_SCHEMA + catalog.FILE_STATE)
		catalog.ensure_file_stamps(self.c)
		for path, text in SOURCES.items():
			self.add(path, text)

	def add(self, path, text):
		"""Write one file and index it as it is now."""
		full = os.path.join(self.root, path)
		os.makedirs(os.path.dirname(full), exist_ok=True)
		with open(full, "w", encoding="utf-8", newline="") as f:
			f.write(text)
		code_search.drop(self.c, path)
		code_search.store_file(self.c, path, readers.reader_for(path).parse(readers.Source(path, text)))
		self.c.execute("insert or replace into files values(?,?,?,?)", (path, 0, "code", "s:" + path))
		file_words.record(self.c, path, "s:" + path, text)
		self.c.execute("insert or replace into file_state values(?,?,?)", (path, catalog.Snapshot.state(os.lstat(full), "code"), "s:" + path))
		self.c.commit()

	def answer(self, command, **args):
		"""(result, text) of one query command. TEXTS = {path: text} as `files` are indexed before it."""
		for path, text in args.pop("files", {}).items():
			self.add(path, text)
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			count = command(argparse.Namespace(**{"module": None, "n": 30, "down": False, "depth": 3, "branches": 5, "lines": 40, **args}), self.c)
		return count, out.getvalue()


class Words(Index):
	def found(self, name, always=()):
		return file_words.candidates(self.c, self.root, name, always)

	@unittest.skipIf(os.name == "nt", "every file is read there")
	def test_only_files_that_can_hold_the_name(self):
		self.assertEqual(self.found("circle"), ["src/User.java"])
		self.assertEqual(self.found("circle.area"), ["src/User.java"])
		self.assertEqual(self.found("circle", {"src/loop.py": {}}), ["src/User.java", "src/loop.py"])

	def test_several_names_leave_out_the_files_of_none(self):
		"""`refs` with several names reads each file that can hold one of them, once, and answers as one call for each name."""
		self.assertEqual(self.found(["nowhere_a", "nowhere_b"]), [] if os.name == "posix" else sorted(SOURCES))
		self.assertEqual(self.found(["circle", "\u00f6\u00df"]), sorted(SOURCES))
		self.c.execute("insert or replace into meta values('root', ?)", (self.root,))
		names, read, real = ["circle", "ping"], [], data_index.read_source
		one = [self.answer(code_search.cmd_refs, name=n, n=None, source=True) for n in names]
		reads = lambda *a: read.append(a[1]) or real(*a)
		with mock.patch.object(data_index, "read_source", reads), mock.patch.object(code_search.data_module(), "read_source", reads):
			both = self.answer(code_search.cmd_refs, name=names, n=None, source=True)
		self.assertEqual(both, (one[0][0] + one[1][0], "".join("== %s ==\n%s" % (n, text) for n, (_, text) in zip(names, one))))
		if os.name == "posix":
			holds = [path for path, text in sorted(SOURCES.items()) if "circle" in text or "ping" in text]
			self.assertLess(len(holds), len(SOURCES))
			self.assertEqual(read, holds)	# in the search and for the names of the methods around

	def test_damaged_words_leave_nothing_out(self):
		for bits in ("bad", b"", 7):
			self.c.execute("update file_words set bits=?", (bits,))
			self.assertEqual(self.found("circle"), sorted(SOURCES), bits)
		self.add("src/empty.py", "")
		self.assertEqual("src/empty.py" in self.found("circle"), os.name == "nt")	# there is no name in an empty file

	def test_names_beyond_ascii(self):
		self.add("src/other.py", "gr\u00f6\u00dfe = 1\n")
		self.assertIn("src/other.py", self.found("gr\u00f6\u00dfe"))
		for name in ("\u00f6\u00df", "->"):
			self.assertEqual(len(self.found(name)), len(SOURCES) + 1)

	def test_a_file_changed_a_moment_ago_is_read(self):
		"""Also with the same size and the old modification time put back."""
		path = os.path.join(self.root, "src/loop.py")
		before, end = os.stat(path), time.monotonic() + 30
		while True:
			with open(path, "w", encoding="utf-8", newline="") as f:
				f.write(SOURCES["src/loop.py"].replace("pong", "zong"))
			os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
			now = os.stat(path)
			# steps of 4 ms on some kernels, and the indexer records no file as young as that; Windows has the time of the creation there
			if os.name == "nt" or now.st_ctime_ns != before.st_ctime_ns or time.monotonic() > end:
				break
		self.assertTrue(os.name == "nt" or now.st_ctime_ns != before.st_ctime_ns, "no time of the change on this file system")
		self.assertEqual(now.st_size, before.st_size)
		self.assertIn("src/loop.py", self.found("zong"))

	def test_missing_records_leave_nothing_out(self):
		for change in ("update file_words set stamp='old'", "delete from file_state", "drop table file_words"):
			with self.subTest(change):
				self.c.execute(change)
				self.assertEqual(self.found("circle"), sorted(SOURCES))

	def test_a_marker_with_letters_ends_a_word(self):
		file_words.record(self.c, "src/loop.py", "s:src/loop.py", "tokenREM text", Syntax(("REM",)))
		self.assertIn("src/loop.py", self.found("token"))

	def test_a_writer_changes_the_index_while_a_reader_searches(self):
		"""One file always holds the name on the disk before and after a search: then the search names it."""
		self.c.execute("pragma journal_mode=wal")
		stop, begun, errors, rounds = threading.Event(), threading.Event(), [], []
		self.add("src/a.py", "wanted_name = 1\n")

		def read():
			try:
				with contextlib.closing(sqlite3.connect(os.path.join(self.root, "index.db"), timeout=150)) as db:
					while not stop.is_set():
						if "src/a.py" not in file_words.candidates(db, self.root, "wanted_name"):
							errors.append(len(rounds))
						rounds.append(1)
						begun.set()
			except Exception as error:	# it would end the thread unseen
				errors.append(error)
		reader = threading.Thread(target=read)
		reader.start()
		try:
			begun.wait(50)
			for i in range(60):
				if i % 2:	# the index holds words of a text without the name; the file on the disk has it again
					file_words.record(self.c, "src/a.py", "s:src/a.py", "nothing = 1\n")
					self.c.execute("update file_state set state='1:1:1:1:1:code' where key='src/a.py'")
					self.c.commit()
				else:
					self.c.execute("delete from ref where path='src/a.py'")
					self.add("src/a.py", "wanted_name = %d\n" % i)
		finally:
			stop.set()
			reader.join()
		self.assertTrue(rounds)
		self.assertEqual(errors, [])

	def test_the_seed_of_a_folder_copy_reads_the_taken_lines_only(self):
		self.c.execute("attach database ':memory:' as m")
		self.c.execute(data_index.SOURCE_SCHEMA.split(";")[2].replace("exists source_fts", "exists m.source_fts"))
		sql = next(s for s in copy_index.SEED["code"] if "into source_fts" in s)
		plan = [row[3] for row in self.c.execute("explain query plan " + sql)]
		self.assertRegex(plan[0], r"SCAN p\b|SCAN .*source_span")


class Callers(Index):
	def test_the_right_class_first_and_nothing_hidden(self):
		count, out = self.answer(calls.callers, name="Circle.area")
		right, unsure, other = out.partition("-- uncertain")[0], out.partition("-- uncertain")[2].partition("-- other")[0], out.partition("-- other")[2]
		self.assertEqual((count, out.splitlines()[0]), (6, "6 call sites of Circle.area(): 3 of this class, 1 uncertain, 2 of other classes"))
		for text, group in (("Circle.own", right), ("in User.a\n", right), ("Shape.twice", right), ("in User.b", unsure), ("in Field.all", other), ("in User.a  (on Field)", other)):
			self.assertIn(text, group)

	def test_a_name_alone_answers_as_before(self):
		out = self.answer(calls.callers, name="area")[1]
		self.assertIn("5 call sites of area() (by name; receiver type not resolved)", out)

	def test_an_index_without_sites(self):
		self.c.execute("update ref set sites=null")
		self.assertIn("0 of this class, 5 uncertain", self.answer(calls.callers, name="Circle.area")[1])


class Tree(Index):
	def test_levels_marks_and_tests(self):
		count, out = self.answer(method_tree.tree, name="Circle.area")
		lines = out.splitlines()
		self.assertEqual(count, len(lines))
		for line in ("  User.a  src/User.java:3", "    User.top  :5", "      UserTest.testTop  src/UserTest.java:2", "  User.b  src/User.java:4  ?  [not followed]"):
			self.assertIn(line, lines)

	def test_recursion_and_the_way_down(self):
		out = self.answer(method_tree.tree, name="ping", down=True)[1].splitlines()
		self.assertEqual(out[1:], ["  pong  :5  from line 2", "    ping  :1  from line 6  [recursion]", "    pong  :5  from line 7  [recursion]"])

	def test_ambiguous_root_and_limits(self):
		self.assertIn("3 definitions of area. Name one", self.answer(method_tree.tree, name="area")[1])
		self.assertEqual(self.answer(method_tree.tree, name="nothing_here")[0], 0)
		count, out = self.answer(method_tree.tree, name="Circle.area", lines=3)
		self.assertEqual((count, "stopped at 3 lines" in out), (3, True))
		self.assertNotIn("User.top", self.answer(method_tree.tree, name="Circle.area", depth=1)[1])
		self.assertNotIn("none found", self.answer(method_tree.tree, name="Circle.area", lines=1)[1])

	def test_a_line_without_a_known_receiver_is_marked(self):
		"""Calls of one method, some on a known class: each line says what is known of it, in both directions."""
		files = {"src/room.py": "class Room:\n    def ring(self): pass\n\ndef visit(room: Room, other):\n    room.ring()\n    other.ring()\n"}
		self.assertIn("  visit  :5,6?\n", self.answer(method_tree.tree, name="Room.ring", files=files)[1])
		self.assertIn("  Room.ring  :2  from line 5,6?\n", self.answer(method_tree.tree, name="visit", down=True)[1])
		files = {path: text.replace("\n    other", "; other") for path, text in files.items()}
		self.assertIn("  visit  :5?\n", self.answer(method_tree.tree, name="Room.ring", files=files)[1])

	def test_the_constructor_by_its_full_name(self):
		files = {"src/Counter.java": "class Counter {\n  Counter() {}\n  static Counter make() { return new Counter(); }\n}\n"}
		for name in ("Counter", "Counter.Counter"):
			self.assertIn("  Counter.make  :3  (new)", self.answer(method_tree.tree, name=name, files=files)[1], name)

	def test_which_files_are_tests(self):
		for path, wanted in {"edit.py": False, "split.py": False, "src/Credit.java": False, "contest.py": False, "src/EDIT.java": False, "latest/a.py": False,
		                     "test.py": True, "test_a.py": True, "a_test.go": True, "a.spec.ts": True, "UserTest.java": True, "UserIT.java": True,
		                     "TestUser.java": True, "AppSpec.scala": True, "src/test/A.java": True, "Tests/a.cs": True, "reg-test.js": True}.items():
			self.assertEqual(bool(method_tree.TEST.search(path)), wanted, path)


class Receivers(Index):
	"""What a call belongs to, from the text of the files to the answer."""

	def of_class(self, name, files=()):
		"""(lines of the calls that belong to NAME, uncertain ones, those of other classes)."""
		for path, text in dict(files).items():
			self.add(path, text)
		groups, at = ([], [], []), 0
		for line in self.answer(calls.callers, name=name)[1].splitlines()[1:]:
			at = 1 if line.startswith("-- uncertain") else 2 if line.startswith("-- other") else at
			if not line.startswith("--"):
				groups[at].append(int(line.split("  ")[0].rpartition(":")[2]))
		return groups

	def test_marks_in_a_folder_name(self):
		for number, folder in enumerate(("a;b", "a,,b", "a@%41;b", "a:1;2:b")):
			if os.name == "nt" and ":" in folder:
				continue
			with self.subTest(folder):
				name = "sing_%d" % number
				files = {folder + "/one.py": "from .two import %s\ndef run():\n    %s()\n" % (name, name), folder + "/two.py": "def %s(): pass\n" % name}
				self.assertEqual(self.of_class("two." + name, files), ([3], [], []))
				self.assertIn("  run  %s/one.py:3\n" % folder, self.answer(method_tree.tree, name=name)[1])
				self.assertIn("  %s  %s/two.py:1  from line 3\n" % (name, folder), self.answer(method_tree.tree, name="run", down=True, module=folder)[1])

	def test_sites_that_cannot_be_read(self):
		for sites in ("cut", "4:", "4:Circle,,", ";", "x:Circle", b"\x00", 7):
			with self.subTest(sites):
				self.c.execute("update ref set sites=? where name='area'", (sites,))
				self.assertIn("0 of this class, 5 uncertain", self.answer(calls.callers, name="Circle.area")[1])
				self.answer(method_tree.tree, name="Circle.area")
				self.assertIn("area", self.answer(method_tree.tree, name="User.a", down=True)[1])

	def test_a_name_called_bare_and_on_an_object(self):
		"""`get` alone and `x.get`, a common method name: neither hides the other, whichever comes first."""
		start = "class Cache:\n    def get(self): pass\ndef get(): pass\ndef work(cache: Cache):\n"
		for lines in ("    get()\n    cache.get()\n", "    cache.get()\n    get()\n"):
			on_cache = 5 + lines.index("cache") // 10
			self.assertEqual(self.of_class("Cache.get", {"src/c.py": start + lines}), ([on_cache], [], [11 - on_cache]))
			tree = self.answer(method_tree.tree, name="work", down=True)[1]
			self.assertIn("  Cache.get  :2  from line %d\n" % on_cache, tree)
			self.assertIn("  get  :3  from line %d\n" % (11 - on_cache), tree)

	def test_a_method_is_no_function_of_its_file(self):
		files = {"src/two.kt": "class One {\n  fun who() {\n    pang()\n  }\n}\nclass Two {\n  fun pang() {\n  }\n  fun own() {\n    pang()\n  }\n}\n"}
		self.assertEqual(self.of_class("Two.pang", files), ([10], [3], []))
		self.assertIn("  Two.pang  :7  from line 3  ?\n", self.answer(method_tree.tree, name="who", down=True)[1])
		free = {"src/free.kt": "class One {\n  fun who() {\n    free()\n  }\n}\nfun free() {\n}\n"}
		self.assertEqual(self.of_class("free.free", free), ([3], [], []))

	def test_an_import_counts_where_it_stands(self):
		files = {"lib/alpha.py": "def start(): pass\ndef go(): pass\n", "lib/beta.py": "def start(): pass\ndef go(): pass\n", "src/use.py": (
			"def first():\n    import lib.alpha as x\n    from lib.alpha import go\n    x.start()\n    go()\n"
			"def second():\n    import lib.beta as x\n    from lib.beta import go\n    x.start()\n    go()\n"
			"def third():\n    x.start()\n    go()\n")}
		self.assertEqual(self.of_class("alpha.start", files), ([4], [12], [9]))
		self.assertEqual(self.of_class("alpha.go"), ([5], [13], [10]))
		self.assertIn("  start  lib/alpha.py:1  from line 4\n", self.answer(method_tree.tree, name="first", down=True)[1])
		either = {"src/use.py": "try:\n    import lib.alpha as x\nexcept ImportError:\n    import lib.beta as x\nx.start()\n"}
		self.assertEqual((self.of_class("alpha.start", either), self.of_class("beta.start")), (([5], [], []), ([5], [], [])))

	def test_a_class_with_its_package(self):
		files = {"pkg/Widget.java": "package pkg;\npublic class Widget {\n  public Widget() {}\n}\n", "pkg/Outer.java": "class Outer {\n  static class Inner {}\n}\n",
		         "src/F.java": "class F {\n  void run() {\n    new pkg.Widget();\n    new pkg.Widget<String>();\n    new Outer.Inner();\n  }\n}\n"}
		self.assertEqual(self.of_class("Widget.Widget", files), ([3, 4], [], []))
		self.assertEqual((self.of_class("Outer.Outer"), self.of_class("Inner.Inner")), (([], [], []), ([5], [], [])))
		self.assertIn("  F.run  src/F.java:3,4  (new)\n", self.answer(method_tree.tree, name="Widget")[1])

	def test_every_site_has_its_reference(self):
		"""A site whose reference is missing would be lost without a word."""
		texts = {**SOURCES, "a.py": "class A:\n    def m(self, x):\n        get(); x.get(); A(); x.A(); x.add(); add(); super().m()\n",
		         "a.java": "class A { B b = new B(); void m() { get(); x.get(); new p.B<C>(); B::new; B::get; } }", "a.kt": "fun a() {\n  B(); B.b(); c::d; b()\n}\n",
		         "a.js": "function a({b}) {\n  new B(); b(); c.b();\n}\nb();\n"}
		for path, text in texts.items():
			result = readers.reader_for(path).parse(readers.Source(path, text))
			self.assertTrue(result.sites, path)
			self.assertLessEqual(set(map(readers.base.site_key, result.sites)), set(map(readers.base.site_key, result.references)), path)


class Readers(unittest.TestCase):
	def parse(self, path, text):
		"""(definitions, {(called name, caller, receiver)}, [(name, base, interfaces)])."""
		result = readers.reader_for(path).parse(readers.Source(path, text))
		names = [d.name for d in result.definitions]
		return names, {(s.name, None if s.caller is None else names[s.caller], s.receiver) for s in result.sites}, [
			(names[h.key], h.parent, h.interfaces) for h in result.hierarchy]

	def test_java(self):
		"""Annotations with arguments, methods of anonymous classes, field initializers and the scopes of a name."""
		names, sites, _ = self.parse("A.java", (
			"@x.Tag(a = 1)\nclass A extends B {\n  @x.In(\"q\") Dep dep = Maker.make();\n  @x.Tag(a = 1)\n  void go(List<Dep> all) {\n"
			"    run(new Task() { public void act() { dep.a(); } });\n    for (Item dep : all) { dep.b(); }\n    dep.c(); all.forEach(dep -> dep.d());\n"
			"    super.e(); f(); Tool.g(); h().i(); this.dep.j();\n  }\n}\n"))
		self.assertEqual(names, ["A", "dep", "go"])
		self.assertNotIn("act", {name for name, _, _ in sites}, "a method header is no call")
		self.assertIn(("make", "A", "Maker"), sites)
		for name, receiver in dict(a="Dep", b="Item", c="Dep", d="?", e="^B", f="A", g="Tool", i="?", j="Dep", run="A", Task="+").items():
			self.assertIn((name, "go", receiver), sites)

	def test_java_pattern_variables(self):
		"""The variable of an `instanceof` hides a field where it is bound, and nowhere else."""
		for code, receivers in (
				("if (q instanceof Item it) { it.a(); } it.b();", "Item Foo"), ("if (q instanceof Item it) it.a(); else it.b();", "Item Foo"),
				("if (q instanceof Item it && it.a()) for (;;) { it.b(); } it.c();", "Item Item Foo"),
				("if (!(q instanceof Item it)) { it.a(); return; } it.b();", "Foo Item"), ("if (!(q instanceof Item it) || it.a()) throw x; it.b();", "Item Item"),
				("if (!(q instanceof Item it)) { it.a(); } it.b();", "Foo Foo"), ("if (!(q instanceof Item it)) { it.a(); } else { it.b(); } it.c();", "Foo Item Foo"),
				("while (!(q instanceof Item it)) { it.a(); } it.b();", "Foo Item"), ("return q instanceof Item it && it.a();", "Item"),
				("boolean z = (q instanceof Item it) ? it.a() : no; it.b();", "Item Foo"), ("if (all.any(q -> q instanceof Item it && it.a())) { it.b(); }", "Item Foo"),
				("if (q instanceof Item it) { return; } it.a();", "Foo")):
			with self.subTest(code):
				sites = self.parse("A.java", "class A {\n  Foo it;\n  boolean go(Object q) { %s }\n}\n" % code)[1]
				found = {name: receiver for name, _, receiver in sites if name in ("a", "b", "c")}
				self.assertEqual(" ".join(found[name] for name in sorted(found)), receivers)

	def test_java_constructor_of_a_generic_class(self):
		sites = self.parse("A.java", "class A {\n  Object o = run(Widget<Long>::new);\n}\n")[1]
		self.assertIn(("Widget", "A", "Widget"), sites)
		self.assertNotIn("Long", {name for name, _, _ in sites})

	def test_kotlin(self):
		names, sites, bases = self.parse("a.kt", (
			"open class C(\n  val a: Int\n) : Parent(a), Face {\n  fun fact(n: Int): Int = n * fact(n - 1)\n  val z = prop()\n"
			"  fun <T> body(x: T) {\n    one()\n  }\n  val y = tail()\n}\nval t = top()\n"))
		self.assertEqual((names, bases), (["C", "fact", "body"], [("C", "Parent", ("Face",))]))
		self.assertEqual({(name, caller) for name, caller, _ in sites},
		                 {("Parent", "C"), ("fact", "fact"), ("prop", "C"), ("one", "body"), ("tail", "C"), ("top", None)})

	def test_a_definition_ends_with_its_brace(self):
		for path, text in (("a.js", "function one() {\n  two();\n}\nthree();\n"), ("a.php", "function one() {\n  two();\n}\nthree();\n"),
		                   ("a.go", "func one() {\n  two()\n}\nvar x = three()\n"), ("a.c", "int one(void)\n{\n  two();\n}\nint x = three();\n")):
			with self.subTest(path):
				self.assertEqual({(name, caller) for name, caller, _ in self.parse(path, text)[1]}, {("two", "one"), ("three", None)})

	def test_braces_among_the_parameters_begin_no_body(self):
		for path, text in (("a.js", "function load({a})\n{\n  draw();\n}\nlast();\n"), ("a.ts", "function load({a}: {a: string})\n{\n  draw();\n}\nlast();\n"),
		                   ("a.js", "function load({\n  a,\n  b\n}) {\n  draw();\n}\nlast();\n"), ("a.js", "function load({\n  a\n})\n{\n  draw();\n}\nlast();\n"),
		                   ("a.js", "function load({a}) { draw(); }\nlast();\n"), ("a.js", "const load = ({a}) => {\n  draw();\n}\nlast();\n")):
			with self.subTest(text):
				self.assertEqual({(name, caller) for name, caller, _ in self.parse(path, text)[1]}, {("draw", "load"), ("last", None)})

	def test_a_declaration_after_an_annotation_is_no_call(self):
		sites = self.parse("a.kt", "@Ann(v=2) fun String.trimMore() = take(3)\n")[1]
		self.assertEqual({name for name, _, _ in sites}, {"Ann", "take"})

	def test_python(self):
		sites = self.parse("p/a.py", (
			"from .b import f\nimport c.d as d\nclass K(Base):\n  def __init__(self, dep: 'Dep'):\n    self.dep = dep\n  def m(self):\n"
			"    self.a(); self.dep.b(); super().c(); f(); d.e(); g(); x = K(); x.h()\ndef g(): pass\n"))[1]
		self.assertLessEqual({("a", "m", "K"), ("b", "m", "Dep"), ("c", "m", "^Base"), ("f", "m", "@/p/b"), ("e", "m", "@c/d"), ("g", "m", "="),
		                      ("h", "m", "K")}, sites)


class Hints(unittest.TestCase):
	def test_option_values_are_no_patterns(self):
		for command, patterns, paths, globs in (
				("-n -g *.py wanted src", ["wanted"], ["src"], ["*.py"]), ("-g*.py -A3 wanted", ["wanted"], [], ["*.py"]),
				("-t java -e one -e two src lib", ["one", "two"], ["src", "lib"], ["*.java"]), ("-C 2 -- -x src", ["-x"], ["src"], []),
				("--glob !*.md wanted", ["wanted"], [], []), ("-f words.txt src", [], ["src"], [])):
			with self.subTest(command):
				found = grep_words.read("rg", command.split())
				self.assertEqual((found.patterns, found.paths, found.globs), (patterns, paths, globs))
		self.assertTrue(grep_words.recursive("grep", grep_words.read("grep", ["-rn", "x"])))
		self.assertEqual(grep_words.read("grep", ["-r", "--include", "*.py", "x", "src"]).paths, ["src"])
		for words, folders, nothing in ((["-d", "recurse", "x"], True, False), (["-drecurse", "x"], True, False), (["--directories=recurse", "x"], True, False),
		                                (["--directories", "recurse", "x"], True, False), (["-d", "skip", "x"], False, False),
		                                (["-h", "x"], False, False), (["-V"], False, True)):
			with self.subTest(words):
				found = grep_words.read("grep", words)
				self.assertEqual((grep_words.recursive("grep", found), grep_words.lists_only(found)), (folders, nothing))
		for words, nothing in ((["-h"], True), (["-V"], True), (["-n", "x"], False)):
			self.assertEqual(grep_words.lists_only(grep_words.read("rg", words)), nothing, words)

	def test_the_command_follows_the_form_of_the_pattern(self):
		for pattern, query in (("def my_name", "def my_name"), ("class MyName\\b", "def MyName"), ("my_name\\(", "callers my_name"), ("\\.my_name", "callers my_name"),
		                       ("my_name", "refs my_name"), ("my_name\\|other_name", "refs my_name other_name"), ("extends MyName", "hier MyName"), ("two words", ""),
		                       ("def my_name\\(", "def my_name"), ("new MyName\\(", "callers MyName")):
			with self.subTest(pattern):
				self.assertEqual(grep_hint.query(pattern), query)

	def test_the_folder_of_the_command_is_quoted(self):
		with tempfile.TemporaryDirectory() as folder:
			database = os.path.join(folder, "code.sqlite")
			with contextlib.closing(sqlite3.connect(database)) as c:
				c.execute("create table sym(name, kind)")
				c.execute("insert into sym values('my_name', 'function')")
				c.commit()
			got = grep_hint.hint({"session_id": "s", "cwd": folder}, "Grep", {"pattern": "my_name"}, folder, lambda: database, "/a b/kit")
			self.assertIn("python3 -I '/a b/kit/code-search.py' refs my_name", got)

	def test_line_ranges_are_no_search(self):
		for script, count in (("10,20p", 0), ("5p", 0), ("3,$p", 0), ("/name/p", 1), ("/a/,/b/p", 1)):
			with self.subTest(script):
				self.assertEqual(sum(kind == "greps" for kind, _, _ in index_use.shell_calls("sed -n '%s' a.py" % script)), count)
		for scripts, count in (("-n -e 3,6p -e 9p", 0), ("-n -e 3,6p -e /name/p", 1), ("-ne 3,6p", 0), ("-n -e3,6p --expression=/name/p", 1), ("-n --expression 5p", 0)):
			with self.subTest(scripts):
				self.assertEqual(sum(kind == "greps" for kind, _, _ in index_use.shell_calls("sed %s a.py" % scripts)), count)
		for verb in ("show", "callees", "refs", "tree"):
			self.assertEqual([kind for kind, _, _ in index_use.shell_calls("python3 -I kit/code-search.py %s x" % verb)], ["cli"])


load_tests = tkit.load_shard

if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")])

"""The Python reader takes definitions, references and bases from one pass over the syntax tree."""
import ast
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk import readers
from smk.readers import python


class OnePass(unittest.TestCase):
    """Every case parses with ast.walk refused and each node visited once."""

    def parse(self, text):
        """Parse TEXT and return (definitions as (name, kind, owner), references as (line, kind, name, caller), bases)."""
        visits, real = Counter(), python._Visitor.visit

        def visit(visitor, node):
            """Count the visit and call the real method."""
            visits[id(node)] += 1
            return real(visitor, node)

        trees, parse = [], ast.parse

        def keep(*args, **kwargs):
            """Parse and keep the tree."""
            trees.append(parse(*args, **kwargs))
            return trees[-1]

        walk = ast.walk
        with mock.patch.object(python.ast, "walk", side_effect=AssertionError("second pass")), \
                mock.patch.object(python.ast, "parse", keep), mock.patch.object(python._Visitor, "visit", visit):
            result = readers.get_reader("python").parse(readers.Source("a.py", text))
        self.assertFalse(result.recovered)
        # Load / Store contexts and operators are shared objects, so only nodes with fields of their own are counted.
        own = [node for node in walk(trees[0]) if node._fields and not isinstance(node, ast.alias)]
        self.assertEqual([visits[id(node)] for node in own], [1] * len(own))
        return ([(row.name, row.kind, row.owner) for row in result.definitions],
                [tuple(ref) for ref in result.references],
                [tuple(base) for base in result.hierarchy])

    def test_builtin_call_kept_when_declared_later(self):
        """A def, async def, class or from-import anywhere in the file keeps the bare builtin call, nested ones too."""
        for later in ("def print(): pass", "async def print(): pass", "class print: pass", "from m import print",
                      "from m import x as print", "if x:\n    def a():\n        def print(): pass",
                      "def a():\n    class B:\n        from m import print"):
            with self.subTest(later=later):
                refs = self.parse("print()\n" + later + "\n")[1]
                self.assertIn((1, "call", "print", None), refs)

    def test_builtin_call_dropped(self):
        """Without such a declaration, also with a plain import or a renamed one, the builtin call is left out."""
        self.assertEqual(self.parse("print()\nimport print\nfrom m import print as other\n")[1], [])

    def test_attribute_call_after_dropped_builtin(self):
        """A dropped bare call does not hide a later attribute call of the same name."""
        self.assertEqual(self.parse("print()\nx.print()\nx.print()\n")[1], [(2, "call", "print", None)])

    def test_first_call_per_caller(self):
        """The first call per definition and name stays, in order of appearance."""
        refs = self.parse("def f():\n    a()\n    x.b()\n    a()\ndef g():\n    a()\na()\na()\nm[0]()\n")[1]
        self.assertEqual(refs, [(2, "call", "a", 0), (3, "call", "b", 0), (6, "call", "a", 1), (7, "call", "a", None)])

    def test_qualifier_of_later_class(self):
        """An all-capitals qualifier counts only when a class of that name is anywhere in the file; every use is kept."""
        refs = self.parse("AB.x\nAB.x\nCD.x\nEf.x\nef.x\ndef f():\n    class AB: pass\ndef CD(): pass\nfrom m import CD\n")[1]
        self.assertEqual(refs, [(1, "qual", "AB", None), (2, "qual", "AB", None), (4, "qual", "Ef", None)])

    def test_qualifier_does_not_hide_call(self):
        """A qualifier and a call of one name under one caller are both kept."""
        refs = self.parse("Aa.x\nAa()\nAa.x\n")[1]
        self.assertEqual(refs, [(1, "qual", "Aa", None), (2, "call", "Aa", None), (3, "qual", "Aa", None)])

    def test_nested_decorators_lambdas_comprehensions_async(self):
        """Definitions, owners, callers and bases of nested code."""
        rows, refs, bases = self.parse(
            "@deco(Ab.c)\n"
            "class Outer(base.Base, object, Mix):\n"
            "    X = [list(y) for y in seq() if ok(y)]\n"
            "    class Inner(Outer):\n"
            "        @wrap\n"
            "        async def __init__(self, a=default()):\n"
            "            f = lambda: inner()\n"
            "            await self.go()\n"
            "            {k: v.items() async for k, v in pairs()}\n"
            "def top():\n"
            "    async def sub():\n"
            "        def list(): pass\n")
        self.assertEqual(rows, [("Outer", "class", ""), ("X", "field", "Outer"), ("Inner", "class", "Outer"),
                                ("__init__", "ctor", "Inner"), ("top", "function", ""), ("sub", "function", "top"),
                                ("list", "function", "sub")])
        # Order of the tree's fields: body before decorators, arguments before body.
        self.assertEqual(refs, [(3, "call", "list", 0), (3, "call", "seq", 0), (3, "call", "ok", 0), (6, "call", "default", 3),
                                (7, "call", "inner", 3), (8, "call", "go", 3), (9, "callx", "items", 3), (9, "call", "pairs", 3),
                                (1, "call", "deco", 0), (1, "qual", "Ab", 0)])
        self.assertEqual(bases, [(0, "Base", ("Mix",)), (2, "Outer", ())])

    def test_second_class_keeps_first_qualifier(self):
        """A later class does not replace the classes seen before it."""
        self.assertEqual(self.parse("class AB: pass\nclass C: pass\nAB.x\n")[1], [(3, "qual", "AB", None)])

    def test_import_keeps_declared_names(self):
        """A from-import does not replace the names declared before it."""
        self.assertIn((3, "call", "print", None), self.parse("def print(): pass\nfrom m import z\nprint()\n")[1])

    def test_repeated_common_method_call(self):
        """A common method is listed once per caller, like any call."""
        self.assertEqual(self.parse("x.items()\nx.items()\n")[1], [(1, "callx", "items", None)])

    def test_every_name_of_a_from_import(self):
        """The first and the last name of one from-import both count."""
        for names in ("z, print", "print, z"):
            with self.subTest(names=names):
                self.assertIn((2, "call", "print", None), self.parse("from m import " + names + "\nprint()\n")[1])

    def test_line_ends(self):
        """CR, CRLF and LF files give the same symbols; a form feed or U+2028 does not end a line."""
        text = ('X = 1\n# a\x0cb\u2028c\nclass A(B):\n    "Doc."\n    Y = 2\n    def f(self,\n'
                '          a):\n        go()\ndef \u017c(): pass\n')
        for end in ("\n", "\r\n", "\r"):
            with self.subTest(end=end):
                result = readers.get_reader("python").parse(readers.Source("a.py", text.replace("\n", end)))
                self.assertFalse(result.recovered)
                self.assertEqual([(row.line, row.name, row.signature) for row in result.definitions],
                                 [(1, "X", "X = 1"), (3, "A", "class A(B)"), (5, "Y", "Y = 2"),
                                  (6, "f", "def f(self, a)"), (9, "\u017c", "def \u017c()")])
                self.assertEqual([tuple(ref) for ref in result.references], [(8, "call", "go", 3)])

    def test_line_ends_of_a_file_with_a_syntax_error(self):
        """The recovery of declarations counts the same lines as for the LF file: CR-only and mixed ends."""
        parser = readers.get_reader("python")
        for text, plain in (("\r".join(["# c", "class A:", "    def f(self):", "        pass", "def broken(:", ""]),) * 2,
                            ("# c\nclass A:\r    def f(self):\r\n        pass\ndef broken(:\n",) * 2):
            plain = plain.replace("\r\n", "\n").replace("\r", "\n")
            with self.subTest(text=text):
                result = parser.parse(readers.Source("a.py", text))
                self.assertTrue(result.recovered)
                self.assertEqual([(row.line, row.name) for row in result.definitions], [(2, "A"), (3, "f"), (5, "broken")])
                self.assertEqual(result, parser.parse(readers.Source("a.py", plain)))

    def test_source_keeps_the_bytes(self):
        """The text has LF ends; the original bytes stay as given."""
        source = readers.Source("a.py", "a\r\nb\rc\n", b"a\r\nb\rc\n")
        self.assertEqual(tuple(source), ("a.py", "a\nb\nc\n", b"a\r\nb\rc\n"))

    def test_line_ends_of_a_properties_file(self):
        """The reader of the bytes counts the same lines as for the LF file: CR-only, CRLF and mixed ends."""
        parser = readers.get_reader("properties")

        def parse(text):
            """Parse the text as a properties file."""
            return parser.parse(readers.Source("a.properties", text, text.encode()))

        plain = "# c\na.b=hello\nk = one \\\n  two\n\nz=last\n"
        self.assertEqual([(row.line, row.name) for row in parse(plain).data], [(2, "a.b"), (3, "k"), (6, "z")])
        for text in (plain.replace("\n", "\r"), plain.replace("\n", "\r\n"), "# c\ra.b=hello\r\nk = one \\\r  two\n\rz=last\r"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), parse(plain))

    def test_split_lines(self):
        """Only LF, CR and CRLF end a line; the last line end opens no further line."""
        split = readers.base.split_lines
        self.assertEqual(split("a\x0cb\u2028c\u2029d\x85e\x0bf\rg\r\nh\n\ni\n"), ["a\x0cb\u2028c\u2029d\x85e\x0bf", "g", "h", "", "i"])
        self.assertEqual(split("a\n\n"), ["a", ""])
        self.assertEqual(split("a"), ["a"])
        self.assertEqual(split(""), [])


if __name__ == "__main__":
    unittest.main()

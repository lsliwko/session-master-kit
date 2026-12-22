"""Reader contract and regression tests using only in-memory input."""
import json
from pathlib import Path
import sys
import unittest
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk import readers


# Each row provides a file, its contents and the ordered expected names.
SAMPLES = {
    "java": ("A.java", 'class A { void start() { run(); } }', "A start"),
    "python": ("a.py", 'class A:\n    def start(self): run()\n', "A start"),
    "generic": ("a.custom", 'function start() {}', "start"),
    "plain": ("a.ini", 'a = 1', ""),
    "xml": ("a.xml", '<item/>', "a"),
    "properties": ("a.properties", 'name=value', "name"),
    "json": ("a.json", '{"name":1}', "name"),
    "yaml": ("a.yaml", 'name: value', "name"),
    "markdown": ("a.md", '# Title\nBody', "Title"),
    "rust": ("a.rs", '/* outer /* inner */\nfn hidden() {}\n*/\npub async fn start() {}', "start"),
    "c": ("a.c", '/* int hidden(); */\nint start(void) {}', "start"),
    "cpp": ("a.cpp", 'namespace X {\nvoid Box::start() {}\n}', "start"),
    "scala": ("a.scala", 'object Box {\n  def start = 1\n}', "Box start"),
    "haskell": ("a.hs", '{- bad = 1 -}\nstart x = x', "start"),
    "kotlin": ("a.kt", 'data class Box(val x: Int)\nsuspend fun start() {}', "Box start"),
    "csharp": ("a.cs", 'class Box {\npublic static void Start() {}\n}', "Box Start"),
    "go": ("a.go", 'func (b *Box) Start() {}', "Start"),
    "javascript": ("a.js", 'const a = "function hide() {}";\nexport const start = () => run();', "start"),
    "typescript": ("a.ts", 'interface Box {}\nconst start = (x: number): number => x', "Box start"),
    "php": ("a.php", '<?php\npublic function start() {}', "start"),
    "ruby": ("a.rb", '# def bad\ndef self.start\nend', "start"),
    "swift": ("a.swift", 'public struct Box {}\nfunc start() {}', "Box start"),
    "dart": ("a.dart", 'void start() {}', "start"),
    "lua": ("a.lua", '--[[\nfunction hidden()\n]]\nlocal function start() end', "start"),
    "perl": ("a.pl", 'sub start { }', "start"),
    "r": ("a.R", 'start <- function(x) x', "start"),
    "groovy": ("a.groovy", 'def start() {}', "start"),
    "elixir": ("a.ex", 'defmodule Box do\n def start(), do: 1\nend', "Box start"),
    "shell": ("a.sh", '# bad() {\nstart() { echo ok; }', "start"),
    "bat": ("a.cmd", '::noop\n:start', "start"),
    "powershell": ("a.ps1", '<#\nfunction Bad {}\n#>\nfunction Start-Task {}', "Start-Task"),
    "sql": ("a.sql", "create table t (x int);\nCREATE VIEW v AS SELECT 1;\ncreate procedure p()\n"
            "create or replace function f()\nselect 'create table hidden';", "t v p f"),
    "makefile": ("Makefile", 'all clean: dep\n\techo bad:\nvar := a', "all clean"),
    "cmake": ("CMakeLists.txt", 'function(start x)\nendfunction()', "start"),
    "dockerfile": ("Dockerfile", 'FROM base AS builder', "builder"),
    "gradle": ("a.gradle", 'tasks.register("start") {}', "start"),
    "terraform": ("a.tf", 'resource "kind" "instance" {}', "instance"),
    "protobuf": ("a.proto", 'message Box {}', "Box"),
    "graphql": ("a.graphql", 'type Box { name: String }', "Box"),
    "html": ("a.html", '<!-- <b id="bad"> -->\n<div id="home">', "home"),
    "css": ("a.css", '/* .bad {} */\n.nav, .title { color: red }', "nav title"),
}


class Contract(unittest.TestCase):
    """Apply the same invariants to every reader."""

    def test_examples(self):
        """Check registration, deterministic immutable records, bounds and graph keys."""
        self.assertEqual(set(SAMPLES), {r.NAME for r in readers.iter_readers()})
        for reader in readers.iter_readers():
            with self.subTest(name=reader.NAME):
                file, text, expected = SAMPLES[reader.NAME]
                self.assertIs(readers.get_reader(reader.NAME.upper()), reader)
                self.assertIs(readers.reader_for(file) or readers.get_reader("generic"), reader)
                source = readers.Source(file, text, text.encode())
                result = reader.parse(source)
                self.assertEqual(result, reader.parse(source))
                self.assertIsInstance(result, readers.Result)
                names = [r.name for r in result.definitions + result.data] + [c.heading for c in result.chunks]
                self.assertEqual(names, expected.split())
                for row in result.definitions + result.references + result.data:
                    self.assertTrue(1 <= row.line <= text.count("\n") + 1)
                for ref in result.references:
                    self.assertTrue(ref.caller is None or 0 <= ref.caller < len(result.definitions))
                for base in result.hierarchy:
                    self.assertEqual(result.definitions[base.key].kind, "class")

    def test_hostile_lines(self):
        """Run long nonmatches without a timing assertion."""
        for reader in readers.iter_readers():
            if reader.ROLE == "code":
                with self.subTest(reader=reader.NAME):
                    source = readers.Source(SAMPLES[reader.NAME][0], "x" * 16000 + " !\n" + "/*" * 4000)
                    reader.parse(source)

    def test_configuration(self):
        """A bad selector or pattern does not disturb adjoining entries or the default registry."""
        spec = dict(name="recipe", extensions=[".recipe"], patterns={"task": "target"}, lines=["#"])
        registry, errors = readers.Registry().configured([dict(spec, patterns={}), dict(spec, extensions=[".py"]), spec])
        self.assertEqual(len(errors), 2)
        self.assertIsNone(readers.reader_for("a.recipe"))
        source = readers.Source("a.recipe", "# task false\ntask build")
        self.assertEqual(registry.reader_for(source.path).parse(source).definitions[0].name, "build")
        updated, errors = registry.configured([dict(spec, name="rust", extensions=[".rs"])])
        self.assertFalse(errors)
        self.assertEqual(updated.reader_for("a.rs").parse(source).definitions[0].kind, "target")


class Regression(unittest.TestCase):
    """Grammar-specific cases where simple substitutions lose information."""

    def test_json5_strings(self):
        """Keep punctuation, escaped quotes and comment markers in JSON5 values."""
        value = 'a,] " // ,} {key: /*x*/'
        source = readers.Source("a.json5", '{key: ' + json.dumps(value) + ', /* done */ }')
        self.assertEqual(readers.reader_for(source.path).parse(source).data[0].text, value)

    def test_python(self):
        """Join multiline headers and recover declarations from invalid source."""
        parser = readers.get_reader("python")
        valid = 'class C:\n    async def build(\n        self, x\n    ):\n        go(x)\n'
        result = parser.parse(readers.Source("x.py", valid))
        self.assertEqual(result.definitions[1].signature, "async def build( self, x )")
        self.assertEqual(result.references[0].caller, 1)
        bad = '"""def hidden():\nclass Fake:\n"""\ndef pending(\n'
        rows = parser.parse(readers.Source("x.py", bad)).definitions
        self.assertEqual([(r.name, r.line) for r in rows], [("pending", 4)])

    def test_python_calls(self):
        """Calls sit on the line of the callee name; builtins drop out; common methods stay as `callx` for the query filter."""
        source = ('def get(k):\n    return k\n\n\nclass A:\n    def run(self, d):\n        d.get(1)\n        x = hash(\n            1).hexdigest()\n'
                  '        return len(x) + open("f")\n')
        result = readers.get_reader("python").parse(readers.Source("x.py", source))
        self.assertEqual([(r.line, r.kind, r.name) for r in result.references], [(7, "callx", "get"), (9, "call", "hexdigest")])
        local = 'def open(p):\n    return p\n\n\ndef use():\n    return open(1)\n'
        result = readers.get_reader("python").parse(readers.Source("y.py", local))
        self.assertEqual([(r.line, r.kind, r.name) for r in result.references], [(6, "call", "open")])
        caps = readers.get_reader("python").parse(readers.Source("z.py", "class H:\n    pass\n\n\nH.make()\nCONFIG.get(1)\n"))
        self.assertEqual([(r.kind, r.name) for r in caps.references if r.kind == "qual"], [("qual", "H")])

    def test_positions(self):
        """Keep CRLF, multibyte offsets, raw strings and nested braces aligned."""
        text = 'α {/* } /* nested */\r\n */ "a\\\"{" // }\n{}}'
        syntax = readers.get_reader("rust").SYNTAX
        clean = readers.scan.mask(text, syntax)
        self.assertEqual(len(clean), len(text))
        self.assertEqual([i for i, c in enumerate(text) if c in "\r\n"],
                         [i for i, c in enumerate(clean) if c in "\r\n"])
        self.assertEqual(list(readers.scan.braces(clean)), [(len(text) - 3, len(text) - 2), (2, len(text) - 1)])
        raw = 'let x = br##"a"#\nfn hidden() {}\n"##;\nfn ok() {}'
        result = readers.get_reader("rust").parse(readers.Source("a.rs", raw))
        self.assertEqual([d.name for d in result.definitions], ["ok"])

    def test_java_graph(self):
        """Resolve method owners, bases, type uses and in-body calls."""
        text = ("/** A container. */\nclass Box extends Base<A,B> implements X,Y {\n"
                "int field;\n Box() { helper(); }\n void go(){ make(); new Node(); Box.TYPE.run(); }\n"
                "abstract int size();\n}")
        source = readers.Source("Box.java", text)
        parser = readers.reader_for(source.path)
        result = parser.parse(source)
        self.assertEqual([r.name for r in result.definitions], ["Box", "field", "Box", "go", "size"])
        self.assertEqual(result.definitions[0].doc, "A container.")
        self.assertEqual(result.hierarchy[0].interfaces, ("X", "Y"))
        self.assertTrue({"new", "type", "call", "qual"} <= {r.kind for r in result.references})
        self.assertEqual(parser.extent(text.splitlines(), 5, "method", 4), 5)

    def test_structured(self):
        """Configure local XML elements without changing the built-in reader."""
        parser = readers.markup.XMLReader({"root": "catalog"}, ({"tag": "sku", "name_attr": "id"},))
        registry = readers.Registry().replacing(parser)
        text = '<root>\n<sku id="box">Label</sku>\n</root>'
        source = readers.Source("items.xml", text)
        self.assertEqual([r.name for r in registry.entries(source.path).parse(source).data], ["items", "box"])
        self.assertEqual(len(readers.reader_for(source.path).parse(source).data), 1)
        self.assertEqual(parser.extent(text.splitlines(), 1, "xml", 4), 3)
        self.assertEqual(parser.extent(text.splitlines(), 2, "xml", 1), 2)
        value = readers.Source("data.yaml", "items:\n  - key: a\n  - key: b\n")
        self.assertEqual([r.text for r in readers.reader_for(value.path).parse(value).data if r.text], ["a", "b"])
        with self.assertRaises(json.JSONDecodeError):
            readers.get_reader("json").parse(readers.Source("bad.json", "{"))

    def test_excerpts(self):
        """Keep header, continuation, single-line and capped excerpt semantics."""
        reader = readers.get_reader("python")
        self.assertEqual(reader.extent(["class A(", "    B):", "    pass"], 1, "class", 4), 2)
        self.assertEqual(reader.extent(["def go():", "    x()"], 1, "function", 4), 2)
        props = readers.get_reader("properties")
        self.assertEqual(props.extent(["key=value\\", "more", "next=1"], 1, "props", 2), 2)
        self.assertEqual(props.line_definition("key=value", "key"), "props")
        self.assertIsNone(props.line_definition("key=value", "other"))
        source = readers.Source("a.md", "# Top\n\nOne\n\nTwo\n## Child\nBody")
        chunks = readers.markdown.MarkdownReader(5).parse(source).chunks
        self.assertGreater(len(chunks), 2)
        self.assertEqual(chunks[-1].heading, "Top > Child")

    def test_bad_declarations(self):
        """Report every invalid entry without changing the built-in instance."""
        spec = dict(name="recipe", filenames=["Recipe"], patterns={"task": "target"})
        invalid = [dict(spec, **bad) for bad in (
            {"syntax": 1}, {"blocks": [["a"]]}, {"quotes": [""]}, {"extensions": ["bad"]},
            {"lines": ["#", "#"]}, {"name": "bad name"}, {"extra": 1}, {"supports": ["callers"]})]
        registry = readers.Registry()
        current, errors = registry.configured(invalid)
        self.assertEqual(len(errors), len(invalid))
        self.assertIs(current, registry)
        self.assertTrue(registry.configured({})[1])
        self.assertIsNone(readers.reader_for(".py"))


if __name__ == "__main__":
    unittest.main()

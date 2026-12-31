#!/usr/bin/env python3
"""code-search.py data entries: "data_entries" configuration, parsers per format (XML, properties, JSON, JSON5, YAML), the
--code / --data filters, `def`, `outline FILE`, limits and failure modes, parser_sig re-parse, config-change rebuild.

Each test builds a tiny fixture project in a temp dir with its own state/index folders and runs the script as a subprocess.
Usage: test-kit-code-search-data.py [KIT_ROOT] (default: the repository root above this file).
"""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
SCRIPT = tkit.kit_path("code-search", folder=KIT)
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SMK_SEARCH_NO_METRICS")

CATALOG = """<?xml version="1.0"?>
<catalog>
  <item id="sword01" kind="weapon"><title>Rusty longsword</title><note>forged in the northern smithy</note></item>
  <item id="shield02" kind="armor"><title>Oak buckler</title></item>
  <meta>quartermaster ledger</meta>
</catalog>
"""
PROPS = "# comment\ngreeting.title = Welcome traveller\nfarewell=Safe journey\\u00e9\nlong.text = first \\\n  second part\n"
JSON_DOC = '{"server": {"host": "alpha.example", "port": 8080, "tags": ["red", "green"]}, "name": "frobnicator"}\n'
JSON5_DOC = '// comment\n{\n  server: {host: "beta.example", /* inline */ retries: 3,},\n  label: "gizmo",\n}\n'
YAML_DOC = "service:\n  name: widgetizer\n  ports:\n    - 80\n    - 443\n  owner: platform team\n"
PY = "def helper_function():\n    return 1\n"
CFG = {"data_entries": {"xml": {"files": {"catalog": "inventory"}, "elements": [{"tag": "item", "name_attr": "id", "ctype": "item", "ctype_attr": "kind"}]}}}


class Base(unittest.TestCase):
    """Fixture project with one file per data format, a code file and the data_entries configuration."""

    def setUp(self):
        """Create the project, state and index folders and the environment; index nothing yet."""
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitsearchdata-"))
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, ".claude"))
        self.write("code/helper.py", PY)
        self.write("data/catalog.xml", CATALOG)
        self.write("data/messages.properties", PROPS)
        self.write("data/server.json", JSON_DOC)
        self.write("data/client.json5", JSON5_DOC)
        self.write("data/service.yaml", YAML_DOC)
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.rag = os.path.join(self.tmp, "rag")
        self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=os.path.join(self.tmp, "state"), CLAUDE_RAG_DIR=self.rag, MASTER_NO_STATS="1")
        self.set_config(CFG)

    def tearDown(self):
        """Remove the temp project."""
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_config(self, code_search):
        """Write the project configuration with the given code_search object."""
        with open(os.path.join(self.proj, ".claude", "session-master-config.json"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"code_search": code_search}))

    def write(self, rel, text, data=None):
        """Write TEXT (or the bytes DATA) to REL under the project; the mtime always advances by 5 s."""
        p = os.path.join(self.proj, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        old = os.path.getmtime(p) if os.path.exists(p) else 0
        with open(p, "wb") as f:
            f.write(data if data is not None else text.encode("utf-8"))
        t = old + 5 if old else 1000000
        os.utime(p, (t, t))

    def run_cs(self, *args):
        """Run code-search.py ARGS in the project; returns the CompletedProcess."""
        return subprocess.run([sys.executable, "-I", SCRIPT] + list(args), cwd=self.proj, env=self.env, capture_output=True, encoding="utf-8", timeout=300)

    def cs(self, *args):
        """Run code-search.py ARGS (without the automatic index), assert exit 0 (1 = nothing found, with a message) and return stdout."""
        r = self.run_cs(*(list(args) + ["--no-index"]))
        self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
        self.assertTrue(r.returncode == 0 or r.stdout.strip(), "exit 1 prints a message")
        return r.stdout

    def index(self):
        """Run `index` and return its stdout."""
        r = self.run_cs("index")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def db(self):
        """Open the index database."""
        return sqlite3.connect(os.path.join(self.rag, "code.sqlite"))


class Entries(Base):
    """Entries per format, filters and queries."""

    def setUp(self):
        """Index the fixture once per test."""
        super().setUp()
        self.out = self.index()

    def test_counts_line(self):
        """`index` reports the data entry and file counts."""
        self.assertIn("data ", self.out)
        self.assertIn("entries from 5 files", self.out)

    def test_xml_file_and_elements(self):
        """XML: the file entry (ctype from the configured root tag) and one entry per configured element, ctype with the attribute value."""
        out = self.cs("def", "catalog", "--data")
        self.assertIn("data/catalog.xml:2  xml/inventory", out)
        out = self.cs("def", "sword01", "--data")
        self.assertIn("data/catalog.xml:3  xml/item:weapon", out)
        self.assertIn("item sword01 (item:weapon)", out)
        out = self.cs("def", "shield02", "--data")
        self.assertIn("xml/item:armor", out)

    def test_xml_text_search(self):
        """Attribute values and element texts are searchable; the file entry leaves configured elements to their own entries."""
        out = self.cs("q", "northern smithy", "--data")
        self.assertIn("catalog.xml:3", out)
        self.assertNotIn("catalog.xml:2", out.split("catalog.xml:3")[0])
        self.assertIn("catalog.xml:2", self.cs("q", "quartermaster ledger", "--data"))

    def test_properties(self):
        """properties: key = name, escapes and continuation lines decoded, comments skipped."""
        out = self.cs("def", "greeting.title", "--data")
        self.assertIn("data/messages.properties:2  props/props", out)
        self.assertIn("Welcome traveller", out)
        self.assertIn("Safe journeyé", self.cs("def", "farewell", "--data"))
        self.assertIn("first second part", self.cs("def", "long.text", "--data"))
        self.assertIn("long.text = first second part", self.cs("q", "second part", "--data"))
        self.assertNotIn("comment", self.cs("outline", "data/messages.properties"))

    def test_json(self):
        """JSON: dotted path signature, scalar value searchable, lines located."""
        out = self.cs("def", "host", "--data")
        self.assertIn("data/server.json:1  json/json  server.host = alpha.example", out)
        self.assertIn("server.json", self.cs("q", "alpha.example frobnicator", "--data"))

    def test_json5(self):
        """JSON5: comments, trailing commas and unquoted keys are read."""
        out = self.cs("def", "retries", "--data")
        self.assertIn("client.json5", out)
        self.assertIn("server.retries = 3", out)
        self.assertIn("label = gizmo", self.cs("def", "label", "--data"))

    def test_yaml(self):
        """YAML: nested mapping, list items, scalar values."""
        out = self.cs("def", "name", "--data")
        self.assertIn("service.yaml", out)
        self.assertIn("service.name = widgetizer", out)
        self.assertIn("platform team", self.cs("q", "platform team", "--data"))
        self.assertIn("service.ports", self.cs("outline", "data/service.yaml"))

    def test_filters(self):
        """q/def: --code leaves out data, --data leaves out code, default shows code first and a data section."""
        self.write("code/widgetizer.py", "def widgetizer():\n    return 2\n")
        self.write("data/widgetizer.properties", "widgetizer = on\n")
        self.index()
        both = self.cs("def", "widgetizer")
        self.assertIn("widgetizer.py", both)
        self.assertIn("-- data (", both)
        self.assertNotIn("widgetizer.properties", self.cs("def", "widgetizer", "--code"))
        self.assertNotIn("widgetizer.py", self.cs("def", "widgetizer", "--data"))
        self.assertIn("widgetizer.properties", self.cs("def", "widgetizer", "--data"))
        self.assertIn("-- data (", self.cs("q", "widgetizer"))
        r = self.run_cs("q", "x", "--code", "--data", "--no-index")
        self.assertNotEqual(r.returncode, 0)

    def test_outline_file(self):
        """outline FILE lists the entries of a data file with lines; an optional regex filters; unknown files fall through."""
        out = self.cs("outline", "data/catalog.xml")
        self.assertIn("    2: inventory", out)
        self.assertIn("    3: item:weapon", out)
        self.assertNotIn("shield02", self.cs("outline", "data/catalog.xml", "sword"))
        self.assertIn("no such class", self.cs("outline", "data/none.xml"))

    def test_stats(self):
        """stats counts the data entries."""
        r = self.run_cs("stats")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("data entries", r.stdout)

    def test_code_unchanged(self):
        """Code symbols are indexed as before next to the data entries."""
        self.assertIn("helper.py:1", self.cs("def", "helper_function", "--code"))


class Behaviour(Base):
    """Configuration keys, limits, failure modes and re-index rules."""

    def test_off_by_default(self):
        """Without "data_entries" no entry is stored and --data finds nothing."""
        self.set_config({})
        out = self.index()
        self.assertNotIn("entries from", out)
        self.assertEqual(self.db().execute("select count(*) from dent").fetchone()[0], 0)
        self.assertIn("no match", self.cs("q", "alpha.example", "--data"))
        self.set_config({"data_entries": {"enabled": False}})
        self.index()
        self.assertEqual(self.db().execute("select count(*) from dent").fetchone()[0], 0)

    def test_extensions_roots_filters(self):
        """extensions, roots, include/exclude regex and skip_name_suffixes narrow the files."""
        self.index()
        self.set_config({"data_entries": {"extensions": [".json"]}})
        self.index()
        paths = {r[0] for r in self.db().execute("select distinct path from dent")}
        self.assertEqual(paths, {"data/server.json"})
        self.set_config({"data_entries": {"exclude_regex": "\\.json5?$", "roots": ["data"]}})
        self.index()
        paths = {r[0] for r in self.db().execute("select distinct path from dent")}
        self.assertNotIn("data/server.json", paths)
        self.assertIn("data/service.yaml", paths)
        self.write("data/messages-de.properties", "hallo.welt = Hallo Welt\n")
        self.set_config({"data_entries": {"skip_name_suffixes": ["-de"]}})
        self.index()
        paths = {r[0] for r in self.db().execute("select distinct path from dent")}
        self.assertNotIn("data/messages-de.properties", paths)
        self.assertIn("data/messages.properties", paths)

    def test_broken_files(self):
        """A broken XML/JSON file is counted as unparsable, the index goes on and the rest is searchable; a fix is picked up."""
        self.write("data/bad.xml", "<a><b></a>")
        self.write("data/bad.json", "{not json")
        out = self.index()
        self.assertIn("2 unparsable", out)
        self.assertIn("server.json", self.cs("def", "host", "--data"))
        self.write("data/bad.json", '{"fixedkey": "now valid"}')
        out = self.index()
        self.assertIn("1 unparsable", out)
        self.assertIn("bad.json", self.cs("def", "fixedkey", "--data"))

    def test_max_bytes(self):
        """Files over max_bytes are skipped and counted."""
        self.set_config({"data_entries": {"max_bytes": 100}})
        self.write("data/big.json", '{"bigkey": "' + "x" * 200 + '"}')
        out = self.index()
        self.assertRegex(out, r"[1-9]\d* skipped \(> 100 bytes\)")
        self.assertIn("no definition", self.cs("def", "bigkey", "--data"))

    def test_cp1252_xml(self):
        """An XML file with an undeclared Windows-1252 byte is still read."""
        self.write("data/old.xml", None, data=b'<?xml version="1.0"?>\n<notes><note id="n1">caf\xe9 menu</note></notes>\n')
        self.set_config({"data_entries": {"xml": {"elements": [{"tag": "note", "name_attr": "id"}]}}})
        self.index()
        self.assertIn("old.xml:2", self.cs("def", "n1", "--data"))

    def test_incremental_and_removal(self):
        """Changing a file replaces its entries, deleting it removes them."""
        self.index()
        self.write("data/server.json", '{"replaced": "newvalue"}')
        self.index()
        self.assertIn("no definition", self.cs("def", "port", "--data"))
        self.assertIn("server.json", self.cs("def", "replaced", "--data"))
        os.remove(os.path.join(self.proj, "data", "server.json"))
        self.index()
        self.assertIn("no definition", self.cs("def", "replaced", "--data"))
        self.assertEqual(self.db().execute("select count(*) from dent where path like '%server.json'").fetchone()[0], 0)
        self.assertEqual(self.db().execute("select count(*) from dfts").fetchone()[0], self.db().execute("select count(*) from dent").fetchone()[0])

    def test_config_change_rebuilds(self):
        """A changed data_entries configuration re-reads every file (unchanged mtimes)."""
        self.index()
        n1 = self.db().execute("select count(*) from dent").fetchone()[0]
        self.set_config({"data_entries": {"extensions": [".yaml"]}})
        self.index()
        n2 = self.db().execute("select count(*) from dent").fetchone()[0]
        self.assertGreater(n1, n2)
        self.assertGreater(n2, 0)

    def test_parser_sig_reparse(self):
        """A changed parser_sig (parser code changed) re-parses unchanged files; an unchanged one does not; removed files go."""
        self.index()
        c = self.db()
        c.execute("delete from dent where name='host'")
        c.commit()
        self.index()
        self.assertEqual(c.execute("select count(*) from dent where name='host'").fetchone()[0], 0, "same parser_sig: no re-parse")
        c.execute("update meta set v='stale' where k='parser_sig'")
        os.remove(os.path.join(self.proj, "data", "service.yaml"))
        c.commit()
        out = self.index()
        self.assertEqual(c.execute("select count(*) from dent where name='host'").fetchone()[0], 2, "new parser_sig: re-parse")
        self.assertEqual(c.execute("select count(*) from dent where path like '%service.yaml'").fetchone()[0], 0)
        self.assertNotEqual(c.execute("select v from meta where k='parser_sig'").fetchone()[0], "stale")
        self.assertIn("indexed", out)

    def test_data_files_refs_still_work(self):
        """The older data_files.ref_regex references keep working next to data_entries (same file in both)."""
        self.write("data/refs.xml", "<a><attribute>Fire</attribute></a>\n")
        cfg = dict(CFG)
        cfg["data_files"] = {"ref_regex": "<attribute>([A-Z]\\w*)", "include_regex": "\\.xml$"}
        self.set_config(cfg)
        self.index()
        self.assertIn("refs.xml", self.cs("uses", "Fire"))
        self.assertIn("refs.xml:1", self.cs("def", "refs", "--data"))

    def test_no_metrics_env(self):
        """SMK_SEARCH_NO_METRICS=1 writes no sqlite-metrics row; without it a query writes one."""
        self.index()
        mp = os.path.join(self.tmp, "state", "sqlite-metrics.jsonl")
        if os.path.exists(mp):
            os.remove(mp)
        env = dict(self.env, SMK_SEARCH_NO_METRICS="1")
        subprocess.run([sys.executable, "-I", SCRIPT, "def", "host", "--data", "--no-index"], cwd=self.proj, env=env, capture_output=True, encoding="utf-8", timeout=300)
        self.assertFalse(os.path.exists(mp))
        self.cs("def", "host", "--data")
        self.assertTrue(os.path.exists(mp))


class SourceHelpers(unittest.TestCase):
    """Source reads, line search and displayed definitions of data_index called directly."""

    def setUp(self):
        """Load the module of the checkout and make a small project folder."""
        modules = unittest.mock.patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        loader = type(sys)("smk_kit_loader")
        loader.__file__ = tkit.kit_path("kit_loader", folder=KIT)
        with open(loader.__file__, encoding="utf-8") as f:
            exec(compile(f.read(), loader.__file__, "exec"), loader.__dict__)
        sys.modules["smk_kit_loader"] = loader
        self.di = loader.load("test_data_index", tkit.kit_path("data_index", folder=KIT))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        with open(os.path.join(self.root, "a.py"), "w", encoding="utf-8") as f:
            f.write("def alpha():\n    return 1\n")
        with open(os.path.join(self.root, "big.txt"), "wb") as f:
            f.write(b"x" * 50)
        with open(os.path.join(self.root, "bin.dat"), "wb") as f:
            f.write(b"a\0b")

    def test_read_source_limits(self):
        """Missing, oversized, binary and escaping paths read as unavailable."""
        read = lambda path, limit=1000: self.di.read_source(self.root, path, limit)
        self.assertIn("alpha", read("a.py"))
        self.assertIsNone(read("missing.py"))
        self.assertIsNone(read("big.txt", 10))
        self.assertIsNone(read("bin.dat"))
        self.assertIsNone(read("../escape.py"))

    def test_show_source_messages(self):
        """An unreadable file and a line past the end of the file print a clear message and count no hit."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.di.show_source(self.root, ("gone.py", 1, "function", "gone"), 5, 1000), 0)
            self.assertEqual(self.di.show_source(self.root, ("a.py", 99, "function", "alpha"), 5, 1000), 0)
        self.assertIn("source unavailable", out.getvalue())
        self.assertIn("indexed line is unavailable; run index", out.getvalue())

    def test_line_hits(self):
        """Exact-name hits come from the line index; without that table, or for a name without letters, nothing is returned."""
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.assertEqual(self.di.line_hits(db, "alpha"), [])
        db.executescript(self.di.SOURCE_SCHEMA)
        db.execute("insert into source_fts(rowid,text,path,line) values(1,'def alpha():','a.py',1)")
        db.execute("insert into source_fts(rowid,text,path,line) values(2,'beta = alpha()','a.py',2)")
        hits = self.di.line_hits(db, "alpha")
        self.assertTrue(all(h[0] == "a.py" for h in hits))
        self.assertEqual(self.di.line_hits(db, "!!"), [])


if __name__ == "__main__":
    sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
    unittest.main(verbosity=2)

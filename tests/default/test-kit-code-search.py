#!/usr/bin/env python3
"""code-search.py regression suite: index lifecycle, parsers, every query command, configuration keys and failure modes.

Every test builds a tiny fixture project in a temp dir with its own state/index folders and runs the CLI entry point.
Usage: test-kit-code-search.py [KIT_ROOT] (default: the repository root above this file).
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import sqlite_fixture  # noqa: E402
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
SCRIPT = tkit.kit_path("code-search", folder=KIT)
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SESSION_MASTER_HELPER_LLM")

ANIMAL = """package com.x;

/** An animal that can speak. Second sentence is ignored. */
public abstract class Animal {
    /** Display name of the animal. */
    protected String displayName;

    /** Make the animal talk. */
    public void speak() {
        log("hello");
    }

    public abstract int legCount();

    private void log(String s) {
        System.out.println(s);
    }
}
"""
DOG = """package com.x;

public class Dog extends Animal implements Pet, Comparable<Dog> {
    /** Fetch the ball and bark. */
    public void fetchBall() {
        speak();
        Ball b = new Ball();
        String t = Mood.TYPE;
        helperUtil();
    }

    public int legCount() { return 4; }
}
"""
PET = """package com.x;

public interface Pet {
    String owner();
}
"""
STRINGS = """package com.x;

public class Strings {
    public static final String UNIQUE_BANNER_TEXT = "x";
    public static final String OTHER = "y";
}
"""
MISC = """package com.x;

public class Misc {
    // the word zorbluxify appears in this method only
    public void zorbluxify() {
        helperUtil();
    }
}
"""
PYSRC = '''"""Module doc."""


class Helper(object):
    """Helper class for totals."""

    def __init__(self):
        """Build it."""
        self.x = 1

    def compute_total(self, items):
        """Add the items up. More text."""
        return sum_all(items)


def sum_all(items):
    """Sum a list."""
    return helperUtil(items)


def helperUtil(x):
    return x
'''
JSSRC = """class Widget extends Base {
    render() {
        return renderPage(this);
    }
}

function renderPage(w) {
    return new Frame(w);
}

const arrowThing = (a) => a + 1;
"""
XML = '<root>\n  <attribute>Mood</attribute>\n  <unit-attribute x="1">Mood</unit-attribute>\n  <attribute>Other</attribute>\n</root>\n'


class Base(unittest.TestCase):
    """Fixture project plus a runner for the script."""

    config = None

    def setUp(self):
        """Create the project (Java, Python, JS, XML), empty state/rag folders and the environment."""
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitcodesearch-"))
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, ".claude"))
        self.write("src/com/x/Animal.java", ANIMAL)
        self.write("src/com/x/Dog.java", DOG)
        self.write("src/com/x/Pet.java", PET)
        self.write("src/com/x/Strings.java", STRINGS)
        self.write("src/com/x/Misc.java", MISC)
        self.write("lib/util.py", PYSRC)
        self.write("web/app.js", JSSRC)
        self.write("data/a.xml", XML)
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.state = os.path.join(self.tmp, "state")
        self.rag = os.path.join(self.tmp, "rag")
        self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.rag, MASTER_NO_STATS="1")
        if self.config is not None:
            self.set_config(self.config)

    def tearDown(self):
        """Remove the temp project."""
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_config(self, code_search, raw=None):
        """Write the project configuration with the given code_search object (or the raw text RAW)."""
        with open(os.path.join(self.proj, ".claude", "session-master-config.json"), "w", encoding="utf-8") as f:
            f.write(raw if raw is not None else json.dumps({"code_search": code_search}))

    def write(self, rel, text, data=None):
        """Write TEXT (or the bytes DATA) to REL under the project; the mtime always advances by 5 s."""
        p = os.path.join(self.proj, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        old = os.path.getmtime(p) if os.path.exists(p) else 0
        with open(p, "wb") as f:
            f.write(data if data is not None else text.encode("utf-8"))
        t = old + 5 if old else 1000000
        os.utime(p, (t, t))

    def run_cs(self, *args, rc=(0, 1), env=None, cwd=None):  # default: 0, or 1 = nothing found (see test_exit_code_no_match)
        """Run code-search.py; assert the exit code RC; return (stdout, stderr)."""
        run = subprocess.run if rc == 1 else fixture_cli.run
        r = run([sys.executable, "-I", SCRIPT] + list(args), cwd=cwd or self.proj, env=env or self.env, capture_output=True, text=True, timeout=300)
        self.assertIn(r.returncode, rc if isinstance(rc, tuple) else (rc,), "args %s\n%s\n%s" % (args, r.stdout, r.stderr))
        return r.stdout, r.stderr

    def index(self, *extra):
        """Run a full `index` and return its output line."""
        return self.run_cs("index", *extra)[0]

    def q(self, *args):
        """Run a query without the automatic refresh; return stdout."""
        return self.run_cs(*(list(args) + ["--no-index"]))[0]

    def db(self):
        """Open the index database read-only for assertions."""
        return sqlite3.connect(os.path.join(self.rag, "code.sqlite"))

    def metrics(self):
        """Return the recorded sqlite-metrics rows."""
        p = os.path.join(self.state, "sqlite-metrics.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]


class MixedLineEnds(Base):
    """A file with mixed line ends and a syntax error."""

    def test_def_and_show(self):
        """`def` names the line of the LF file and `show` prints that declaration."""
        self.write("lib/mixed.py", "# one\r# two\nclass Mixed:\r    def method_one(self):\r\n        return 1\rdef broken(:\n")
        self.index()
        out = self.run_cs("def", "method_one")[0]
        self.assertIn("lib/mixed.py:4 ", out)
        out = self.run_cs("show", "method_one")[0]
        self.assertIn("def method_one(self):", out)
        self.assertIn("return 1", out)
        self.assertNotIn("class Mixed", out)


class CharactersThatEndNoLine(Base):
    """Form feed, vertical tab, U+0085, U+2028 and U+2029 are text: stored lines and excerpts keep the line numbers of the symbols."""

    TEXT = "x=1\n# a\x0c\x0b\x85\u2028\u2029b\n\nf() {\n    needle=1\n}\n"

    def test_stored_lines_show_and_refs(self):
        """Symbol line and stored text line agree; `show` and `refs` print that line."""
        self.write("lib/feed.sh", self.TEXT)
        self.index()
        db = sqlite3.connect(os.path.join(self.tmp, "rag", "code.sqlite"))
        try:
            symbol = db.execute("select line from sym where name='f'").fetchone()[0]
            stored = db.execute("select line from source_fts where path='lib/feed.sh' and text='f() {'").fetchone()[0]
        finally:
            db.close()
        self.assertEqual((symbol, stored), (4, 4))
        out = self.run_cs("show", "f")[0]
        self.assertIn("    4 | f() {", out)
        self.assertIn("    5 |     needle=1", out)
        self.assertIn("lib/feed.sh:5 ", self.run_cs("refs", "needle")[0])

    def test_writers_excerpt(self):
        """The excerpt of a write is the line of the write."""
        self.write("src/com/x/Feed.java", "class Feed {\n    // a\x0cb\u2028c\n    void f() {\n        this.needle = 1;\n    }\n}\n")
        self.index()
        out = self.run_cs("writers", "needle")[0]
        self.assertRegex(out, r"Feed\.java:4 .*this\.needle = 1;")


class IndexLifecycle(Base):
    """index: full, incremental, delete, mtime-only touch, configuration and root changes."""

    def test_full_index_counts(self):
        """The second scan reuses every indexed file and stats shows the totals."""
        out = self.index()
        self.assertRegex(out, r"indexed 8/8 files changed")
        out = self.index()
        self.assertIn("indexed 0/8 files changed", out)
        out = self.run_cs("stats")[0]
        self.assertRegex(out, r"8 files \d+ symbols \d+ refs")

    def test_incremental_add_change_delete(self):
        """A new file is picked up, an edited file replaces its symbols, a deleted file disappears from every table."""
        self.index()
        self.write("src/com/x/Cat.java", "package com.x;\npublic class Cat extends Animal {\n    public void purr() { speak(); }\n}\n")
        out = self.index()
        self.assertIn("indexed 1/9 files changed", out)
        self.assertIn("Cat.purr", self.q("def", "purr"))
        self.write("src/com/x/Cat.java", "package com.x;\npublic class Cat extends Animal {\n    public void meow() { speak(); }\n}\n")
        self.index()
        self.assertIn("no definition", self.q("def", "purr"))
        self.assertIn("Cat.meow", self.q("def", "meow"))
        os.remove(os.path.join(self.proj, "src/com/x/Cat.java"))
        out = self.index()
        self.assertIn("indexed 0/8 files changed", out)
        self.assertIn("no definition", self.q("def", "meow"))
        c = self.db()
        for table in ("sym", "cls", "ref"):
            self.assertEqual(c.execute("select count(*) from %s where path like '%%Cat.java'" % table).fetchone()[0], 0, table)
        self.assertEqual(c.execute("select count(*) from files where path like '%Cat.java'").fetchone()[0], 0)
        self.assertEqual(c.execute("select count(*) from fts").fetchone()[0], c.execute("select count(*) from sym").fetchone()[0],
                         "fts rows of the deleted file are gone too")
        self.assertEqual(self.q("q", "meow").strip(), "no match (run `index`?)")

    def test_mtime_only_touch_reindexes_same_symbols(self):
        """Touching a file re-reads it (changed=1) without duplicating its symbols."""
        self.index()
        before = self.db().execute("select count(*) from sym").fetchone()[0]
        p = os.path.join(self.proj, "src/com/x/Dog.java")
        os.utime(p, (2000000, 2000000))
        out = self.index()
        self.assertIn("indexed 1/8 files changed", out)
        self.assertEqual(self.db().execute("select count(*) from sym").fetchone()[0], before)

    def test_size_change_with_preserved_mtime(self):
        """A larger source replaces the old symbols even when its timestamp is restored."""
        self.index()
        p = os.path.join(self.proj, "src/com/x/Pet.java")
        mt = os.path.getmtime(p)
        with open(p, "w") as f:
            f.write("package com.x;\npublic interface Pet {\n    String ownerRenamed();\n}\n")
        os.utime(p, (mt, mt))
        self.index()
        self.assertIn("no definition", self.q("def", "owner"))
        self.assertIn("Pet.ownerRenamed", self.q("def", "ownerRenamed"))

    def test_config_change_forces_full_reread(self):
        """Changing the code_search configuration re-reads every file on the next `index`."""
        self.index()
        self.set_config({"extensions": [".py"]})
        out = self.index()
        self.assertIn("indexed 1/1 files changed", out)
        self.assertIn("no definition", self.q("def", "Animal"))
        self.assertIn("Helper", self.q("def", "Helper"))

    def test_foreign_root_refused_and_forced(self):
        """Indexing another root into a used index exits 2 and leaves it intact; --force-root replaces it."""
        self.index()
        other = os.path.join(self.tmp, "other")
        os.makedirs(os.path.join(other, "src"))
        with open(os.path.join(other, "src", "O.java"), "w") as f:
            f.write("public class OtherThing {}\n")
        out, err = self.run_cs("index", "--root", other, rc=2)
        self.assertIn("refused", err)
        self.assertIn("Animal", self.q("def", "Animal"))
        self.run_cs("index", "--root", other, "--force-root")
        self.assertIn("OtherThing", self.q("def", "OtherThing"))
        self.assertIn("no definition", self.q("def", "Animal"))

    def test_schema_signature_mismatch_rebuilds(self):
        """A stored config signature that differs (older schema) makes `index` delete and rebuild all rows."""
        self.index()
        c = self.db()
        c.execute("insert or replace into meta values('config', 'old-schema|1')")
        c.execute("insert into sym(path,module,line,kind,name,owner,sig,doc) values('ghost.java','',1,'class','GhostOnly','','','')")
        c.commit()
        c.close()
        out = self.index()
        self.assertIn("indexed 8/8 files changed", out)
        self.assertIn("no definition", self.q("def", "GhostOnly"))

    def test_empty_project(self):
        """A project without sources indexes cleanly (0 files) and every query answers with a clear message."""
        for d in ("src", "lib", "web", "data"):
            shutil.rmtree(os.path.join(self.proj, d))
        self.assertIn("indexed 0/0 files", self.index())
        self.assertIn("0 files 0 symbols 0 refs", self.run_cs("stats")[0])
        self.assertIn("no match", self.q("q", "anything"))
        self.assertIn("no definition", self.q("def", "X"))
        self.assertIn("no such class", self.q("outline", "X"))
        self.assertIn("no such class", self.q("hier", "X"))
        self.assertIn("no such method", self.q("callees", "X"))
        self.assertIn("0 call sites", self.q("callers", "X"))
        self.assertIn("0 Java uses", self.q("uses", "X"))

    def test_non_utf8_and_bad_files_skipped(self):
        """Non-UTF-8 bytes are decoded with replacement; a file whose parse raises is reported, skipped and does not stop the index."""
        self.write("src/com/x/Latin.java", "", data=b"package com.x;\npublic class Latin { // caf\xe9 \xff\n    public void okMethod() {}\n}\n")
        self.write("src/com/x/Binary.java", "", data=b"\x00\x01\x02\xfe\xff garbage {{{ ((( \x00")
        self.write("src/com/x/Empty.java", "")
        out, err = self.run_cs("index")
        self.assertIn("indexed 10/10", out)
        self.assertIn("Latin.okMethod", self.q("def", "okMethod"))
        self.assertIn("Animal", self.q("def", "Animal"))

    def test_parse_error_counted_and_skipped(self):
        """A parser exception is printed as `parse error PATH`, the file is still recorded and other files stay indexed."""
        patched = os.path.join(self.tmp, "kit")
        tkit.copy_kit(patched, KIT)	# the whole kit tree (scripts, providers/, ...)
        path = os.path.join(patched, "smk", "readers", "java.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(src.replace("READER = JavaReader()", """
class FailingReader(JavaReader):
    def parse(self, source, options=Options()):
        if "Pet" in source.path:
            raise RuntimeError("boom")
        return super().parse(source, options)

READER = FailingReader()"""))
        r = subprocess.run([sys.executable, "-I", os.path.join(patched, "code-search.py"), "index"], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("parse error src/com/x/Pet.java boom", r.stderr)
        self.assertIn("indexed 8/8", r.stdout)
        self.assertIn("Animal", subprocess.run([sys.executable, "-I", os.path.join(patched, "code-search.py"), "def", "Animal", "--no-index"],
                                             cwd=self.proj, env=self.env, capture_output=True, text=True).stdout)

    def test_concurrent_query_during_index(self):
        """Queries running while a re-index writes never crash and never see a half-built database."""
        for i in range(60):
            self.write("src/gen/G%d.java" % i, "public class G%d {\n    public void m%d() { helperUtil(); }\n}\n" % (i, i))
        self.index()
        for i in range(60):
            self.write("src/gen/G%d.java" % i, "public class G%d {\n    public void n%d() { helperUtil(); }\n}\n" % (i, i))
        connect = sqlite3.connect
        writer = self.db()
        self.addCleanup(writer.close)
        with writer, mock.patch.object(sqlite3, "connect", lambda path, **kw: connect(path, **dict(kw, timeout=0))):
            writer.execute("begin immediate")
            self.assertEqual(self.run_cs("index", rc=0), ("another index is running\n", ""))
        results = []

        def query():
            """Run repeated `def Animal` queries against the index and collect (rc, output)."""
            for _ in range(8):
                r = subprocess.run([sys.executable, "-I", SCRIPT, "def", "Animal", "--no-index"], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
                results.append((r.returncode, r.stdout, r.stderr))
        t = threading.Thread(target=query)
        t.start()
        self.index()
        t.join()
        self.assertEqual(len(results), 8)
        for rc, out, err in results:
            self.assertEqual(rc, 0, err)
            self.assertIn("Animal", out)
        self.assertIn("G59.n59", self.q("def", "G59.n59"))


class Open(Base):
    """The index connection, called directly."""

    def test_failed_open_closes_its_connection(self):
        """A failure in any statement of the open, Ctrl-C too, leaves no open handle."""
        env = {"SESSION_MASTER_DIR": self.state, "SESSION_MASTER_PROJECT_DIR": self.proj}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "path", [KIT] + sys.path):
            from smk.search import code_search as module
            db = os.path.join(self.tmp, "open.sqlite")

            def new():
                """Open a new database: it gets the kit's mark first."""
                if os.path.exists(db):
                    os.remove(db)
                return module.connect()
            with mock.patch.object(module, "db_path", lambda: db):
                sqlite_fixture.check_open(self, new, 8)


class Parsers(Base):
    """Java, Python and generic parsers through the query commands."""

    def setUp(self):
        """Index the fixture once per test."""
        super().setUp()
        self.index()

    def test_java_symbols(self):
        """Java: class, field, method, abstract method, ctor-less owner, doc sentence, signature."""
        out = self.q("def", "Animal")
        self.assertIn("src/com/x/Animal.java:4", out)
        self.assertIn("An animal that can speak.", out)
        self.write("src/com/x/Multi.java", "/**\n * First line sentence.\n * More lines here.\n * @author x\n */\npublic class Multi {}\n")
        self.index()
        out = self.q("def", "Multi")
        self.assertIn("First line sentence.", out)
        self.assertNotIn("More lines", out)
        self.assertNotIn("@author", out)
        self.assertIn("f Animal.displayName", self.q("def", "Animal.displayName"))
        self.assertIn("m Animal.legCount", self.q("def", "legCount"))
        self.assertIn("m Animal.speak", self.q("def", "Animal.speak"))
        out = self.q("def", "legCount")
        self.assertEqual(len(out.strip().splitlines()), 2, "abstract in Animal and concrete in Dog")

    def test_def_owner_narrows_and_case_fallback(self):
        """`Owner.name` narrows; a wrong owner finds nothing; a lower-case name falls back to a case-insensitive match."""
        self.assertIn("Dog.legCount", self.q("def", "Dog.legCount"))
        self.assertNotIn("Animal.legCount", self.q("def", "Dog.legCount"))
        self.assertIn("no definition", self.q("def", "Cat.legCount"))
        self.assertIn("Animal", self.q("def", "animal"))

    def test_python_symbols(self):
        """Python: class with bases, __init__ as ctor, methods with owner, docstring first sentence, module function."""
        out = self.q("def", "Helper")
        self.assertIn("lib/util.py:4", out)
        self.assertIn("Helper class for totals.", out)
        self.assertIn("c Helper.__init__", self.q("def", "Helper.__init__"))
        out = self.q("def", "compute_total")
        self.assertIn("m Helper.compute_total", out)
        self.assertIn("Add the items up.", out)
        self.assertIn("f sum_all", self.q("def", "sum_all"))
        self.assertIn("lib/util.py", self.q("callees", "compute_total"))
        self.assertIn("sum_all", self.q("callees", "Helper.compute_total"))

    def test_python_common_method_names(self):
        """A common method name (get, add) lists its callers only when the project defines a function of that name."""
        self.write("lib/store.py", "class Store:\n    def add(self, x):\n        return x\n\n\ndef fill(s, d):\n    s.add(1)\n    d.get(2)\n    d.update({})\n")
        self.index()
        out = self.q("callers", "add")
        self.assertIn("lib/store.py:7  in fill", out)
        self.assertIn("1 call sites", out)
        self.assertIn("0 call sites", self.q("callers", "update"))
        self.assertIn("add", self.q("callees", "fill"))
        self.assertNotIn("update", self.q("callees", "fill"))

    def test_generic_language(self):
        """JavaScript through parse_generic: class extends, method owner, function, arrow function, `new` ref."""
        self.assertIn("web/app.js:1", self.q("def", "Widget"))
        self.assertIn("no definition", self.q("def", "render"), "GAP: a method without a declaration keyword is not detected by the generic scanner")
        self.assertIn("renderPage", self.q("def", "renderPage"))
        self.assertIn("arrowThing", self.q("def", "arrowThing"))
        self.assertIn("extends Base", self.q("hier", "Widget"))
        self.assertIn("web/app.js", self.q("callers", "renderPage"))
        self.assertIn("(new)", self.q("callers", "Frame"))

    def test_hier(self):
        """hier: superclass chain (external ends), interfaces, direct subclasses and implementors."""
        out = self.q("hier", "Dog")
        self.assertIn("extends Animal  implements Pet,Comparable", out)
        self.assertIn("super chain: Animal (src/com/x/Animal.java)", out)
        out = self.q("hier", "Animal")
        self.assertIn("Dog  src/com/x/Dog.java", out)
        self.assertIn("1 direct subclasses/implementors", out)
        out = self.q("hier", "Pet")
        self.assertIn("Dog  src/com/x/Dog.java", out)
        self.assertIn("no such class", self.q("hier", "Nope"))

    def test_hier_cycle_terminates(self):
        """A circular extends chain does not loop forever."""
        self.write("src/com/x/A1.java", "class A1 extends B1 {}\n")
        self.write("src/com/x/B1.java", "class B1 extends A1 {}\n")
        self.index()
        self.assertIn("super chain:", self.q("hier", "A1"))

    def test_outline(self):
        """outline lists members with line and signature, the REGEX filters them case-insensitively, unknown class is a message."""
        out = self.q("outline", "Animal")
        self.assertIn("== src/com/x/Animal.java:4", out)
        for name in ("displayName", "speak", "legCount", "log"):
            self.assertIn(name, out)
        out = self.q("outline", "Animal", "SPEAK")
        self.assertIn("speak", out)
        self.assertNotIn("legCount", out)
        self.assertIn("no such class", self.q("outline", "Nope"))

    def test_callers_callees(self):
        """callers: call sites with enclosing method; --module filters by path prefix; callees lists names; -n limits."""
        out = self.q("callers", "speak")
        self.assertRegex(out, r"src/com/x/Dog.java:\d+  in Dog.fetchBall")
        self.assertIn("2 call sites of helperUtil()", self.q("callers", "helperUtil", "--module", "src"))
        self.assertIn("1 call sites of helperUtil()", self.q("callers", "helperUtil", "--module", "lib"))
        self.assertIn("(new)", self.q("callers", "Ball"))
        out = self.q("callers", "helperUtil", "-n", "1")
        self.assertIn("... 2 more (raise -n)", out)
        out = self.q("callees", "Dog.fetchBall")
        self.assertIn("calls: speak, Ball, helperUtil", out)  # `new Ball(` is also a call by name
        self.assertIn("no such method", self.q("callees", "nopeMethod"))

    def test_uses(self):
        """uses: `Type.TYPE` in Java and data-file references when data_files.ref_regex is configured."""
        out = self.q("uses", "Mood")
        self.assertIn("2 Java uses, 0 XML files with attribute Mood", out)
        self.assertIn("TYPE in Dog.fetchBall", out)
        self.assertIn("Dog.fetchBall", self.q("uses", "Ball"))

    def test_q_camel_case_and_ranking(self):
        """q splits camelCase queries, finds a symbol by a word in its name, ranks name matches above doc-only matches, class above field."""
        self.assertIn("Dog.fetchBall", self.q("q", "fetchBall"))
        self.assertIn("Dog.fetchBall", self.q("q", "fetch ball"))
        self.assertIn("Animal.speak", self.q("q", "speak"))
        out = self.q("q", "legCount").splitlines()
        self.assertIn("legCount", out[0])
        self.write("src/com/x/Talk.java", "public class Talk {\n    /** speak speak speak. */\n    public void other() {}\n    public void speakNow() {}\n}\n")
        self.index()
        out = self.q("q", "speak").splitlines()
        first_other = next(i for i, l in enumerate(out) if "Talk.other" in l)
        first_name = next(i for i, l in enumerate(out) if "speak" in l.split("  ")[2].split(".")[-1].lower() if len(l.split("  ")) > 2)
        self.assertLess(first_name, first_other, "name match beats doc-only match\n" + "\n".join(out))
        self.write("src/com/x/Zeta.java", "public class Zeta {\n    int zetaValue;\n}\n")
        self.index()
        out = self.q("q", "zeta").splitlines()
        self.assertIn("c Zeta", out[0], "class before field")

    def test_q_empty_and_stopwords(self):
        """A query made only of stop words prints `no terms`; -k limits the rows."""
        self.assertEqual(self.q("q", "the of and").strip(), "no terms")
        self.assertLessEqual(len(self.q("q", "animal dog pet", "-k", "2").strip().splitlines()), 2)

    def test_unknown_symbol_messages(self):
        """Unknown symbols give a clear message for every query command."""
        for args, msg in ((("def", "Zzz"), "no definition"), (("outline", "Zzz"), "no such class"), (("hier", "Zzz"), "no such class"),
                          (("callees", "Zzz"), "no such method"), (("q", "qqqqzzzz"), "no match")):
            self.assertIn(msg, self.q(*args))

    def test_exit_code_no_match(self):
        """Query commands exit 1 when nothing is found and 0 when something is (hier on an unknown class stays 0)."""
        for args in (("def", "Zzz"), ("outline", "Zzz"), ("callees", "Zzz"), ("callers", "Zzz"), ("uses", "Zzz"), ("q", "qqqqzzzz"), ("q", "the of and")):
            self.run_cs(*args, "--no-index", rc=1)
        self.run_cs("hier", "Zzz", "--no-index", rc=0)
        for args in (("def", "Animal"), ("outline", "Animal"), ("q", "zorbluxify"), ("callers", "helperUtil"), ("hier", "Dog")):
            self.run_cs(*args, "--no-index", rc=0)

    def test_unknown_subcommand_and_missing_args(self):
        """argparse errors exit with 2, no traceback."""
        out, err = self.run_cs("bogus", rc=2)
        self.assertNotIn("Traceback", err)
        out, err = self.run_cs("def", rc=2)
        self.assertNotIn("Traceback", err)


class SourceQueries(Base):
    """Source-file queries: default and explicit patterns, `show` and `refs`."""
    def test_project_reader(self):
        """Route a configured language through every declaration and text query."""
        self.write("src/tasks.recipe", "# task hidden\ntask batchSync\n")
        self.set_config({"readers": [{"name": "invalid", "extensions": [".py"], "patterns": {"task": "target"}},
                                     {"name": "recipe", "extensions": [".recipe"], "syntax": {"lines": ["#"]},
                                      "patterns": {"task": "target"}}]})
        _, err = self.run_cs("index")
        self.assertIn("readers[0]", err)
        for cmd in ("def", "show", "refs", "q"):
            self.assertIn("tasks.recipe:2", self.q(cmd, "batchSync"))
        self.assertIn("task batchSync", self.q("outline", "tasks.recipe"))
        self.assertIn("no definition", self.q("def", "hidden"))


    def test_default_and_explicit_patterns(self):
        """Default patterns index the common source types and skip generated and oversized files; explicit settings override them."""
        self.write("Makefile", "all: unique_target\n")
        self.write("scripts/deploy.sh", "deploy() {\n  echo lineNectar\n}\n")
        self.write("web/module.mjs", "export function startService() {}\n")
        self.write("src/Model.scala", "object Galaxy {\n  def orbit() = 1\n}\n")
        for path in ("build/log.sh", "vendor/log.sh", "web/code.min.js", ".env.example",
                     "secrets.json", "package-lock.json", "web/large.js"):
            self.write(path, "oversizedsecret " + "x" * 160)
        self.set_config({"max_bytes": 150})
        self.index()
        with self.db() as db:
            paths = {path for path, in db.execute("select path from files")}
        self.assertTrue({"Makefile", "scripts/deploy.sh", "web/module.mjs", "src/Model.scala"} <= paths)
        self.assertFalse({"build/log.sh", "vendor/log.sh", "web/code.min.js", ".env.example", "web/large.js",
                          "secrets.json", "package-lock.json"} & paths)
        self.assertIn("scripts/deploy.sh:2", self.q("q", "lineNectar"))
        self.assertIn("Model.scala:2", self.q("def", "orbit"))
        self.assertIn("module.mjs:1", self.q("def", "startService"))
        self.assertIn("Makefile:1", self.q("q", "unique_target"))
        self.write("scripts/custom.txt", "new source\n")
        self.set_config({"roots": ["scripts"], "extensions": [".java"], "include_regex": ["ignored"],
                         "include_patterns": ["^scripts/.+[.]txt$"], "exclude_regex": ["ignored"],
                         "exclude_patterns": ["blocked"]})
        self.assertIn("indexed 1/1", self.index())
        self.assertIn("custom.txt:1", self.q("q", "new source"))

    def test_bad_pattern_and_automatic_membership_update(self):
        """An invalid pattern fails with a readable error and keeps the old index; a valid change updates membership without a full rebuild."""
        self.write("web/add.sh", "added() { true; }\n")
        self.set_config({"include_patterns": ["[.]java$"]})
        self.index()
        old_id = self.db().execute("select id from sym where name='Animal'").fetchone()
        self.set_config({"include_patterns": ["[broken"]})
        out, err = self.run_cs("index", rc=2)
        self.assertIn("include_patterns", err)
        self.assertIn("[broken", err)
        self.assertNotIn("Traceback", err)
        self.assertIn("Animal", self.q("def", "Animal"))
        self.set_config({"include_patterns": ["[.]java$", "[.]sh$"], "exclude_patterns": ["Dog"]})
        self.assertIn("add.sh:1", self.run_cs("def", "added")[0])
        self.assertIn("no definition", self.q("def", "Dog"))
        self.assertEqual(self.metrics()[-2]["index"], {"reused": 4, "changed": 1, "removed": 1})
        self.assertEqual(self.db().execute("select id from sym where name='Animal'").fetchone(), old_id)

    def test_show_length_ambiguity_and_reference_groups(self):
        """`show` honours the line limit and numbered picks, and `refs` groups references as defined, set, tested and used."""
        self.write("scripts/first.sh", "launch() {\n  echo keeper\n  echo ending\n}\n")
        self.write("scripts/second.sh", "launch() {\n  echo second\n}\n")
        self.write("scripts/flags.sh", "flag=1\nif test \"${flag}\"; then echo ok; fi\necho 'in case' $flag\n")
        self.write("data/app.properties", "hello.key=first\\\n    second\nother=entry\n")
        self.set_config({"data_entries": True})
        self.index()
        self.assertIn("1. scripts/first.sh:1", self.q("show", "launch"))
        self.assertIn("2. scripts/second.sh:1", self.q("show", "launch"))
        self.assertIn("first.sh:1", self.q("show", "launch", "--pick", "1", "--lines", "1"))
        self.assertIn("... more", self.q("show", "launch", "--pick", "1", "--lines", "1"))
        self.assertIn("echo second", self.q("show", "launch", "--pick", "2"))
        self.assertIn("second", self.q("show", "hello.key"))
        self.assertNotIn("other=entry", self.q("show", "hello.key"))
        groups = self.q("refs", "flag")
        for category, line in (("set", 1), ("tested", 2), ("used", 3)):
            self.assertIn(f"-- {category} (1) --\nscripts/flags.sh:{line}", groups)
        self.assertIn("-- defined (2) --", self.q("refs", "launch"))


class ConfigKeys(Base):
    """Every code_search configuration key."""

    def test_extensions_and_roots(self):
        """extensions limits file types; roots (globs) limit folders."""
        self.set_config({"extensions": [".java"], "roots": ["src"]})
        self.assertIn("indexed 5/5", self.index())
        self.assertIn("no definition", self.q("def", "Helper"))
        self.set_config({"roots": ["lib", "web"]})
        self.assertIn("indexed 2/2", self.index())
        self.assertIn("Helper", self.q("def", "Helper"))
        self.assertIn("no definition", self.q("def", "Animal"))
        self.set_config({"roots": ["src/*"]})
        self.assertIn("indexed 5/5", self.index())

    def test_include_exclude_regex(self):
        """include_regex keeps only matching paths; exclude_regex drops matching paths."""
        self.set_config({"include_regex": ["Dog\\.java$", "util\\.py$"]})
        self.assertIn("indexed 2/2", self.index())
        self.set_config({"exclude_regex": ["Strings", "^web/"]})
        self.index()
        self.assertIn("no definition", self.q("def", "Strings"))
        self.assertIn("no definition", self.q("def", "Widget"))
        self.assertIn("Animal", self.q("def", "Animal"))

    def test_exclude_dirs(self):
        """exclude_dirs names are never entered; the default list skips node_modules and build; an explicit list replaces the default."""
        self.write("node_modules/dep/index.js", "function depFunction() {}\n")
        self.write("build/Gen.java", "public class BuildGenerated {}\n")
        self.write("src/skipme/S.java", "public class SkippedClass {}\n")
        self.index()
        self.assertIn("no definition", self.q("def", "depFunction"))
        self.assertIn("no definition", self.q("def", "BuildGenerated"))
        self.assertIn("SkippedClass", self.q("def", "SkippedClass"))
        self.set_config({"exclude_dirs": ["skipme"]})
        self.index()
        self.assertIn("no definition", self.q("def", "SkippedClass"))
        self.assertIn("depFunction", self.q("def", "depFunction"), "explicit list replaces the default")

    def test_skip_fts_owners(self):
        """Fields of skip_fts_owners stay out of `q` but `def` still finds them."""
        self.index()
        self.assertIn("UNIQUE_BANNER_TEXT", self.q("q", "unique banner text"))
        self.set_config({"skip_fts_owners": ["Strings"]})
        self.index()
        self.assertNotIn("UNIQUE_BANNER_TEXT", self.q("q", "unique banner text"))
        self.assertIn("Strings.UNIQUE_BANNER_TEXT", self.q("def", "UNIQUE_BANNER_TEXT"))

    def test_data_files_ref_regex(self):
        """data_files.ref_regex records the first capture group; `uses TYPE` lists the files; include/exclude/extensions narrow them."""
        dfc = {"ref_regex": "<[\\w-]*attribute[\\w-]*\\b[^>]*>\\s*([A-Z]\\w*)", "include_regex": "\\.xml$"}
        self.set_config({"data_files": dfc})
        out = self.index()
        self.assertIn("indexed 8/8", out)
        out = self.q("uses", "Mood")
        self.assertIn("1 XML files with attribute Mood", out)
        self.assertIn("data/a.xml:2  xml x2", out)
        self.assertIn("1 XML files with attribute Other", self.q("uses", "Other"))
        self.write("data/b.json", '{"attribute": "Mood"}\n')
        self.write("data/c.yaml", "attribute: Mood\n")
        self.write("data/d.properties", "attribute=Mood\n")
        self.set_config({"data_files": {"ref_regex": "attribute\\W+([A-Z]\\w*)", "extensions": [".json", ".yaml", ".properties"]}})
        self.index()
        out = self.q("uses", "Mood")
        for f in ("data/b.json", "data/c.yaml", "data/d.properties"):
            self.assertIn(f, out)
        self.assertNotIn("a.xml", out)
        self.set_config({"data_files": {"ref_regex": "attribute\\W+([A-Z]\\w*)", "extensions": [".json", ".yaml"], "exclude_regex": "c\\.yaml"}})
        self.index()
        out = self.q("uses", "Mood")
        self.assertIn("data/b.json", out)
        self.assertNotIn("c.yaml", out)

    def test_data_file_removed_and_changed(self):
        """A data file's refs follow edits and deletion like code files do."""
        self.set_config({"data_files": {"ref_regex": "<attribute>([A-Z]\\w*)", "include_regex": "\\.xml$"}})
        self.index()
        self.write("data/a.xml", "<attribute>Fresh</attribute>\n")
        self.index()
        self.assertIn("1 XML files with attribute Fresh", self.q("uses", "Fresh"))
        self.assertIn("0 XML files with attribute Mood", self.q("uses", "Mood"))
        os.remove(os.path.join(self.proj, "data/a.xml"))
        self.index()
        self.assertIn("0 XML files with attribute Fresh", self.q("uses", "Fresh"))

    def test_json5_config(self):
        """The project configuration may be JSON5 (comments, trailing commas, single quotes)."""
        self.set_config(None, raw="{\n  // comment\n  'code_search': {\n    'extensions': ['.py',],\n  },\n}\n")
        self.assertIn("indexed 1/1", self.index())

    def test_config_file_option(self):
        """--config FILE accepts the keys directly or wrapped in `code_search`; an unreadable file exits 2."""
        cfg = os.path.join(self.tmp, "c1.json")
        with open(cfg, "w") as f:
            json.dump({"extensions": [".py"]}, f)
        self.assertIn("indexed 1/1", self.index("--config", cfg))
        with open(cfg, "w") as f:
            json.dump({"code_search": {"extensions": [".js"]}}, f)
        self.assertIn("indexed 1/1", self.index("--config", cfg))
        out, err = self.run_cs("index", "--config", os.path.join(self.tmp, "missing.json"), rc=2)
        self.assertIn("cannot read config", err)
        with open(cfg, "w") as f:
            f.write("{not json")
        self.run_cs("index", "--config", cfg, rc=2)

    def test_db_override_env(self):
        """$CODE_SEARCH_DB redirects the index file."""
        db = os.path.join(self.tmp, "elsewhere", "my.sqlite")
        env = dict(self.env, CODE_SEARCH_DB=db)
        self.run_cs("index", env=env)
        self.assertTrue(os.path.exists(db))
        self.assertFalse(os.path.exists(os.path.join(self.rag, "code.sqlite")))

    def test_config_db_key(self):
        """The `db` key is relative to the project root."""
        self.set_config({"db": "idx/code.sqlite"})
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_RAG_DIR"}
        self.run_cs("index", env=env)
        self.assertTrue(os.path.exists(os.path.join(self.proj, "idx", "code.sqlite")))

    def test_state_dir_without_rag_env(self):
        """Without CLAUDE_RAG_DIR the index lives in .smk/db of the project, not in the state folder."""
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_RAG_DIR"}
        self.run_cs("index", env=env)
        self.assertTrue(os.path.exists(os.path.join(self.proj, ".smk", "db", "code.sqlite")))
        self.assertFalse(os.path.exists(os.path.join(self.state, "rag", "code.sqlite")))

    def test_root_option_and_find_project(self):
        """Without env the project is the nearest folder with .claude/.git above the cwd; --root overrides."""
        env = {k: v for k, v in self.env.items() if k not in ("CLAUDE_PROJECT_DIR",)}
        sub = os.path.join(self.proj, "src", "com")
        out, _ = self.run_cs("index", env=env, cwd=sub)
        self.assertIn("indexed 8/8", out)
        env2 = dict(self.env)
        out, _ = self.run_cs("index", "--root", self.proj, env=env2, cwd=self.tmp)
        self.assertIn("indexed 0/8", out)


class Metrics(Base):
    """sqlite-metrics.jsonl rows."""

    def test_rows_have_no_query_text(self):
        """Each command appends one row with tool/op/ms/ok and counts; the query text and result text never appear."""
        self.index()
        self.run_cs("q", "zorbluxify", "--no-index")
        self.run_cs("def", "Animal", "--no-index")
        self.run_cs("def", "Missing", "--no-index")
        with open(os.path.join(self.state, "sqlite-metrics.jsonl"), encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("zorbluxify", raw)
        self.assertNotIn("Animal", raw)
        rows = self.metrics()
        self.assertEqual([r["op"] for r in rows], ["index", "q", "def", "def"])
        for r in rows:
            self.assertEqual(r["tool"], "code-search")
            self.assertTrue(r["ok"])
            self.assertEqual(r["db"], "code.sqlite")
            self.assertGreaterEqual(r["ms"], 0)
            self.assertNotIn("via", r)
        self.assertEqual(rows[1]["result_count"], 1)
        self.assertEqual(rows[3]["result_count"], 0)

    def test_via_env_and_index_metrics(self):
        """SESSION_MASTER_SEARCH_VIA is recorded (cut to 16 chars); an automatic refresh adds the index counts."""
        self.index()
        c = self.db()
        c.execute("insert or replace into meta values('last_index','1')")
        c.commit()
        c.close()
        self.write("src/com/x/Pet.java", PET + "\n")
        env = dict(self.env, SESSION_MASTER_SEARCH_VIA="x" * 40)
        self.run_cs("def", "Pet", env=env)
        row = self.metrics()[-1]
        self.assertEqual(row["via"], "x" * 16)
        self.assertEqual(row["index"], {"reused": 7, "changed": 1, "removed": 0})

    def test_failed_command_row_is_not_ok(self):
        """A command that raises records ok=false."""
        self.index()
        self.run_cs("outline", "Animal", "[", "--no-index", rc=1)
        row = self.metrics()[-1]
        self.assertEqual((row["op"], row["ok"]), ("outline", False))

    def test_metrics_rotation(self):
        """The latest 1,024 reads survive rotation and an index-only event."""
        os.makedirs(self.state, exist_ok=True)
        p = os.path.join(self.state, "sqlite-metrics.jsonl")
        with open(p, "w") as f:
            for i in range(4000):
                f.write(json.dumps({"ts": i, "db": "rag/code.sqlite", "tool": "code-search", "op": "q", "ms": 1, "ok": True, "result_count": 0}) + "\n")
        self.index()
        rows = self.metrics()
        self.assertEqual([r["ts"] for r in rows[:-1]], list(range(4000 - 1024, 4000)))
        self.assertEqual(rows[-1]["op"], "index")

    def test_unwritable_state_does_not_break_search(self):
        """If the metrics file cannot be written the command still succeeds."""
        blocker = os.path.join(self.tmp, "afile")
        open(blocker, "w").close()
        env = dict(self.env, CLAUDE_MASTER_DIR=os.path.join(blocker, "sub"))
        out, err = self.run_cs("index", env=env)
        self.assertIn("indexed", out)


class QueryRefresh(Base):
    """Query commands refresh a stale index; the never-built case."""

    def test_unbuilt_db_gives_no_definition(self):
        """Without a prior `index` a query is harmless and does not build the index."""
        out, _ = self.run_cs("def", "Animal")
        self.assertIn("no definition", out)
        self.assertEqual(self.db().execute("select count(*) from files").fetchone()[0], 0)

    def test_stats_do_not_refresh(self):
        """stats never triggers an index."""
        self.index()
        c = self.db()
        c.execute("insert or replace into meta values('last_index','1')")
        c.commit()
        c.close()
        self.write("src/com/x/Pet.java", PET + "\n")
        self.run_cs("stats")
        self.assertEqual(self.db().execute("select v from meta where k='last_index'").fetchone()[0], "1")

    def test_missing_root_skips_refresh(self):
        """A recorded root that no longer exists skips the refresh and the query still answers."""
        self.index()
        c = self.db()
        c.execute("insert or replace into meta values('last_index','1')")
        c.execute("insert or replace into meta values('root','%s')" % os.path.join(self.tmp, "gone"))
        c.commit()
        c.close()
        self.assertIn("Animal", self.run_cs("def", "Animal")[0])

    def test_corrupt_db_reports_error(self):
        """A garbage index file makes the command fail with a message (non-zero exit), not hang."""
        self.index()
        with open(os.path.join(self.rag, "code.sqlite"), "wb") as f:
            f.write(b"this is not a database" * 100)
        for ext in ("-wal", "-shm"):
            if os.path.exists(os.path.join(self.rag, "code.sqlite" + ext)):
                os.remove(os.path.join(self.rag, "code.sqlite" + ext))
        r = subprocess.run([sys.executable, "-I", SCRIPT, "def", "Animal", "--no-index"], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("database", r.stderr.lower())


load_tests = tkit.load_shard


if __name__ == "__main__":
    sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""doc-search.py regression suite: index lifecycle, section parsing and chunking, q ranking, section/toc lookup, configuration, metrics.

Every test builds a tiny docs project in a temp dir with its own state/index folders and runs the CLI entry point.
Usage: test-kit-doc-search.py [KIT_ROOT] (default: the repository root above this file).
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
SCRIPT = tkit.kit_path("doc-search", folder=KIT)
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SESSION_MASTER_HELPER_LLM")

GUIDE = """# Guide

Intro paragraph about the guide.

## Install

Run the installer with the flag --frobnicate to set things up.

### Install on Windows

Windows needs the registry quokka tweak.

## Usage

Use the tool daily.

```
# not a heading inside code
still code
```

## Troubleshooting

If it breaks, restart the daemon.
"""
README = "# Readme\n\nTop level readme text with the word zebrafish.\n"
AGENTS = "# Agents\n\nAgent rules live here.\n"


class Base(unittest.TestCase):
    """Fixture project plus a runner for the script."""

    def setUp(self):
        """Create the project with a few markdown files, empty state/rag folders and the environment."""
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitdocsearch-"))
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, ".claude"))
        self.write("docs/guide.md", GUIDE)
        self.write("docs/deep/more.md", "# More\n\nDeeply nested document about pelicans.\n")
        self.write("README.md", README)
        self.write("AGENTS.md", AGENTS)
        self.write("docs/agent-status/job.md", "# Job\n\nstatus noise marmot\n")
        self.write("docs/open-questions.md", "# Questions\n\nopen noise marmot\n")
        self.write("docs/notes.txt", "not markdown narwhal\n")
        self.state = os.path.join(self.tmp, "state")
        self.rag = os.path.join(self.tmp, "rag")
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.rag, MASTER_NO_STATS="1")

    def tearDown(self):
        """Remove the temp project."""
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_config(self, doc_search):
        """Write the project configuration with the given doc_search object."""
        with open(os.path.join(self.proj, ".claude", "session-master-config.json"), "w", encoding="utf-8") as f:
            json.dump({"doc_search": doc_search}, f)

    def write(self, rel, text, data=None):
        """Write TEXT (or the bytes DATA) to REL under the project; the mtime always advances by 5 s."""
        p = os.path.join(self.proj, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        old = os.path.getmtime(p) if os.path.exists(p) else 0
        with open(p, "wb") as f:
            f.write(data if data is not None else text.encode("utf-8"))
        t = old + 5 if old else 1000000
        os.utime(p, (t, t))

    def run_ds(self, *args, rc=0, env=None, cwd=None):
        """Run doc-search.py; assert the exit code RC; return (stdout, stderr)."""
        run = subprocess.run if rc else fixture_cli.run
        r = run([sys.executable, "-I", SCRIPT] + list(args), cwd=cwd or self.proj, env=env or self.env, capture_output=True, timeout=300)
        out, err = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n"), r.stderr.decode("utf-8", "replace")
        self.assertIn(r.returncode, rc if isinstance(rc, tuple) else (rc,), "args %s\n%s\n%s" % (args, out, err))
        return out, err

    def index(self, *extra):
        """Run `index` and return its output line."""
        return self.run_ds("index", *extra)[0]

    def q(self, *args):
        """Run a query command without the automatic refresh; return stdout."""
        return self.run_ds(*(list(args) + ["--no-index"]), rc=(0, 1))[0]  # exit 1 = nothing found; see test_exit_code_no_match

    def db(self):
        """Open the index database for assertions."""
        return sqlite3.connect(os.path.join(self.rag, "docs.sqlite"))

    def age_index(self):
        """Mark the last index as ancient so the next query refreshes."""
        c = self.db()
        c.execute("insert or replace into meta values('last_index','1')")
        c.commit()
        c.close()

    def metrics(self):
        """Return the recorded sqlite-metrics rows."""
        p = os.path.join(self.state, "sqlite-metrics.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]


class IndexLifecycle(Base):
    """index: default globs and exclusions, incremental, delete, touch, roots."""

    def test_default_globs_and_exclusions(self):
        """AGENTS.md, README.md and docs/**/*.md are indexed; docs/agent-status/, the questions file and non-markdown are not."""
        out = self.index()
        self.assertIn("indexed 4/4 files changed", out)
        self.assertIn("no match", self.q("q", "marmot"))
        self.assertIn("no match", self.q("q", "narwhal"))
        self.assertIn("pelicans", self.q("q", "pelicans"))
        self.assertIn("indexed 0/4", self.index())
        self.assertRegex(self.run_ds("stats")[0], r" 4 files \d+ chunks")

    def test_incremental_add_change_delete(self):
        """A new doc is found, an edited doc replaces its text (old words gone from the FTS), a deleted doc disappears."""
        self.index()
        self.write("docs/new.md", "# Fresh\n\nAxolotl facts here.\n")
        self.assertIn("indexed 1/5", self.index())
        self.assertIn("Axolotl", self.q("q", "axolotl"))
        self.write("docs/new.md", "# Fresh\n\nCapybara facts here.\n")
        self.index()
        self.assertIn("no match", self.q("q", "axolotl"))
        self.assertIn("Capybara", self.q("q", "capybara"))
        os.remove(os.path.join(self.proj, "docs/new.md"))
        self.assertIn("indexed 0/4", self.index())
        self.assertIn("no match", self.q("q", "capybara"))
        c = self.db()
        self.assertEqual(c.execute("select count(*) from chunks where path like '%new.md'").fetchone()[0], 0)
        self.assertEqual(c.execute("select count(*) from files where path like '%new.md'").fetchone()[0], 0)
        self.assertEqual(c.execute("select count(*) from fts where fts match 'capybara'").fetchone()[0], 0)
        self.assertEqual(c.execute("select count(*) from fts").fetchone()[0], c.execute("select count(*) from chunks").fetchone()[0])

    def test_touch_reindexes_without_duplicates(self):
        """A file with only a newer mtime is re-read once and its chunks are not duplicated."""
        self.index()
        before = self.db().execute("select count(*) from chunks").fetchone()[0]
        os.utime(os.path.join(self.proj, "README.md"), (2000000, 2000000))
        self.assertIn("indexed 1/4", self.index())
        self.assertEqual(self.db().execute("select count(*) from chunks").fetchone()[0], before)

    def test_glob_option_and_remembered_globs(self):
        """--glob narrows the index without dropping other indexed files that still exist; a missing file is removed."""
        self.index()
        out = self.index("--glob", "README.md")
        self.assertIn("indexed 0/1", out)
        self.assertEqual(self.db().execute("select count(*) from files").fetchone()[0], 4)
        os.remove(os.path.join(self.proj, "AGENTS.md"))
        self.index("--glob", "README.md")
        self.assertEqual(self.db().execute("select count(*) from files").fetchone()[0], 3)
        self.assertEqual(json.loads(self.db().execute("select v from meta where k='globs'").fetchone()[0]), ["README.md"])
        self.index()
        self.assertEqual(json.loads(self.db().execute("select v from meta where k='globs'").fetchone()[0]), ["README.md"])
        self.index("--default-globs")
        self.assertIsNone(self.db().execute("select v from meta where k='globs'").fetchone())

    def test_config_globs_and_exclude(self):
        """doc_search.globs and doc_search.exclude replace the defaults."""
        self.set_config({"globs": ["docs/**/*.md"], "exclude": ["docs/deep/", "docs/agent-status/", "docs/open-questions.md"]})
        self.assertIn("indexed 1/1", self.index())
        self.assertIn("Install", self.q("toc", "guide.md"))
        self.assertIn("no match", self.q("q", "pelicans"))
        self.assertIn("no match", self.q("q", "zebrafish"))
        self.set_config({"globs": ["docs/**/*.md"], "exclude": []})
        self.index()
        self.assertIn("marmot", self.q("q", "marmot"))

    def test_foreign_root_refused_and_forced(self):
        """Indexing another root into a used index exits 2 and keeps the index; --force-root replaces it."""
        self.index()
        other = os.path.join(self.tmp, "other")
        os.makedirs(os.path.join(other, "docs"))
        with open(os.path.join(other, "docs", "x.md"), "w") as f:
            f.write("# X\n\nplatypus\n")
        out, err = self.run_ds("index", "--root", other, rc=2)
        self.assertIn("refused", err)
        self.assertIn("pelicans", self.q("q", "pelicans"))
        self.run_ds("index", "--root", other, "--force-root")
        self.assertIn("platypus", self.q("q", "platypus"))
        self.assertIn("no match", self.q("q", "pelicans"))

    def test_empty_docs_dir_and_no_docs(self):
        """No matching docs: index reports 0/0, stats shows 0, queries print clear messages with exit code 0."""
        shutil.rmtree(os.path.join(self.proj, "docs"))
        os.remove(os.path.join(self.proj, "README.md"))
        os.remove(os.path.join(self.proj, "AGENTS.md"))
        self.assertIn("indexed 0/0 files", self.index())
        self.assertIn(" 0 files 0 chunks", self.run_ds("stats")[0])
        self.assertIn("no match", self.q("q", "anything"))
        self.assertIn("no such section", self.q("section", "x.md", "Y"))
        self.assertEqual(self.q("toc", "x.md").strip(), "")

    def test_empty_and_heading_only_files(self):
        """An empty file and a file with only a heading and blank lines add no chunks and do not fail."""
        self.write("docs/empty.md", "")
        self.write("docs/blank.md", "\n\n\n")
        self.write("docs/head.md", "# Only a heading\n")
        out = self.index()
        self.assertIn("indexed 7/7", out)
        self.assertEqual(self.q("toc", "empty.md").strip(), "")
        self.assertIn("Only a heading", self.q("toc", "head.md"))

    def test_non_utf8_file(self):
        """Invalid UTF-8 bytes are replaced, not fatal."""
        self.write("docs/latin.md", "", data=b"# Latin\n\ncaf\xe9 text \xff with giraffe\n")
        self.assertIn("indexed 5/5", self.index())
        self.assertIn("giraffe", self.q("q", "giraffe"))

    def test_concurrent_query_during_index(self):
        """Queries running while a re-index writes never crash and always see the older or the newer complete text."""
        for i in range(40):
            self.write("docs/g%d.md" % i, "# G%d\n\nold%d marker\n" % (i, i))
        self.index()
        for i in range(40):
            self.write("docs/g%d.md" % i, "# G%d\n\nnew%d marker\n" % (i, i))
        connect = sqlite3.connect
        writer = self.db()
        self.addCleanup(writer.close)
        with writer, mock.patch.object(sqlite3, "connect", lambda path, **kw: connect(path, **dict(kw, timeout=0))):
            writer.execute("begin immediate")
            self.assertEqual(self.run_ds("index", rc=0), ("another index is running\n", ""))
        results = []

        def query():
            """Run repeated queries while the index is written and collect (rc, out, err)."""
            for _ in range(8):
                r = subprocess.run([sys.executable, "-I", SCRIPT, "q", "pelicans", "--no-index"], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
                results.append((r.returncode, r.stdout, r.stderr))
        t = threading.Thread(target=query)
        t.start()
        self.index()
        t.join()
        self.assertEqual(len(results), 8)
        for rc, out, err in results:
            self.assertEqual(rc, 0, err)
            self.assertIn("pelicans", out)
        self.assertIn("new39", self.q("q", "new39"))

    def test_corrupt_db_reports_error(self):
        """A garbage index file makes the command fail non-zero with a database message."""
        self.index()
        with open(os.path.join(self.rag, "docs.sqlite"), "wb") as f:
            f.write(b"this is not a database" * 100)
        for ext in ("-wal", "-shm"):
            if os.path.exists(os.path.join(self.rag, "docs.sqlite" + ext)):
                os.remove(os.path.join(self.rag, "docs.sqlite" + ext))
        r = subprocess.run([sys.executable, "-I", SCRIPT, "q", "pelicans", "--no-index"], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("database", r.stderr.lower())


class Open(Base):
    """The index connection, called directly."""

    def test_failed_open_closes_its_connection(self):
        """A failure in any statement of the open, Ctrl-C too, leaves no open handle."""
        env = {"SESSION_MASTER_DIR": self.state, "SESSION_MASTER_PROJECT_DIR": self.proj}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "path", [KIT] + sys.path):
            from smk.search import doc_search as module
            db = os.path.join(self.tmp, "open.sqlite")

            def new():
                """Open a new database: a complete one needs no table statements."""
                if os.path.exists(db):
                    os.remove(db)
                return module.connect()
            with mock.patch.object(module, "db_path", lambda: db):
                sqlite_fixture.check_open(self, new, 10)


class Sections(Base):
    """Heading structure, code fences, chunking, toc, section lookup."""

    def setUp(self):
        """Index the fixture once per test."""
        super().setUp()
        self.index()

    def test_toc(self):
        """toc lists the heading paths with line ranges and sizes, a `#` inside a code fence is not a heading."""
        out = self.q("toc", "guide.md")
        for h in ("Guide", "Guide > Install", "Guide > Install > Install on Windows", "Guide > Usage", "Guide > Troubleshooting"):
            self.assertIn("  " + h + "\n", out + "\n", h)
        self.assertNotIn("not a heading inside code", out)
        self.assertRegex(out.splitlines()[0], r"^\s+1-\d+\s+\d+B  Guide$")
        self.assertIn("still code", self.q("section", "guide.md", "Usage"))

    def test_section_exact_substring_case_and_missing(self):
        """section matches a heading substring case-insensitively, prints its [file:lines] header, and reports a missing heading."""
        out = self.q("section", "guide.md", "troubleshooting")
        self.assertIn("## Guide > Troubleshooting  [docs/guide.md:", out)
        self.assertIn("restart the daemon", out)
        out = self.q("section", "guide.md", "Install")
        self.assertIn("## Guide > Install  [", out, "first matching heading wins")
        self.assertIn("frobnicate", out)
        self.assertIn("no such section", self.q("section", "guide.md", "Nonexistent"))
        self.assertIn("no such section", self.q("section", "nofile.md", "Install"))

    def test_section_file_suffix_match(self):
        """The FILE argument is a path suffix (`guide.md`, `docs/guide.md`); a different file with another name does not match."""
        self.assertIn("frobnicate", self.q("section", "docs/guide.md", "Install"))
        self.assertIn("pelicans", self.q("section", "deep/more.md", "More"))
        self.assertIn("no such section", self.q("section", "uide.mdx", "Install"))

    def test_section_exact_heading_beats_substring(self):
        """An exact section path ("Guide > Install") wins over the substring match ("Install" also matches "Install on Windows")."""
        out = self.q("section", "guide.md", "Guide > Install")
        self.assertIn("frobnicate", out)
        self.assertNotIn("quokka", out)
        self.assertIn("quokka", self.q("section", "guide.md", "Guide > Install > Install on Windows"))

    def test_section_file_exact_path_not_suffix(self):
        """FILE matches the whole path or a path suffix after a "/", never a file name that merely ends with it."""
        self.write("docs/xguide.md", "# Xguide\n\n## Install\n\nwrong file marker\n")
        self.index()
        out = self.q("section", "guide.md", "Install")
        self.assertIn("frobnicate", out)
        self.assertNotIn("wrong file marker", out)
        self.assertEqual(self.q("toc", "guide.md").count("Install"), 3)  # Install, Install on Windows, and its path
        self.assertNotIn("Xguide", self.q("toc", "guide.md"))

    def test_exit_code_no_match(self):
        """q, section and toc exit 1 when nothing is found and 0 when something is."""
        self.run_ds("q", "zzznomatchzzz", "--no-index", rc=1)
        self.run_ds("section", "guide.md", "Nonexistent", "--no-index", rc=1)
        self.run_ds("toc", "nofile.md", "--no-index", rc=1)
        self.run_ds("q", "frobnicate", "--no-index", rc=0)
        self.run_ds("section", "guide.md", "Usage", "--no-index", rc=0)
        self.run_ds("toc", "guide.md", "--no-index", rc=0)

    def test_section_cap(self):
        """--cap cuts a long section and points to the `section` command."""
        self.write("docs/long.md", "# Long\n\n" + "\n".join("line number %d of the long section" % i for i in range(300)) + "\n")
        self.index()
        out = self.q("section", "long.md", "Long", "--cap", "300")
        self.assertIn("[...cut", out)
        self.assertLess(len(out), 600)
        out = self.q("section", "long.md", "Long", "--cap", "100000")
        self.assertNotIn("[...cut", out)
        self.assertIn("line number 299", out)

    def test_chunking_long_section(self):
        """A section over 1.4 x CHUNK bytes is split into several chunks with contiguous line ranges covering all lines."""
        body = "\n".join(("paragraph line %d with some filler words to make it longer" % i) + ("\n" if i % 10 == 9 else "") for i in range(200))
        self.write("docs/big.md", "# Big\n\n" + body + "\n")
        self.index()
        c = self.db()
        rows = c.execute("select l1, l2, length(text) from chunks where path='docs/big.md' order by l1").fetchall()
        self.assertGreater(len(rows), 2)
        for (a1, a2, _), (b1, b2, _) in zip(rows, rows[1:]):
            self.assertEqual(b1, a2 + 1, "contiguous ranges")
        self.assertLess(max(r[2] for r in rows), 1500 * 1.4 + 200)
        full = self.q("section", "big.md", "Big", "--cap", "100000")
        self.assertIn("paragraph line 0 ", full)
        self.assertIn("paragraph line 199 ", full)
        self.assertEqual(self.q("toc", "big.md").count("Big"), 1, "toc merges the chunks of one heading")

    def test_text_before_first_heading_uses_file_name(self):
        """Text before the first heading is stored under the file name as heading."""
        self.write("docs/pre.md", "preamble words ostrich\n\n# Later\n\nbody\n")
        self.index()
        self.assertIn("## pre.md  [docs/pre.md:1-", self.q("q", "ostrich"))

    def test_heading_levels_reset(self):
        """A heading of a shallower level pops deeper ones from the heading path."""
        self.write("docs/lvl.md", "# A\n\n## B\n\n### C\n\ncc\n\n## D\n\ndd\n\n# E\n\nee\n")
        self.index()
        out = self.q("toc", "lvl.md")
        self.assertIn("A > B > C", out)
        self.assertIn("  A > D\n", out)
        self.assertIn("  E\n", out)

    def test_crlf_file(self):
        """CRLF files are parsed into headings (the heading regex ignores the trailing carriage return)."""
        self.write("docs/crlf.md", "", data=b"# Windows\r\n\r\nbody text wombat\r\n\r\n## Sub\r\n\r\nmore\r\n")
        self.index()
        out = self.q("toc", "crlf.md")
        self.assertIn("Windows > Sub", out)


class Query(Base):
    """q ranking, terms, caps, non-ASCII."""

    def setUp(self):
        """Index the fixture once per test."""
        super().setUp()
        self.index()

    def test_q_finds_section_with_location(self):
        """q prints `## heading [file:l1-l2]` and the text."""
        out = self.q("q", "frobnicate installer")
        self.assertRegex(out, r"## Guide > Install  \[docs/guide\.md:\d+-\d+\]")
        self.assertIn("--frobnicate", out)

    def test_q_ranking_heading_beats_body(self):
        """A heading match outranks a body-only match (bm25 weight 6 vs 1)."""
        self.write("docs/rank.md", "# Other\n\nthis mentions gryphon once in the body\n\n# Gryphon\n\nsome unrelated words here\n")
        self.index()
        out = self.q("q", "gryphon", "-k", "5")
        self.assertLess(out.index("## Gryphon"), out.index("## Other"))

    def test_q_k_limit_and_cap(self):
        """-k limits the sections; --cap cuts each text and keeps the window around the query words."""
        for i in range(6):
            self.write("docs/k%d.md" % i, "# K%d\n\nsharedword number %d\n" % (i, i))
        self.index()
        out = self.q("q", "sharedword", "-k", "2")
        self.assertEqual(out.count("## K"), 2)
        self.assertEqual(self.q("q", "sharedword", "-k", "20").count("## K"), 6)
        long = "\n".join("filler line %d" % i for i in range(100)) + "\nneedle in haystack here\n" + "\n".join("tail line %d" % i for i in range(100))
        self.write("docs/cap.md", "# Cap\n\n" + long + "\n")
        self.index()
        out = self.q("q", "needle", "--cap", "200")
        self.assertIn("needle in haystack", out)
        self.assertIn("[...", out)
        self.assertLess(len(out), 500)

    def test_q_stopwords_and_punctuation(self):
        """Stop-word-only queries print `no match`; punctuation, quotes and FTS operators in the question do not raise."""
        self.assertIn("no match", self.q("q", "the of and"))
        for text in ('"unclosed', "AND OR NOT", "foo*", "a-b_c.d", "(((", "pelicans'; drop table chunks; --", "NEAR(", ":", "\\"):
            r = subprocess.run([sys.executable, "-I", SCRIPT, "q", "--no-index", "--", text], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
            self.assertIn(r.returncode, (0, 1), "%r -> %s" % (text, r.stderr))  # 1 = no match, never a crash
        self.assertIn("pelicans", self.q("q", "pelicans'; drop table chunks; --"))
        self.assertGreater(self.db().execute("select count(*) from chunks").fetchone()[0], 0)

    def test_q_hyphen_and_underscore_split(self):
        """Words with `-`, `_` or `.` are searched by their parts, case-insensitively."""
        self.write("docs/ids.md", "# Ids\n\nthe setting max_retry_count controls retries\n")
        self.index()
        self.assertIn("max_retry_count", self.q("q", "retry"))
        self.assertIn("max_retry_count", self.q("q", "Max-Retry-Count"))

    def test_non_ascii_text(self):
        """Non-ASCII headings and body text are indexed, found by their words, and printed as UTF-8."""
        self.write("docs/uni.md", "# Überblick – Grüße\n\nZürich liegt in der Schweiz. 日本語のテキスト \U0001f600 café.\n")
        self.index()
        out = self.q("q", "Zürich")
        self.assertIn("Überblick", out)
        self.assertIn("日本語", out)
        self.assertIn("\U0001f600", out)
        self.assertIn("Zürich", self.q("section", "uni.md", "Überblick"))
        self.assertIn("café", self.q("q", "café"))

    def test_porter_stemming(self):
        """Plural and verb forms match (porter tokenizer)."""
        self.assertIn("pelicans", self.q("q", "pelican"))

    def test_fenced_code_hash_is_text(self):
        """A `#` line inside a fenced block stays in the section text and is searchable."""
        self.assertIn("not a heading inside code", self.q("q", "heading inside code"))

    def test_bad_arguments(self):
        """Missing arguments and unknown subcommands exit with 2 and no traceback."""
        for args in (["bogus"], ["q"], ["section", "a.md"], ["toc"], []):
            out, err = self.run_ds(*args, rc=2)
            self.assertNotIn("Traceback", err, args)


class Refresh(Base):
    """Automatic refresh before queries."""

    def test_stale_index_refreshes_and_fresh_does_not(self):
        """A query after 60 s re-indexes quietly; a fresh index is left alone; stats never refreshes."""
        self.index()
        self.write("README.md", "# Readme\n\nnow about wallabies\n")
        self.assertIn("no match", self.run_ds("q", "wallabies", rc=1)[0])
        self.run_ds("stats")
        self.age_index()
        out, err = self.run_ds("q", "wallabies")
        self.assertIn("wallabies", out)
        self.assertNotIn("indexed", out + err)
        self.age_index()
        self.write("README.md", "# Readme\n\nnow about dingoes\n")
        self.run_ds("stats")
        self.assertEqual(self.db().execute("select v from meta where k='last_index'").fetchone()[0], "1")

    def test_missing_root_skips_refresh(self):
        """A recorded root that vanished skips the refresh and the query still answers from the old index."""
        self.index()
        c = self.db()
        c.execute("insert or replace into meta values('last_index','1')")
        c.execute("insert or replace into meta values('root', ?)", (os.path.join(self.tmp, "gone"),))
        c.commit()
        c.close()
        self.assertIn("pelicans", self.run_ds("q", "pelicans")[0])

    def test_unbuilt_db_stays_unbuilt(self):
        """A query on a never-built index prints no match and does not build it."""
        self.assertIn("no match", self.run_ds("q", "pelicans", rc=1)[0])
        self.assertEqual(self.db().execute("select count(*) from files").fetchone()[0], 0)


class Metrics(Base):
    """sqlite-metrics.jsonl rows."""

    def test_rows_no_text_counts_and_via(self):
        """One row per command with tool/op/ms/ok/result_count; no query or document text; via from the environment, cut to 16 chars."""
        self.index()
        self.run_ds("q", "pelicans", "--no-index")
        self.run_ds("q", "zzzznothing", "--no-index", rc=1)
        self.run_ds("section", "guide.md", "Usage", "--no-index")
        self.run_ds("toc", "guide.md", "--no-index")
        self.run_ds("q", "pelicans", "--no-index", env=dict(self.env, SESSION_MASTER_SEARCH_VIA="y" * 30))
        with open(os.path.join(self.state, "sqlite-metrics.jsonl"), encoding="utf-8") as f:
            raw = f.read()
        for word in ("pelicans", "zzzznothing", "frobnicate", "daemon"):
            self.assertNotIn(word, raw)
        rows = self.metrics()
        self.assertEqual([r["op"] for r in rows], ["index", "q", "q", "section", "toc", "q"])
        for r in rows:
            self.assertEqual((r["tool"], r["db"], r["ok"]), ("doc-search", "docs.sqlite", True))
        self.assertEqual(rows[1]["result_count"], 1)
        self.assertEqual(rows[2]["result_count"], 0)
        self.assertGreater(rows[4]["result_count"], 3)
        self.assertEqual(rows[-1]["via"], "y" * 16)
        self.assertNotIn("via", rows[1])
        self.assertEqual(rows[0]["index"], {"reused": 0, "changed": 4, "removed": 0})

    def test_refresh_row_has_index_counts(self):
        """A query that refreshes the index carries the index counts."""
        self.index()
        self.age_index()
        self.write("README.md", README + "\nmore\n")
        self.run_ds("q", "pelicans")
        row = self.metrics()[-1]
        self.assertEqual(row["index"], {"reused": 3, "changed": 1, "removed": 0})

    def test_metrics_rotation(self):
        """The latest 1,024 reads survive rotation and an index-only event."""
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "sqlite-metrics.jsonl"), "w") as f:
            for i in range(4000):
                f.write(json.dumps({"ts": i, "db": "docs.sqlite", "tool": "doc-search", "op": "q", "ms": 1, "ok": True, "result_count": 1}) + "\n")
        self.index()
        rows = self.metrics()
        self.assertEqual([r["ts"] for r in rows[:-1]], list(range(4000 - 1024, 4000)))
        self.assertEqual(rows[-1]["op"], "index")

    def test_unwritable_state_does_not_break_search(self):
        """If the metrics file cannot be written the command still succeeds."""
        blocker = os.path.join(self.tmp, "afile")
        open(blocker, "w").close()
        env = dict(self.env, CLAUDE_MASTER_DIR=os.path.join(blocker, "sub"))
        self.assertIn("indexed", self.run_ds("index", env=env)[0])

    def test_failed_command_not_ok(self):
        """A command that raises records ok=false."""
        self.index()
        self.run_ds("section", "guide.md", "x", "--cap", "notanumber", rc=2)
        c = self.db()
        c.execute("alter table chunks rename column text to txt")
        c.commit()
        c.close()
        self.run_ds("toc", "guide.md", "--no-index", rc=1)
        row = self.metrics()[-1]
        self.assertEqual((row["op"], row["ok"]), ("toc", False))


class StateDir(Base):
    """Index location rules."""

    def test_config_db(self):
        """A custom file relative to the project wins over the default index directory."""
        self.set_config({"db": "private/search/manual.db"})
        self.run_ds("index", cwd=os.path.join(self.proj, "docs"))
        self.assertTrue(os.path.isfile(os.path.join(self.proj, "private", "search", "manual.db")))
        self.assertFalse(os.path.exists(os.path.join(self.rag, "docs.sqlite")))
        self.assertEqual(self.metrics()[0]["db"], "rag/doc/manual.db")
        self.assertIn("guide.md", self.q("q", "quokka"))

    def test_state_dir_rag_default(self):
        """Without CLAUDE_RAG_DIR the index lives in .smk/db of the project, not in the state folder."""
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_RAG_DIR"}
        self.run_ds("index", env=env)
        self.assertTrue(os.path.exists(os.path.join(self.proj, ".smk", "db", "docs.sqlite")))
        self.assertFalse(os.path.exists(os.path.join(self.state, "rag", "docs.sqlite")))

    def test_config_state_dir(self):
        """The configuration key `state_dir` (relative to the project) holds the index when .smk/db cannot be used."""
        with open(os.path.join(self.proj, ".smk"), "w") as f:
            f.write("a file, not a folder")
        with open(os.path.join(self.proj, ".claude", "session-master-config.json"), "w") as f:
            json.dump({"state_dir": "mystate"}, f)
        env = {k: v for k, v in self.env.items() if k not in ("CLAUDE_RAG_DIR", "CLAUDE_MASTER_DIR")}
        self.run_ds("index", env=env)
        self.assertTrue(os.path.exists(os.path.join(self.proj, "mystate", "rag", "docs.sqlite")))

    def test_project_found_from_subfolder(self):
        """Without the project env var the nearest folder with .claude above the cwd is the project."""
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_PROJECT_DIR"}
        out, _ = self.run_ds("index", env=env, cwd=os.path.join(self.proj, "docs", "deep"))
        self.assertIn("indexed 4/4", out)

    def test_worktree_uses_main_index_root(self):
        """A `.git` file pointing into <main>/.git/worktrees/<n> makes the main checkout the project."""
        wt = os.path.join(self.tmp, "wt")
        os.makedirs(wt)
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: %s\n" % os.path.join(self.proj, ".git", "worktrees", "wt"))
        env = dict(self.env, CLAUDE_PROJECT_DIR=wt)
        out, _ = self.run_ds("index", env=env, cwd=wt)
        self.assertIn("indexed 4/4", out)


load_tests = tkit.load_shard


if __name__ == "__main__":
    sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
    unittest.main(verbosity=2)

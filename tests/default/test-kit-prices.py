"""Model prices, 1-hour cache writes and the line numbers of the search catalogue, on made-up inputs."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk import readers  # noqa: E402
D = tkit.load_path("dashboard", Path(tkit.kit_path("dashboard", root=Path(__file__).resolve().parents[2])))
M, DM = D.M, D._metrics
P = D.P
from smk.search import catalog, data_index  # noqa: E402
from smk.usage import session_stats  # noqa: E402

MODEL = "claude-opus-5-6"
# request: input 1000, cache read 100000, cache writes 30000 of which 20000 for one hour, output 500
USAGE = {"input_tokens": 1000, "cache_read_input_tokens": 100000, "cache_creation_input_tokens": 30000, "output_tokens": 500,
         "cache_creation": {"ephemeral_5m_input_tokens": 10000, "ephemeral_1h_input_tokens": 20000}}
# (1000 * 4 + 100000 * 0.2 + 10000 * 5 + 20000 * 8 + 500 * 20) / 1e6
USD = 0.244


def stamp(seconds):
    """Render an epoch in UTC."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def transcript(folder, *usages):
    """Write a made-up Claude transcript with one assistant record per usage."""
    path = os.path.join(folder, "s.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        for i, usage in enumerate(usages):
            f.write(json.dumps({"type": "assistant", "timestamp": stamp(time.time() - 60),
                                "message": {"id": "m%d" % i, "model": MODEL, "usage": usage, "content": []}}) + "\n")
    return path


class Prices(unittest.TestCase):
    """The built-in rows."""

    def test_rows(self):
        """Each known Claude model name has its built-in rates."""
        for model, rates in (("claude-opus-5-6", (4, .2, 5, 20)), ("claude-sonnet-5-6", (2, .1, 2.5, 10)),
                             ("claude-haiku-5-5", (.1, .01, .125, .5)), ("claude-opus-4-0", (15, 1.5, 18.75, 75)),
                             ("claude-opus-4-1-20250805", (15, 1.5, 18.75, 75)), ("claude-sonnet-4-0", (3, .3, 3.75, 15)),
                             ("claude-sonnet-4-5-20250929", (3, .3, 3.75, 15)), ("claude-sonnet-4-6", (3, .3, 3.75, 15)),
                             ("claude-opus-4-20250514", (15, 1.5, 18.75, 75)), ("opus", (4, .2, 5, 20))):
            self.assertEqual(P.model_rates(model), rates, model)

    def test_unknown_version_has_no_price(self):
        """An unknown model version has no price unless the config names its family."""
        for model in ("claude-opus-5-7", "claude-opus-4-9", "claude-opus-6", "claude-sonnet-5-12", "claude-haiku-6"):
            self.assertIsNone(P.model_rates(model), model)
        self.assertEqual(P.model_rates("gpt-6-2"), P.model_rates("gpt-6"))
        self.assertEqual(P.model_rates("claude-opus-5-7", {"opus": [1, 2, 3, 4]}), (1, 2, 3, 4))

    def test_hour_writes(self):
        """Writes kept for 1 hour cost more than 5-minute ones, at built-in and configured rates."""
        row = dict(model=MODEL, input=1000, cache_read=100000, cache_creation=30000, cache_creation_1h=20000, output=500)
        self.assertAlmostEqual(P.estimate_usd(row), USD)
        self.assertAlmostEqual(P.estimate_usd(dict(row, model="claude-sonnet-5-6")),
                               (2000 + 10000 + 25000 + 80000 + 5000) / 1e6)
        # a configured row prices a 1-hour write at the built-in factor (2) over its input price: here its cache_creation price
        self.assertAlmostEqual(P.estimate_usd(row, {"opus": [1, 0, 2, 0]}), (1000 + 60000) / 1e6)
        self.assertEqual(P.write_1h_extra("unknown"), 0.0)
        self.assertEqual(P.write_1h_extra(None), 0.0)
        self.assertEqual(P.write_1h_extra("gpt-6"), 0.0)
        self.assertEqual(P.write_1h_extra("CLAUDE-OPUS-5-6"), 3.0)


class Transcripts(unittest.TestCase):
    """Both kinds of cache writes from a transcript to the figures."""

    def setUp(self):
        """Make a temporary folder and start with an empty hourly cache."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        cache = patch.dict(sys.modules[DM._load_usage_rows.__module__]._HOURLY_CACHE, clear=True)
        cache.start()
        self.addCleanup(cache.stop)

    def test_stats_row(self):
        """A transcript row counts 1-hour writes only when the usage reports some."""
        path = transcript(self.folder, USAGE)
        row = session_stats.analyse(path, "session")
        self.assertEqual((row["cache_creation"], row["cache_creation_1h"]), (30000, 20000))
        self.assertAlmostEqual(P.estimate_usd(row), USD)
        plain = dict(USAGE, cache_creation={"ephemeral_5m_input_tokens": 30000, "ephemeral_1h_input_tokens": 0})
        self.assertNotIn("cache_creation_1h", session_stats.analyse(transcript(self.folder, plain), "session"))
        events = [e for e in P.parse_transcript("claude", transcript(self.folder, plain)) if e["kind"] == "request"]
        self.assertNotIn("cache_creation_1h", events[0])
        short = dict(USAGE, cache_creation={"ephemeral_5m_input_tokens": 30000})
        self.assertNotIn("cache_creation_1h", session_stats.analyse(transcript(self.folder, short), "session"))
        self.assertEqual(DM._claude_usage_rows(transcript(tempfile.mkdtemp(dir=self.folder), short), "claude")[0][6], 0)

    def test_usage_rows(self):
        """The usage rows of the dashboard carry the 1-hour write tokens."""
        path = transcript(self.folder, USAGE, {k: v for k, v in USAGE.items() if k != "cache_creation"})
        rows = DM._claude_usage_rows(path, "claude")
        self.assertEqual(sorted(r[6] for r in rows), [0, 20000])

    def test_dashboard_window(self):
        """The 24-hour window of the dashboard includes the price of 1-hour writes."""
        path = transcript(self.folder, USAGE)
        sessions = [{"provider": "claude", "sid": "s", "files": [(path, "session")]}]
        windows = {}
        with patch.object(D.P, "discover_sessions", return_value=sessions), patch.object(M, "PROJECTS", None), \
             patch.object(M, "read_procs", return_value=[]), patch.object(DM, "_load_usage_rows"), \
             patch.object(DM, "_save_usage_rows"):
            DM._collect_hourly_tokens_24h([], usage_events=(), request_windows=windows)
        self.assertEqual([os.path.abspath(path)], list(windows), windows)
        self.assertAlmostEqual(windows[os.path.abspath(path)]["_request_windows"]["24h"]["est_usd"], USD)

    def test_dashboard_window_config_row(self):
        """A config row's 1-hour write price, in the window figure too."""
        path = transcript(self.folder, USAGE)
        sessions = [{"provider": "claude", "sid": "s", "files": [(path, "session")]}]
        windows, pricing = {}, {"claude": [3, .2, 5, 20]}
        with patch.object(D.P, "discover_sessions", return_value=sessions), patch.object(M, "PROJECTS", None), \
             patch.object(M, "read_procs", return_value=[]), patch.object(DM, "_load_usage_rows"), \
             patch.object(DM, "_save_usage_rows"), patch.dict(M.CONFIG, {"pricing": pricing}):
            DM._collect_hourly_tokens_24h([], usage_events=(), request_windows=windows)
        usd = P.estimate_usd(session_stats.analyse(path, "session"), pricing)
        self.assertLess(usd, USD)
        self.assertAlmostEqual(windows[os.path.abspath(path)]["_request_windows"]["24h"]["est_usd"], usd)

    def test_dashboard_window_without_price(self):
        """The 24-hour window names a model that has no price."""
        path = transcript(self.folder, USAGE)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("claude-opus-5-6", text)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace("claude-opus-5-6", "claude-opus-5-7"))
        sessions = [{"provider": "claude", "sid": "s", "files": [(path, "session")]}]
        windows = {}
        with patch.object(D.P, "discover_sessions", return_value=sessions), patch.object(M, "PROJECTS", None), \
             patch.object(M, "read_procs", return_value=[]), patch.object(DM, "_load_usage_rows"), \
             patch.object(DM, "_save_usage_rows"):
            DM._collect_hourly_tokens_24h([], usage_events=(), request_windows=windows)
        self.assertEqual(windows[os.path.abspath(path)]["_request_windows"]["24h"]["unpriced"], ["claude-opus-5-7"])

    def test_saved_rows(self):
        """Rows saved without the price extra are read again; saved rows with it are kept."""
        module = sys.modules[DM._load_usage_rows.__module__]
        cache = os.path.join(self.folder, "rows.json")
        for version, row, kept in ((3, [1, 2, 3, 4, 5, "m", 6], False), (4, [1, 2, 3, 4, 5, "m", 6, None], True),
                                  (4, [1, 2, 3, 4, 5, "m", 6], False)):
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"version": version, "files": {"/x": [1, 2, {"id": row}]}}, f)
            with patch.object(module, "_usage_rows_path", return_value=cache), patch.dict(module._USAGE_ROWS_CACHE, clear=True), \
                 patch.dict(module._USAGE_DISK, path=None):
                module._load_usage_rows()
                self.assertEqual("/x" in module._USAGE_ROWS_CACHE, kept, version)


class Unpriced(unittest.TestCase):
    """Which ids have a price, and how a sum says that one is missing."""

    def test_dotted_and_claude_3(self):
        """Dotted version names are priced like dashed ones, and unlisted old models have no price."""
        for model, same in (("claude-opus-5.6", "claude-opus-5-6"), ("claude-sonnet-5.6", "claude-sonnet-5-6"),
                            ("claude-fable-5.2", "claude-fable-5-2"), ("claude-opus-4.5", "claude-opus-4-5")):
            self.assertEqual(P.model_rates(model), P.model_rates(same), model)
        for model in ("claude-opus-5.7", "claude-3-opus-20240229", "claude-3-haiku-20240307", "claude-3-sonnet-20240229"):
            self.assertIsNone(P.model_rates(model), model)
        self.assertEqual(P.model_rates("claude-3-5-haiku-20241022"), (.8, .08, 1, 4))
        self.assertEqual(P.model_rates("claude-opus-5-6-thinking-8k"), (4, .2, 5, 20))
        self.assertEqual(P.write_1h_extra("claude-opus-5.6"), 3.0)

    def test_equal_config_row_is_a_config_row(self):
        """A config row equal to the built-in one is still priced as a config row."""
        row = dict(model=MODEL, cache_creation=1000000, cache_creation_1h=1000000)
        for key in ("opus", "opus-5-6"):
            self.assertAlmostEqual(P.estimate_usd(row, {key: [3, .2, 5, 20]}), 6.0)
        self.assertAlmostEqual(P.estimate_usd(row, {"other": [4, .2, 5, 20]}), 8.0)

    def test_unpriced(self):
        """Only rows with tokens of a paid model without a price are listed as unpriced."""
        for key in ("input", "cache_read", "cache_creation", "output", "fresh", "total_in"):
            self.assertEqual(P.unpriced({"model": "claude-opus-5-7", key: 1}), ["claude-opus-5-7"], key)
        for row in ({"model": "claude-opus-5-7"}, {"input": 1}, {"model": "?", "input": 1}, {"model": "<synthetic>", "input": 1},
                    {"model": MODEL, "input": 1}, {"model": "x/y:free", "input": 1}, {"model": "opencode/a-free", "input": 1},
                    {"model": "llama3:8b", "input": 1}, {"model": "mine", "provider": "ollama", "input": 1}):
            self.assertEqual(P.unpriced(row), [], row)
        self.assertEqual(P.unpriced({"model": "claude-opus-5-7", "input": 1}, {"opus": [0, 0, 0, 0]}), [])

    def test_local_model_known_by_its_id(self):
        """A local model is recognized by its id and needs no price."""
        self.assertEqual(P.unpriced({"model": "mistral:7b", "input": 1}), [])

    def test_dotted_other_families_keep_their_row(self):
        """A dotted name of another family keeps its own price row."""
        self.assertIsNotNone(P.model_rates("gpt-6.3-astra"))
        self.assertNotEqual(P.model_rates("gpt-6.3-astra"), P.model_rates("gpt-unknown"))

    def test_text_and_marks(self):
        """Money text names the unpriced models, and marks are merged without repeats."""
        self.assertEqual(P.usd_text(1234.5), "$1,234.50")
        self.assertEqual(P.usd_text(0), "$0.00")
        self.assertEqual(P.usd_text(1.2, ["b", "a", "b"]), "$1.20 + no price: a, b")
        self.assertEqual(P.usd_text(0.001, ["a"]), "no price: a")
        target = {}
        P.mark_unpriced(target, [])
        self.assertEqual(target, {})
        P.mark_unpriced(target, ["b"])
        P.mark_unpriced(target, ["a", "b"])
        self.assertEqual(target, {"unpriced": ["a", "b"]})


class CatalogLines(unittest.TestCase):
    """Line ends of the catalogue and the encoding of .properties files."""

    def test_usage_and_records(self):
        """Usage lines and records with unusual line breaks keep their numbers and text."""
        rows = list(catalog.records("usage", "docs/tools.md", "a\x0cb\u2028c\r\nsee tools/run.py", "home"))
        self.assertEqual([r[2] for r in rows], [2])
        record = json.dumps({"name": "n", "text": "one\u2028two"}, ensure_ascii=False)
        self.assertEqual(list(catalog.records("local:x", "a.jsonl", "\x0c\r\n" + record, "home")),
                         [("n", "one two", 2, "")])

    def test_latin_1_properties(self):
        """A properties file in Latin-1 is read and parsed with its characters unchanged."""
        with tempfile.TemporaryDirectory() as root:
            raw = b"name=Ren\xe9e\x0cx\r\ndash=a\x96b\n"
            Path(root, "a.properties").write_bytes(raw)
            text = data_index.read_source(os.path.realpath(root), "a.properties", 1000)
            data = readers.Registry().source("a.properties").parse(readers.Source("a.properties", text, raw)).data
        self.assertEqual([(e.line, e.text) for e in data], [(1, "Ren\xe9e\x0cx"), (2, "a\x96b")])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])

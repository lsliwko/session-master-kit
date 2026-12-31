"""Prompt cache lifetime (settings file, use, pauses, recommendation) and the price factors of single requests, on made-up inputs."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
D = tkit.load_path("dashboard", Path(tkit.kit_path("dashboard", root=ROOT)))
M, DM = D.M, D._metrics
P = D.P
from smk.dashboard import provider_limits, shared  # noqa: E402
from smk.providers.compact_advice import compact_advice  # noqa: E402
from smk.usage import cache_ttl, context_tuning, session_stats  # noqa: E402

ASSETS = ROOT / "session-master-kit" / "assets" / "v2"
PANEL_TEST = tkit.load_path("taskloop_panel_test", Path(__file__).with_name("test-kit-taskloop-panel.py"))
MODEL = "claude-sonnet-5-6"	# USD per 1M tokens: input 2, cache read 0.1, cache write 2.5 (1 hour: 4), output 10
NOW = time.time()


def stamp(seconds):
    """Render an epoch in UTC."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def usage(inp=0, read=0, written=0, out=0, **more):
    """One usage record of a transcript."""
    return dict({"input_tokens": inp, "cache_read_input_tokens": read, "cache_creation_input_tokens": written, "output_tokens": out}, **more)


def transcript(folder, records, name="s.jsonl"):
    """Write a made-up transcript: RECORDS are (epoch, usage, model) or (epoch, None, None) for a compaction."""
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        for i, (when, u, model) in enumerate(records):
            rec = {"type": "system", "subtype": "compact_boundary", "timestamp": stamp(when)} if u is None else {
                "type": "assistant", "timestamp": stamp(when), "message": {"id": "m%d" % i, "model": model, "usage": u, "content": []}}
            f.write(json.dumps(rec) + "\n")
    return path


def ledger_row(role="agent", sid="a1", pauses=(3, 2000000, 500000), written=1000000, long=0, model=MODEL, **more):
    """A session-stats row that wrote to the cache."""
    row = {"kind": "agent:job" if role == "agent" else "session", "provider": "claude", "model": model, "session": sid,
           "file": sid + ".jsonl", "start": stamp(NOW - 3600)[:16], "duration_s": 60, "cache_creation": written}
    if long:
        row["cache_creation_1h"] = long
    if pauses is not None:
        row["cache_pauses"] = list(pauses)
    row.update(more)
    return row


class Folder(unittest.TestCase):
    """A temporary project with its own state folder."""

    def setUp(self):
        """Make a temporary project folder with a state folder and the path of its Claude settings file."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        self.state = os.path.join(self.folder, "state")
        os.makedirs(os.path.join(self.folder, ".claude"))
        os.makedirs(self.state)
        self.settings = os.path.join(self.folder, ".claude", "settings.local.json")

    def write(self, path, doc):
        """Write a document to a file as JSON."""
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def read(self, path):
        """Return the parsed JSON of a file."""
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def choose(self, **keys):
        """Save the given keys as the Claude provider rule in the general settings."""
        self.write(os.path.join(self.state, "general-settings.json"), {"provider_rules": {"claude": keys}})


class Host(Folder):
    """What is written into the settings file and when."""

    def write_host(self, config, **kw):
        """Write the cache lifetime keys of a config into the host settings and return the changes."""
        return cache_ttl.write_host(P, self.state, config, self.folder, "claude", context_tuning.compact_config, **kw)

    def test_unset_leaves_the_keys(self):
        """Without a configured or saved choice a held key stays as it is and a missing one gets the longest lifetime."""
        self.write(self.settings, {"subagentPromptCacheTtl": "5m", "other": 1})
        self.assertEqual(self.write_host({}), [("promptCacheTtl", None, "1h")])
        self.assertEqual(self.read(self.settings), {"subagentPromptCacheTtl": "5m", "promptCacheTtl": "1h", "other": 1})

    def test_config_value(self):
        """A configured lifetime is shown by a dry run, written once, and not written again."""
        self.write(self.settings, {"other": 1})
        config = {"subagentPromptCacheTtl": "1h", "promptCacheTtl": "1h"}	# only the sub-agents' key is a config key
        self.assertEqual(self.write_host(config, dry_run=True), [("promptCacheTtl", None, "1h"), ("subagentPromptCacheTtl", None, "1h")])
        self.assertEqual(self.read(self.settings), {"other": 1})
        self.assertEqual(self.write_host(config), [("promptCacheTtl", None, "1h"), ("subagentPromptCacheTtl", None, "1h")])
        self.assertEqual(self.read(self.settings), {"other": 1, "promptCacheTtl": "1h", "subagentPromptCacheTtl": "1h"})
        self.assertEqual(self.write_host(config), [])

    def test_saved_choice_wins(self):
        """A lifetime saved in the general settings overrides the configured one."""
        self.choose(agent_cache_ttl="5m", master_cache_ttl="1h")
        self.assertEqual(self.write_host({"subagentPromptCacheTtl": "1h"}),
                         [("promptCacheTtl", None, "1h"), ("subagentPromptCacheTtl", None, "5m")])
        self.assertEqual(self.write_host({}, roles=("master",)), [])

    def test_named_settings_file(self):
        """The keys go into the settings file the configuration names, not into the default one."""
        config = {"subagentPromptCacheTtl": "1h", "main_context": {"auto_compact": {"claude_settings": "other.json"}}}
        self.write_host(config)
        self.assertEqual(self.read(os.path.join(self.folder, "other.json")), {"promptCacheTtl": "1h", "subagentPromptCacheTtl": "1h"})
        self.assertFalse(os.path.exists(self.settings))

    def test_invalid_value_writes_nothing(self):
        """A lifetime that is not offered raises an error and no settings file is created."""
        self.choose(master_cache_ttl="1h")
        with self.assertRaisesRegex(ValueError, "subagentPromptCacheTtl must be one of 5m, 1h"):
            self.write_host({"subagentPromptCacheTtl": "2h"})
        self.assertFalse(os.path.exists(self.settings))

    def test_check(self):
        """The check accepts an offered choice and refuses wrong values, roles and providers."""
        def check(provider, choice):
            """Check one cache lifetime choice of a provider."""
            cache_ttl.check(P, self.state, {}, self.folder, provider, choice, context_tuning.compact_config)

        check("claude", {"master": "5m", "agent": None})
        for provider, choice in (("claude", {"agent": "30m"}), ("claude", {"research": "1h"}), ("gemini", {"agent": "1h"}), ("nobody", {"agent": "1h"})):
            with self.assertRaises(ValueError):
                check(provider, choice)

    def test_check_read_only(self):
        """A read-only file is refused when one of the choices changes it, also after one that does not; nothing is saved."""
        self.write(self.settings, {"promptCacheTtl": "1h"})
        os.chmod(self.settings, 0o444)
        self.addCleanup(os.chmod, self.settings, 0o644)
        before = self.read(self.settings)
        cache_ttl.check(P, self.state, {}, self.folder, "claude", {"master": "1h"}, context_tuning.compact_config)
        with self.assertRaises(OSError):
            cache_ttl.apply(P, self.state, {}, self.folder, "claude", {"master": "1h", "agent": "1h"}, context_tuning.compact_config)
        self.assertEqual(self.read(self.settings), before)
        self.assertEqual(os.listdir(self.state), [])

    def test_host_value_read_back(self):
        """A held setting is read back only when the file has a usable value and the provider supports it."""
        owner = P.get_provider("claude")
        self.assertIsNone(owner.held_setting(self.settings, "promptCacheTtl"))
        for doc in ({"promptCacheTtl": 5}, [1]):
            self.write(self.settings, doc)
            self.assertIsNone(owner.held_setting(self.settings, "promptCacheTtl"))
        other = P.get_provider("gemini")
        self.assertIsNone(other.held_setting(self.settings, "promptCacheTtl"))
        self.assertEqual(other.apply_setting(self.settings, "promptCacheTtl", "1h", P.write_atomic), [])


class Measure(unittest.TestCase):
    """What was used and what would be cheaper."""
    INDEX = {"agents": {}, "masters": {"m1"}}

    def measure(self, rows, minimum=1, cutoff=None):
        """Measure ledger rows with the test index and the real price functions."""
        return cache_ttl.measure(rows, self.INDEX, lambda m: P.model_rates(m), lambda m: P.write_1h_extra(m), minimum, cutoff, context_tuning.row_end)

    def test_nothing_negative_is_written_again(self):
        """A pause with more tokens to re-use than were written never gives a negative amount."""
        self.assertEqual(cache_ttl.pause(600, 100, 300, 50), (100, 0))

    def test_row_without_an_end(self):
        """A row without an end time is left out under a cutoff and counted without one."""
        row = ledger_row()
        del row["start"]
        self.assertEqual(self.measure([row], cutoff=NOW - 86400), {})
        self.assertEqual(self.measure([row])["claude"]["agent"]["sessions"], 1)

    def test_pause(self):
        """Only pauses over 5 minutes and up to 1 hour count, with the re-used tokens capped by what was written."""
        self.assertIsNone(cache_ttl.pause(300, 100, 200, 50))
        self.assertEqual(cache_ttl.pause(301, 1010, 1210, 1200), (1010, 1000))
        self.assertEqual(cache_ttl.pause(3600, 1000, 400, 0), (400, 0))
        self.assertIsNone(cache_ttl.pause(3601, 100, 200, 50))
        self.assertIsNone(cache_ttl.pause(None, 100, 200, 50))
        self.assertIsNone(cache_ttl.pause(600, 0, 200, 50))

    def test_hour_is_cheaper(self):
        """The 1-hour lifetime is recommended only where it costs less than the 5-minute one."""
        e = self.measure([ledger_row(long=100), ledger_row("master", "m1", pauses=(0, 0, 0))])["claude"]
        self.assertEqual((e["agent"]["recommended"], e["agent"]["usd_5m"], e["agent"]["usd_1h"]), ("1h", 6.25, 2.2))
        self.assertEqual((e["agent"]["written_5m"], e["agent"]["written_1h"], e["agent"]["pauses"], e["agent"]["reused"]), (999900, 100, 3, 2000000))
        self.assertEqual((e["master"]["recommended"], e["master"]["usd_5m"], e["master"]["usd_1h"]), ("5m", 2.5, 4.0))

    def test_equal_cost_stays_at_five_minutes(self):
        """With equal costs the 5-minute lifetime is recommended."""
        e = self.measure([ledger_row(pauses=(1, 1000000, 0), written=1600000, long=100)])["claude"]["agent"]
        self.assertEqual((e["usd_5m"], e["usd_1h"], e["recommended"]), (6.5, 6.5, "5m"))

    def test_written_again_with_five_minutes(self):
        """A 5-minute session paid for what it did write again and read the rest; with 1-hour writes the whole context counts."""
        for long, usd in ((0, 2.65), (100, 6.25)):
            self.assertEqual(self.measure([ledger_row(long=long)])["claude"]["agent"]["usd_5m"], usd, long)

    def test_sums_and_left_out(self):
        """Unusable rows are left out, and too few measured sessions give no recommendation."""
        rows = [ledger_row(), ledger_row(sid="a2"), ledger_row(sid="a3", pauses=None), ledger_row(sid="a4", model="claude-opus-9-9"),
                ledger_row(sid="old", start=stamp(NOW - 9 * 86400)[:16]), ledger_row(sid="none", written=0),
                ledger_row("master", "unknown-session"), "no row"]
        out = self.measure(rows, minimum=2, cutoff=NOW - 86400)
        self.assertEqual(list(out["claude"]), ["agent"])
        e = out["claude"]["agent"]
        self.assertEqual((e["sessions"], e["measured"], e["pauses"], e["usd_5m"], e["recommended"]), (4, 2, 6, 5.3, "1h"))
        self.assertIsNone(self.measure(rows, minimum=3, cutoff=NOW - 86400)["claude"]["agent"]["recommended"])
        self.assertIsNone(self.measure([ledger_row(pauses=None)], minimum=0)["claude"]["agent"]["recommended"])


class Pauses(Folder):
    """The statistics row of a transcript."""

    def test_row(self):
        """A transcript row records the pauses of the cache, and none when no pause falls in the range."""
        t = NOW - 20000
        path = transcript(self.folder, [(t, usage(10, 0, 1000), MODEL), (t + 600, usage(10, 0, 1200), MODEL),
                                        (t + 700, usage(10, 1200, 100), MODEL), (t + 4400, usage(10, 0, 1400), MODEL),
                                        (t + 4500, None, None), (t + 5200, usage(10, 0, 500), MODEL)])
        self.assertEqual(session_stats.analyse(path, "session")["cache_pauses"], [1, 1010, 1000])
        path = transcript(self.folder, [(t, usage(10), MODEL), (t + 600, usage(10), MODEL)], "n.jsonl")
        self.assertNotIn("cache_pauses", session_stats.analyse(path, "session"))


    def test_two_pauses_add_up(self):
        """The tokens of two pauses are added up in one row."""
        t = NOW - 5000
        path = transcript(self.folder, [(t, usage(0, 0, 1000), MODEL), (t + 600, usage(0, 0, 1000), MODEL),
                                        (t + 1200, usage(0, 200, 900), MODEL)], "two.jsonl")
        self.assertEqual(session_stats.analyse(path, "session")["cache_pauses"], [2, 2000, 1800])


class Mixed(Folder):
    """One row of requests with different models: each price part belongs to the model of its request."""
    U = usage(1000, 100000, 30000, 500, cache_creation={"ephemeral_1h_input_tokens": 20000})
    SLOW, FAST = "claude-opus-4-8", "claude-opus-4-8 [fast]"

    def row(self, *requests):
        """Write a transcript of the given requests and return its analysed row."""
        path = transcript(self.folder, [(NOW - 100 + i, dict(self.U, **more), model) for i, (model, more) in enumerate(requests)], "x.jsonl")
        return session_stats.analyse(path, "session")

    def test_fast_without_price_in_any_order(self):
        """Fast requests without a price are listed as unpriced whatever their order among slow ones."""
        base = P.estimate_usd(dict(model=self.SLOW, input=1000, cache_read=100000, cache_creation=30000,
                                   cache_creation_1h=20000, output=500))
        fast, slow = (self.SLOW, {"speed": "fast"}), (self.SLOW, {})
        for requests, slow_ones in (((fast, slow), 1), ((slow, fast), 1), ((slow, slow, fast), 2), ((fast, slow, fast, slow), 2)):
            row = self.row(*requests)
            self.assertEqual(row["model"], self.SLOW)
            self.assertAlmostEqual(P.estimate_usd(row), slow_ones * base)
            self.assertEqual(P.unpriced(row), [self.FAST])
        row = self.row(fast, fast)
        self.assertEqual((row["model"], P.estimate_usd(row), P.unpriced(row)), (self.FAST, 0.0, [self.FAST]))
        self.assertEqual(row["price_unlisted"], {self.FAST: [2000, 200000, 60000, 1000, 40000]})

    def test_config_row_prices_the_fast_requests(self):
        """With a price from the config, fast requests are priced at the rates of their own model."""
        pricing = {"opus": [1, 0, 2, 0]}	# 1-hour write: 2 x the input price = its cache_creation price
        row = self.row((self.SLOW, {"speed": "fast"}), (self.SLOW, {}))
        self.assertAlmostEqual(P.estimate_usd(row, pricing), 2 * (1000 + 30000 * 2) / 1e6)
        self.assertEqual(P.unpriced(row, pricing), [])
        row = self.row((self.SLOW, {"speed": "fast"}), (MODEL, {}))	# the fast request costs its own model's price
        pricing = {"opus": [1, 0, 2, 0], "sonnet": [10, 0, 20, 0]}
        self.assertAlmostEqual(P.estimate_usd(row, pricing), (1000 + 30000 * 2) / 1e6 + (10000 + 30000 * 20) / 1e6)

    def test_extra_at_the_model_of_its_request(self):
        """The extra price of each request is counted at the rates of the model that made it."""
        big, small = ("claude-haiku-5-5", {}), ("claude-opus-5-5", {"inference_geo": "us"})
        for requests in ((big, small), (small, big), (big, small, big)):
            row = self.row(*requests)
            plain = dict(row, price_extra=None)
            each = sum(P.price_extra_usd(P.get_provider("claude")._priced(dict(self.U, **more), model)[2], model)
                       for model, more in requests)
            self.assertAlmostEqual(P.estimate_usd(row), P.estimate_usd(plain) + each)
            self.assertEqual(sorted(row["price_extra"]), ["claude-haiku-5-5", "claude-opus-5-5"])
        self.assertNotIn("price_unlisted", row)

    def test_one_request_event_is_priced_with_its_extra(self):
        """A single request event is priced together with its extra."""
        path = transcript(self.folder, [(NOW - 60, dict(self.U, inference_geo="us"), self.SLOW)], "e.jsonl")
        event = [e for e in P.parse_transcript("claude", path) if e["kind"] == "request"][0]
        self.assertAlmostEqual(P.estimate_usd(event), 1.1 * P.estimate_usd(dict(event, price_extra=None)))

    def test_review_model_is_the_priced_one(self):
        """A session on a review model stays a review even with fast requests."""
        with patch.object(P, "review_models", return_value={self.SLOW}):
            self.assertEqual(self.row((self.SLOW, {}), (self.SLOW, {"speed": "fast"}))["kind"], "review")

    def test_names_of_a_row(self):
        """Unpriced names list each model once, and rows without tokens or names add none."""
        row = {"model": "claude-opus-9", "input": 1, "price_unlisted": {self.FAST: [1, 0, 0, 0, 0], "claude-opus-9": [0] * 5}}
        self.assertEqual(P.unpriced(row), [self.FAST, "claude-opus-9"])
        for other in ({"model": ""}, {"model": "x:free"}, {"model": "claude-opus-9", "input": 0}):
            self.assertEqual(P.unpriced(dict(row, **other))[:1], [self.FAST], other)
        self.assertTrue(P.unlisted("X [FAST]"))
        self.assertFalse(P.unlisted(None))


class ConfigPrices(Folder):
    """A config "pricing" row has no 1-hour price."""

    def test_factor_of_the_built_in_model(self):
        """The 1-hour write extra follows the built-in price of the model and is known only for priced names."""
        for model in ("claude-opus-5-6", "claude-opus-5-6 [fast]"):
            self.assertEqual(P.write_1h_extra(model, {"opus": [4, .2, 5, 20]}), 3.0, model)
        self.assertEqual(P.write_1h_extra("claude-opus-5-6", {"opus": [3, .2, 5, 20]}), 1.0)
        self.assertEqual(P.write_1h_extra("claude-opus-9", {"opus": [4, .2, 5, 20]}), 0.0)
        for model, pricing, known in (("claude-opus-5-6", {"opus": [4, 0, 5, 0]}, True), ("claude-opus-5-6 [fast]", {"opus": [4, 0, 5, 0]}, True),
                                      ("claude-opus-9", {"opus": [4, 0, 5, 0]}, False), ("claude-opus-9", None, True), ("gpt-6", None, True)):
            self.assertEqual(P.write_1h_known(model, pricing), known, model)

    def recommended(self, model, pricing):
        """Return the recommended lifetime for one ledger row of a model under the given prices."""
        row = ledger_row(model=model, pauses=(1, 1000, 0), written=10000000)
        ledger = os.path.join(self.folder, "l.jsonl")
        with open(ledger, "w", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        config = {"context_tuning": {"min_sessions": 1}, "pricing": pricing}
        return context_tuning.run_tune(self.state, config, P, ledger=ledger, save=False)["cache"]["claude"]["agent"]["recommended"]

    def test_recommendation(self):
        """A lifetime is recommended only for a model whose 1-hour price is known."""
        self.assertEqual(self.recommended("claude-opus-5-6", {"opus": [4, .2, 5, 20]}), "5m")
        self.assertIsNone(self.recommended("claude-opus-9", {"opus": [4, .2, 5, 20]}))


class Factors(Folder):
    """Fast mode, US-only inference, the Batch API and long Haiku prompts."""
    U = usage(1000, 100000, 30000, 500, cache_creation={"ephemeral_1h_input_tokens": 20000})

    def usd(self, model, **more):
        """Return the estimated cost of one request of a model with the given usage fields."""
        owner = P.get_provider("claude")
        name, hour, extra = owner._priced(dict(self.U, **more), model)
        return P.estimate_usd({"model": name, "input": 1000, "cache_read": 100000, "cache_creation": 30000, "output": 500,
                               "cache_creation_1h": hour, "price_extra": {name: extra} if extra else None})

    def test_factors(self):
        """Speed, region and tier multiply the price, and fast mode is priced only for the models that have it."""
        base = (1000 * 4 + 100000 * .2 + 10000 * 5 + 20000 * 8 + 500 * 20) / 1e6
        for model in ("claude-opus-5-5", "claude-opus-5-6"):
            self.assertAlmostEqual(self.usd(model, speed="fast"), 2 * base)
            self.assertAlmostEqual(self.usd(model, speed="standard", inference_geo="global", service_tier="standard"), base)
            self.assertAlmostEqual(self.usd(model, inference_geo="us"), 1.1 * base)
            self.assertAlmostEqual(self.usd(model, service_tier="batch"), .5 * base)
            self.assertAlmostEqual(self.usd(model, speed="fast", inference_geo="us"), 2.2 * base)
        owner = P.get_provider("claude")
        for model, priced in (("claude-opus-5", True), ("claude-opus-5-20260101", True), ("claude-opus-5.5", True), ("claude-fable-5-2", True),
                              ("claude-mythos-5-2", True), ("claude-fable-5-1", False), ("claude-mythos-5", False), ("claude-opus-4-8", False),
                              ("claude-opus-5-7", False), ("claude-opus-5.7", False), ("claude-sonnet-5-5", False)):
            name, _, extra = owner._priced(dict(self.U, speed="fast"), model)
            self.assertEqual((name == model, extra is not None), (priced, priced), model)
        self.assertEqual(self.usd("claude-opus-4-8", speed="fast"), 0.0)
        self.assertIsNone(P.model_rates("claude-opus-4-8 [fast]"))
        self.assertEqual(P.unpriced({"model": "claude-opus-4-8 [fast]", "input": 1}), ["claude-opus-4-8 [fast]"])

    def test_long_prompt(self):
        """A long prompt gets an extra price only above the limit and only for models that charge it."""
        owner = P.get_provider("claude")
        self.assertIsNone(owner._priced(usage(1, 40000, 59999, 7), "claude-haiku-5-5")[2])
        self.assertEqual(owner._priced(usage(2, 40000, 59999, 7), "claude-haiku-5-5")[2], [8, 160000, 239996, 28, 0])
        self.assertIsNone(owner._priced(usage(2, 40000, 59999, 7), MODEL)[2])

    def test_mythos_rows(self):
        """Each Mythos version has its own rates and 1-hour price, and an unknown version has none."""
        for model, rates, hour in (("claude-mythos-5", (10, 1, 12.5, 50), 20), ("claude-mythos-5-1", (10, .25, 12.5, 50), 20),
                                   ("claude-mythos-5-2", (8, .2, 10, 40), 16)):
            self.assertEqual(P.model_rates(model), rates, model)
            self.assertAlmostEqual(P.write_1h_extra(model), hour - rates[2])
        self.assertIsNone(P.model_rates("claude-mythos-5-3"))

    def test_extra_sums(self):
        """Price extras add up item by item, and a missing extra or unknown model costs nothing."""
        self.assertIsNone(P.add_price_extra(None, None))
        total = P.add_price_extra(P.add_price_extra(None, [1, 2, 3, 4, 5]), [10, 20, 30, 40, 50])
        self.assertEqual(P.add_price_extra(total, None), [11, 22, 33, 44, 55])
        self.assertEqual(P.price_extra_usd([1, 1, 1, 1, 1], "nobody"), 0.0)
        self.assertEqual(P.price_extra_usd(None, MODEL), 0.0)

    def test_transcript_to_figures(self):
        """The extra price of a transcript reaches its row, the estimate and the dashboard window."""
        fast = dict(self.U, speed="fast")
        path = transcript(self.folder, [(NOW - 60, fast, "claude-opus-5-6"), (NOW - 50, fast, "claude-opus-5-6")])
        each = (1000 * 4 + 100000 * .2 + 10000 * 5 + 20000 * 8 + 500 * 20) / 1e6
        row = session_stats.analyse(path, "session")
        self.assertEqual(row["price_extra"], {"claude-opus-5-6": [2000, 200000, 60000, 1000, 40000]})
        self.assertAlmostEqual(P.estimate_usd(row), 4 * each)
        plain = transcript(self.folder, [(NOW - 60, self.U, MODEL)], "p.jsonl")
        self.assertNotIn("price_extra", session_stats.analyse(plain, "session"))
        self.assertNotIn("price_extra", [e for e in P.parse_transcript("claude", plain) if e["kind"] == "request"][0])
        sessions, windows = [{"provider": "claude", "sid": "s", "files": [(path, "session")]}], {}
        with patch.dict(sys.modules[DM._load_usage_rows.__module__]._HOURLY_CACHE, clear=True), \
             patch.object(D.P, "discover_sessions", return_value=sessions), patch.object(M, "PROJECTS", None), \
             patch.object(M, "read_procs", return_value=[]), patch.object(DM, "_load_usage_rows"), patch.object(DM, "_save_usage_rows"):
            DM._collect_hourly_tokens_24h([], usage_events=(), request_windows=windows)
        self.assertAlmostEqual(windows[os.path.abspath(path)]["_request_windows"]["24h"]["est_usd"], 4 * each)

    def test_parsed_events_can_be_read_twice(self):
        """Cached parsed events can be listed a second time."""
        module = sys.modules[DM._load_usage_rows.__module__]
        path = transcript(self.folder, [(NOW, usage(1), MODEL)])
        with patch.dict(module._PARSED_EVENTS_CACHE, clear=True):
            events = module._parsed_events(path, "x", lambda p: iter([{"kind": "request"}]))
            self.assertEqual((len(list(events)), len(list(events))), (1, 1))


class Tuning(Folder):
    """The context tuning prices the mix of 5-minute and 1-hour writes."""

    def test_hour_writes(self):
        """The tuning counts the price of 1-hour writes and applies the session minimum and time window."""
        rows = [{"kind": "agent:j", "provider": "claude", "model": MODEL, "session_id": "a%d" % i, "file": "a%d.jsonl" % i,
                 "requests": 20, "base_context": 1000, "peak_context": 20000, "output": 2000, "start": stamp(NOW)[:16],
                 "cache_creation": 1000, "cache_creation_1h": 500, "cache_pauses": [0, 0, 0]} for i in range(2)]
        ledger = os.path.join(self.folder, "l.jsonl")
        with open(ledger, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        config = {"context_tuning": {"min_sessions": 1}}
        doc = context_tuning.run_tune(self.state, config, P, ledger=ledger, save=False)
        m = doc["providers"]["claude"]["agent"]["models"][0]
        self.assertAlmostEqual(m["fixed_usd"], round((3.25 * m["growth"] + 10 * 100) / 1e6, 6), places=6)
        self.assertEqual(doc["cache"]["claude"]["agent"]["written_1h"], 1000)
        few = context_tuning.run_tune(self.state, {"context_tuning": {"min_sessions": 3}}, P, ledger=ledger, save=False)
        self.assertIsNone(few["cache"]["claude"]["agent"]["recommended"])
        later = context_tuning.run_tune(self.state, config, P, ledger=ledger, save=False, now=NOW + 40 * 86400)
        self.assertEqual(later["cache"], {})
        always = context_tuning.run_tune(self.state, {"context_tuning": {"window_days": 0}}, P, ledger=ledger, save=False, now=NOW + 40 * 86400)
        self.assertEqual(always["cache"]["claude"]["agent"]["sessions"], 2)


class Limits(Folder):
    """A dashboard on the test folders with a saved measurement."""

    def setUp(self):
        """Point the dashboard at the test folders and save a measurement of one row."""
        super().setUp()
        self.config = {}
        for name, value in (("STATE", self.state), ("PROJECT", self.folder), ("CONFIG", self.config)):
            patcher = patch.object(shared.M, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        context_tuning.save_tuned(self.state, {"version": context_tuning.TUNED_VERSION, "providers": {}, "cache": cache_ttl.measure(
            [ledger_row()], Measure.INDEX, P.model_rates, P.write_1h_extra, 1, None, context_tuning.row_end)}, P.write_atomic)

    def rows(self, provider="claude"):
        """Return the limit rows of a provider by role."""
        saved = P.saved_settings(self.state, self.config)
        return {r["role"]: r for r in provider_limits._role_limit_rows(provider, saved)}


class Dialog(Limits):
    """The provider limits of the dashboard."""

    def test_rows(self):
        """The limit rows show the choice, recommendation and reason of the cache lifetime for each provider."""
        rows = self.rows()
        self.assertNotIn("cache", rows["research"])
        agent = rows["agent"]["cache"]
        self.assertEqual((agent["offered"], agent["in_use"], agent["chosen"], agent["recommended"]), (True, None, None, "1h"))
        self.assertEqual(agent["reason"], "used: 1,000,000 tokens written for 5 minutes, 0 for 1 hour; 3 pause(s) of 5 to 60 minutes, "
                         "2,000,000 tokens to re-use: cache writes of 1 session(s) cost $2.65 with 5m, $2.20 with 1h")
        self.assertIn("subagentPromptCacheTtl", agent["note"])
        self.assertEqual((rows["master"]["cache"]["recommended"], rows["master"]["cache"]["reason"]), (None, "no session with cache writes recorded"))
        other = self.rows("gemini")["agent"]["cache"]
        self.assertEqual((other["offered"], other["recommended"], other["reason"]), (False, None, ""))
        self.assertIn("no setting", other["note"])
        self.assertEqual(self.rows("ollama")["master"]["cache"]["recommended"], "5m")
        for name in ("gpt", "opencode", "copilot", "ollama"):
            self.assertNotEqual(P.get_provider(name).CACHE_TTL_NOTE, "no setting known", name)

    def test_no_measured_pause(self):
        """Without a session with recorded pauses there is no recommendation, and the reason says so."""
        doc = {"cache": cache_ttl.measure([ledger_row(pauses=None)], Measure.INDEX, P.model_rates, P.write_1h_extra, 1, None, context_tuning.row_end)}
        view = cache_ttl.view(P, self.state, {}, self.folder, "claude", "agent", doc, context_tuning.compact_config)
        self.assertEqual((view["recommended"], view["reason"]),
                         (None, "used: 1,000,000 tokens written for 5 minutes, 0 for 1 hour; no session with recorded pauses and a price yet"))

    def test_save_and_remove(self):
        """Saving a lifetime writes the settings keys and the provider rule, and removing it keeps the host value."""
        ok, got = provider_limits._save_role_limits("claude", {"agent_cache": "1h", "master_cache": "5m"})
        self.assertTrue(ok, got)
        self.assertIn("agent cache lifetime 1h; open sessions need a restart", got["message"])
        self.assertIsNone(got["window"])
        self.assertEqual(self.read(self.settings), {"promptCacheTtl": "5m", "subagentPromptCacheTtl": "1h"})
        agent = [r for r in got["limits"] if r["role"] == "agent"][0]["cache"]
        self.assertEqual((agent["in_use"], agent["chosen"]), ("1h", "1h"))
        ok, got = provider_limits._save_role_limits("claude", {"agent_cache": None, "agent": 150000})
        self.assertTrue(ok, got)
        self.assertIn("cache lifetime no choice", got["message"])
        rule = self.read(os.path.join(self.state, "general-settings.json"))["provider_rules"]["claude"]
        self.assertEqual((rule.get("agent_cache_ttl"), rule["master_cache_ttl"], rule["agent_context"]), (None, "5m", 150000))
        self.assertEqual(self.read(self.settings)["subagentPromptCacheTtl"], "1h")

    def test_one_role_writes_one_key(self):
        """Saving the choice of one role writes only the key of that role."""
        self.config["subagentPromptCacheTtl"] = "1h"
        self.assertTrue(provider_limits._save_role_limits("claude", {"master_cache": "1h"})[0])
        self.assertEqual(self.read(self.settings), {"promptCacheTtl": "1h"})

    def test_first_choice_keeps_configured_rules(self):
        """The first saved choice keeps the provider rules already in the configuration."""
        self.config["general_settings"] = {"provider_rules": {"gemini": {"instructions": "x"}}}
        cache_ttl.apply(P, self.state, self.config, self.folder, "claude", {"agent": "5m"}, context_tuning.compact_config)
        rules = self.read(os.path.join(self.state, "general-settings.json"))["provider_rules"]
        self.assertEqual(rules, {"gemini": {"instructions": "x"}, "claude": {"agent_cache_ttl": "5m"}})

    def test_refused_values_write_nothing(self):
        """A refused lifetime value writes neither the general settings nor the settings file."""
        for provider, limits in (("claude", {"agent": 150000, "agent_cache": "2h"}), ("gemini", {"agent_cache": "1h"})):
            ok, got = provider_limits._save_role_limits(provider, limits)
            self.assertFalse(ok, got)
        self.assertFalse(os.path.exists(os.path.join(self.state, "general-settings.json")))
        self.assertFalse(os.path.exists(self.settings))

    def test_broken_settings_file_saves_nothing(self):
        """A settings file that cannot be parsed stops a lifetime save and stays unchanged."""
        for text in ("{broken", "[1]"):
            with open(self.settings, "w", encoding="utf-8") as f:
                f.write(text)
            ok, got = provider_limits._save_role_limits("claude", {"agent": 150000, "agent_cache": "1h"})
            self.assertFalse(ok, got)
            self.assertIn(self.settings, got["error"])
            with self.assertRaisesRegex(ValueError, "settings.local.json"):
                cache_ttl.apply(P, self.state, self.config, self.folder, "claude", {"master": "1h"}, context_tuning.compact_config)
            self.assertFalse(os.path.exists(os.path.join(self.state, "general-settings.json")))
            with open(self.settings, encoding="utf-8") as f:
                self.assertEqual(f.read(), text)
        self.assertTrue(provider_limits._save_role_limits("claude", {"agent": 150000})[0])	# limits alone do not need the file

    def read_only(self, doc):
        """Make the settings file hold DOC and be read-only."""
        self.write(self.settings, doc)
        os.chmod(self.settings, 0o444)
        self.addCleanup(os.chmod, self.settings, 0o644)

    def test_read_only_file_that_would_change_saves_nothing(self):
        """A save that would change a read-only settings file is refused and nothing is written."""
        self.read_only({"a": 1})
        for limits in ({"agent": 150000, "agent_cache": "1h"}, {"master_cache": "5m"}):
            ok, got = provider_limits._save_role_limits("claude", limits)
            self.assertFalse(ok, got)
            self.assertIn("%s is read-only; not written" % self.settings, got["error"])
        self.config["subagentPromptCacheTtl"] = "1h"	# no choice: the config value would be written
        self.assertFalse(provider_limits._save_role_limits("claude", {"agent_cache": None})[0])
        self.assertFalse(os.path.exists(os.path.join(self.state, "general-settings.json")))
        self.assertEqual(self.read(self.settings), {"a": 1})

    def test_read_only_file_without_a_change_saves(self):
        """A save that needs no change in a read-only settings file succeeds."""
        self.read_only({"subagentPromptCacheTtl": "1h"})
        self.config["promptCacheTtl"] = "5m"	# the config file has no key that writes the master's lifetime
        for limits in ({"agent_cache": "1h"}, {"agent_cache": None}, {"master_cache": None}):
            ok, got = provider_limits._save_role_limits("claude", limits)
            self.assertTrue(ok, got)
        self.assertEqual(self.read(self.settings), {"subagentPromptCacheTtl": "1h"})

    def test_read_only_window_is_named(self):
        """A compaction window that cannot be written is reported with the line to change by hand."""
        self.read_only({"autoCompactWindow": 300000})
        ok, got = provider_limits._save_role_limits("claude", {"master": 150000})
        self.assertTrue(ok, got)
        self.assertIsNone(got["window"])
        self.assertIn('compaction window NOT written (%s is read-only; not written): change the line there to "autoCompactWindow": 184000'
                      % self.settings, got["message"])
        self.assertNotIn("window set to", got["message"])
        self.assertEqual(self.rule()["master_context"], 150000)
        self.assertEqual(self.read(self.settings), {"autoCompactWindow": 300000})
        claude = P.provider("claude")
        with patch.object(claude.P, "state_dir", lambda *a: self.state), patch.object(claude.P, "load_config", lambda *a: {}):
            advice = compact_advice(claude, self.folder, "Claude", "autoCompactWindow")
        self.assertIn("autoCompactWindow = 184000 (currently 300000)", advice["message"])

    def test_writable_window_moves_once(self):
        """A writable compaction window is changed on the first save and not again."""
        self.write(self.settings, {"autoCompactWindow": 300000})
        ok, got = provider_limits._save_role_limits("claude", {"master": 150000})
        self.assertTrue(ok, got)
        self.assertEqual(got["window"], {"path": self.settings, "old": 300000, "new": 184000})
        self.assertIn("compaction window set to 184,000", got["message"])
        ok, got = provider_limits._save_role_limits("claude", {"master": 150000})
        self.assertTrue(ok, got)
        self.assertIsNone(got["window"])
        self.assertEqual(self.read(self.settings), {"autoCompactWindow": 184000})

    def rule(self):
        """Return the saved Claude provider rule."""
        return self.read(os.path.join(self.state, "general-settings.json"))["provider_rules"]["claude"]

    def test_window_of_an_unreadable_file_is_not_named(self):
        """No window change is reported when the settings file cannot be read."""
        self.write(self.settings, {"autoCompactWindow": 300000})
        with patch.object(P.get_provider("claude"), "_settings_bytes", side_effect=OSError("gone")):
            self.assertIsNone(context_tuning.move_host_window(self.folder, {}, "claude", 150000, P))

    def test_apply_refuses_a_bad_choice(self):
        """Applying a lifetime or role that is not offered raises an error and saves nothing."""
        for choices in ({"agent": "2h"}, {"research": "1h"}):
            with self.assertRaises(ValueError):
                cache_ttl.apply(P, self.state, self.config, self.folder, "claude", choices, context_tuning.compact_config)
        self.assertFalse(os.path.exists(os.path.join(self.state, "general-settings.json")))

    def test_other_settings_keep_the_choice(self):
        """The context rule keeps valid lifetime choices and drops invalid ones."""
        kept = provider_limits._context_rule({"master_cache_ttl": "1h", "agent_cache_ttl": "5m"})
        self.assertEqual(kept, {"master_cache_ttl": "1h", "agent_cache_ttl": "5m"})
        self.assertEqual(provider_limits._context_rule({"master_cache_ttl": "2h"}), {})


class Badge(Limits):
    """A new recommended cache lifetime is shown once."""

    def agent(self):
        """The cache entry of the sub-agent row."""
        return self.rows()["agent"]["cache"]

    def recommend(self, value):
        """Change the saved recommendation of the sub-agent lifetime."""
        doc = context_tuning.load_tuned(self.state)
        doc["cache"]["claude"]["agent"]["recommended"] = value
        context_tuning.save_tuned(self.state, doc, P.write_atomic)

    def test_new_until_shown(self):
        """New while it differs from the lifetime in use and from the value last shown."""
        self.assertIs(self.agent()["new"], True)
        self.assertIs(self.rows()["master"]["cache"]["new"], False)	# nothing recommended
        self.assertIs(self.rows("gemini")["agent"]["cache"]["new"], False)	# the kit cannot set it
        self.assertEqual(provider_limits._mark_limits_seen("claude"), (True, {"roles": ["agent"]}))
        self.assertIs(self.agent()["new"], False)
        self.assertEqual(context_tuning.load_seen(self.state)["claude/agent"]["lifetime"], "1h")
        self.recommend("5m")
        self.assertIs(self.agent()["new"], True)
        self.write(self.settings, {"subagentPromptCacheTtl": "5m"})
        self.assertIs(self.agent()["new"], False)	# already in use

    def test_older_seen_file(self):
        """An entry without a lifetime is read; marking keeps the limit it holds."""
        path = os.path.join(self.state, "context-limits-seen.json")
        self.write(path, {"roles": {"claude/agent": {"recommended": 150000, "time": "2026-01-01T00:00:00"}}})
        self.assertIs(self.agent()["new"], True)
        provider_limits._mark_limits_seen("claude")
        entry = self.read(path)["roles"]["claude/agent"]
        self.assertEqual((entry["recommended"], entry["lifetime"]), (150000, "1h"))

    def test_why(self):
        """One short line holds the measured reason."""
        self.assertEqual(self.agent()["why"], "Cache writes cost $2.65 with 5m, $2.20 with 1h; 3 pause(s) of 5 to 60 minutes")
        self.assertEqual(self.rows()["master"]["cache"]["why"], "")


class Daily(Folder):
    """The task loop computes the recommendations without a prompt."""

    def setUp(self):
        """A ledger in the state folder and the task loop's module pointed at it."""
        super().setUp()
        self.config = {"context_tuning": True}
        for name, value in (("STATE", self.state), ("CONFIG", self.config)):
            patcher = patch.object(M, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.maintenance = M._submod("maintenance")
        self.ledger = os.path.join(self.state, context_tuning.LEDGER_FILE)
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write(json.dumps(ledger_row()) + "\n")

    def computed(self):
        """When the saved recommendations were computed, or None."""
        return context_tuning.load_tuned(self.state).get("computed_ts")

    def test_once_per_age(self):
        """Computed by the loop, again only after max_age_hours and with a changed ledger."""
        self.maintenance._tuning_step(NOW)
        self.assertEqual(self.computed(), int(NOW))
        self.maintenance._tuning_step(NOW + 3600)
        self.assertEqual(self.computed(), int(NOW))
        later = NOW + 25 * 3600
        os.utime(self.ledger, (later, later))
        self.maintenance._tuning_step(later)
        self.assertEqual(self.computed(), int(later))

    def test_switched_off(self):
        """Without context_tuning.enabled the loop computes nothing and the dialog is told so."""
        self.config["context_tuning"] = False
        self.maintenance._tuning_step(NOW)
        self.assertIsNone(self.computed())
        self.assertEqual(context_tuning.status(self.state, self.config), {"enabled": False, "computed": None, "window_days": 7, "max_age_hours": 24})

    def test_one_of_two_computes(self):
        """While another process computes, this one does not."""
        with context_tuning.PC.state_files().locked(context_tuning.tuned_path(self.state), 0, suffix=".retune"):
            self.assertIsNone(context_tuning.retune_if_stale(self.state, self.config, P, now=NOW))
        self.assertIsNone(self.computed())

    def test_failure_is_not_repeated_every_round(self):
        """A recompute that fails is tried again only after an hour, and never stops the round."""
        calls = []

        def broken(*args, **kw):
            """Stand in for a recompute that cannot save."""
            calls.append(1)
            raise OSError("no room")

        self.addCleanup(self.maintenance._TUNE_FAILED.__setitem__, 0, 0.0)
        with patch.object(M._submod("context_tuning"), "retune_if_stale", broken), contextlib.redirect_stderr(open(os.devnull, "w")):
            for when in (NOW, NOW + 5, NOW + 3601):
                self.maintenance._tuning_step(when)
        self.assertEqual(len(calls), 2)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageText(unittest.TestCase):
    """The texts of the badge and the Limits dialog."""

    def test_texts(self):
        """Badge tooltip, the line about the computing and the lifetime line."""
        script = """
const p = page(), posts = [];
p.d = () => ({settings: {}});
p.openModal = function (kind, data) { this.modal = Object.assign({kind: kind}, data); };
p.refresh = () => {};
answer = async (m, u) => { posts.push(u); return {}; };
const pc = {id: 'x', limits: [], new_limits: [], new_lifetimes: [{role: 'agent', label: 'sub-agent', recommended: '5m'}]};
p.openRules(pc);
p.openRules({id: 'y', limits: []});
const at = new Date(); at.setHours(21, 39, 0, 0);
const t = {enabled: true, computed: at.getTime() / 1000, window_days: 7, max_age_hours: 24};
print({count: p.newCount(pc), title: p.newLimitsTitle(pc), posts: posts, on: p.tuningText(t),
  off: p.tuningText(Object.assign({}, t, {enabled: false, computed: null})), none: p.tuningText(Object.assign({}, t, {computed: null, window_days: 0, max_age_hours: 6})),
  why: p.cacheText({offered: true, chosen: '1h', in_use: '1h', recommended: '5m', reason: 'long', why: 'short'})});
"""
        out = subprocess.run(["node", "-", str(ASSETS / "app.js")], input=PANEL_TEST.HARNESS + script, capture_output=True, text=True, timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        self.assertEqual(got["count"], 1)
        self.assertEqual(got["title"], "New recommendations (open Limits to see them): Sub-agent cache lifetime 5m")
        self.assertEqual(got["posts"], ["/providers/x/context-limits-seen"])
        self.assertEqual(got["on"], "Recommendations: computed today 21:39, daily, from the last 7 days.")
        self.assertEqual(got["off"], "Recommendations: none computed yet. Automatic computing is switched off (context_tuning.enabled); "
                                     "master.py context-tune computes them.")
        self.assertEqual(got["none"], "Recommendations: none computed yet; computed every 6 hours, from all sessions.")
        self.assertEqual(got["why"], "In use: 1h. Recommended: 5m.")


class Command(Folder):
    """context-tune and --apply-host."""

    def setUp(self):
        """Copy the kit into the test project with one ledger row and a clean environment."""
        super().setUp()
        self.kit = os.path.join(self.folder, "session-master-kit")
        tkit.copy_kit(self.kit, ROOT / "session-master-kit", skip=(".state", "briefs", "__pycache__", "session-master*.json"))
        with open(os.path.join(self.state, "session-stats.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(ledger_row()) + "\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_MASTER_", "MASTER_", "SMK_"))}
        self.env.update(SESSION_MASTER_DIR=self.state, SESSION_MASTER_PROJECT_DIR=self.folder, SESSION_MASTER_PROVIDER="claude",
                        MASTER_NO_PLUGINS="1", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")

    def run_kit(self, *args, code=0):
        """Run context-tune of the copied kit, check the exit code and return its output."""
        r = subprocess.run([sys.executable, "-I", os.path.join(self.kit, "master.py"), "context-tune", *args], env=self.env,
                           cwd=self.folder, capture_output=True, encoding="utf-8", timeout=300)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def config(self, value):
        """Write the config of the copied kit with the given sub-agent lifetime."""
        self.write(os.path.join(self.kit, "session-master.json"), {"subagentPromptCacheTtl": value, "context_tuning": {"min_sessions": 1}})

    def test_report_and_apply_host(self):
        """The report shows the lifetime per provider, and only the apply option without dry run writes it."""
        self.config("1h")
        out = self.run_kit()
        self.assertRegex(out, r"cache sub-agent +in use host default, chosen 1h, recommended 1h; used: 1,000,000 tokens")
        self.assertRegex(out, r"cache master +in use host default, chosen none, recommended none yet; no session")
        self.assertIn("cache setting: settings keys promptCacheTtl", out)
        self.assertRegex(out, r"(?m)^  ollama\n    cache lifetime: OLLAMA_KEEP_ALIVE.*\(recommended 5m\)$")
        self.assertRegex(out, r"(?m)^  copilot\n    cache lifetime: no setting documented$")
        self.assertEqual(out.count("\n  gemini\n"), 1)
        self.assertFalse(os.path.exists(self.settings))	# the report writes no settings
        self.assertIn("apply-host: subagentPromptCacheTtl unset -> 1h (dry run)", self.run_kit("--apply-host", "--dry-run"))
        self.assertFalse(os.path.exists(self.settings))
        self.assertIn("apply-host: subagentPromptCacheTtl unset -> 1h\n", self.run_kit("--apply-host"))
        self.assertEqual(self.read(self.settings)["subagentPromptCacheTtl"], "1h")
        self.assertIn("autoCompactWindow", self.read(self.settings))
        self.assertNotIn("apply-host: subagentPromptCacheTtl", self.run_kit("--apply-host"))

    def test_apply_host_into_a_named_file_with_the_master_choice(self):
        """Applying into a named settings file writes the configured and the saved lifetime there."""
        self.config("1h")
        self.choose(master_cache_ttl="5m")
        other = os.path.join(self.folder, "other.json")
        out = self.run_kit("--apply-host", "--settings", other)
        self.assertIn("apply-host: promptCacheTtl unset -> 5m\n", out)
        got = self.read(other)
        self.assertEqual((got["promptCacheTtl"], got["subagentPromptCacheTtl"]), ("5m", "1h"))
        self.assertFalse(os.path.exists(self.settings))

    def test_read_only_settings_file_is_not_written(self):
        """A read-only settings file is refused only when it would really change."""
        claude, text = P.get_provider("claude"), '{"a": 1}'
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "settings.local.json")
            Path(path).write_text(text, encoding="utf-8")
            os.chmod(path, 0o444)
            try:
                with self.assertRaisesRegex(OSError, "read-only"):
                    claude.apply_setting(path, "a", 2, lambda *a: self.fail("written"))
                self.assertEqual(claude.apply_setting(path, "a", 2, None, dry_run=True), [(None, 1, 2)], "a dry run does not refuse")
                self.assertEqual(claude.apply_setting(path, "a", 1, None), [], "nothing to change: no refusal")
                self.assertEqual(Path(path).read_text(encoding="utf-8"), text)
            finally:
                os.chmod(path, 0o644)

    def test_write_keeps_a_change_made_meanwhile_and_holds_the_lock(self):
        """A setting is written under the file lock and keeps a change another program made meanwhile."""
        claude, held, wrote = P.get_provider("claude"), [], []
        lock_module = claude.apply_setting.__func__.__globals__["side_files"]
        real = claude._settings_bytes

        @contextlib.contextmanager
        def lock(path):
            """Record that the lock is held while the block runs."""
            held.append(path)
            try:
                yield
            finally:
                held.pop()

        def read(path):
            """Read the settings and let another program change the file after the first read."""
            got = real(path)
            if not wrote and b"other" not in got:
                self.write(path, {"a": 1, "other": 2})	# another program, after the first read
            return got

        def write(path, text):
            """Record whether the lock was held, then write the file."""
            wrote.append(list(held))
            Path(path).write_text(text, encoding="utf-8")

        self.write(self.settings, {"a": 1})
        with patch.object(lock_module, "lock", lock), patch.object(claude, "_settings_bytes", side_effect=read):
            claude.apply_setting(self.settings, "a", 3, write)
        self.assertEqual(self.read(self.settings), {"a": 3, "other": 2})
        self.assertEqual(wrote, [[self.settings]])

    def test_apply_host_with_a_read_only_file(self):
        """With a read-only settings file the dry run works and the real run exits with an error."""
        self.write(self.settings, {"autoCompactWindow": 300000})
        os.chmod(self.settings, 0o444)
        self.addCleanup(os.chmod, self.settings, 0o644)
        self.assertIn("apply-host: autoCompactWindow 300000 -> ", self.run_kit("--apply-host", "--dry-run"))
        self.assertIn("is read-only; not written", self.run_kit("--apply-host", code=2))
        self.assertEqual(self.read(self.settings), {"autoCompactWindow": 300000})

    def test_apply_host_refuses_a_wrong_value(self):
        """A configured lifetime that is not offered makes the apply run fail without writing."""
        self.config("2h")
        self.assertIn("subagentPromptCacheTtl must be one of 5m, 1h", self.run_kit("--apply-host", code=2))
        self.assertFalse(os.path.exists(self.settings))


class Page(unittest.TestCase):
    """The choice in the limits dialog (its behaviour: tests/integration/check_cache_ttl_dialog.py)."""

    def test_runner_finds_the_dialog_check(self):
        """The integration runner gets one dialog check that reports pass, failure, error or skip."""
        path = str(ROOT / "tests" / "integration" / "check_cache_ttl_dialog.py")
        with patch.object(sys, "path", list(sys.path)):
            mod = tkit.load_path("cache_ttl_dialog_check", path)
        [(name, check)] = mod.CHECKS
        self.assertEqual(name, "cache_ttl_dialog")

        def outcome(body):
            """Run the check with a page test that has the given body."""
            with patch.object(mod, "Page", type("Stub", (unittest.TestCase,), {"test_dialog": body})):
                return check()

        self.assertEqual(outcome(lambda self: None), ("PASS", ""))
        got = outcome(lambda self: self.fail("broken dialog"))
        self.assertEqual(got[0], "FAIL")
        self.assertIn("broken dialog", got[1])
        self.assertIn("boom", outcome(lambda self: int("boom"))[1])
        self.assertEqual(outcome(lambda self: self.skipTest("no node")), ("SKIP", "no node"))

    def test_markup(self):
        """The dashboard page has the controls of the cache lifetime choice."""
        page = (ASSETS / "index.html").read_text(encoding="utf-8")
        for part in ('x-model="r.cacheValue" :disabled="!r.cache.offered"', 'x-text="cacheText(r.cache)"', '@click="applyCache(r)"',
                     '<option value="">Default (1 hour)</option><option value="5m">5 minutes</option><option value="1h">1 hour</option>',
                     'x-show="newCount(pc)" :title="newLimitsTitle(pc)">New recommendations</span>', 'x-show="r.cache.new"', 'x-text="r.cache.why"',
                     "x-text=\"tuningText((d('providers').settings || {}).tuning)\"",
                     "'quiet minutes (' + (60 - c().self_compaction.safety_net.minutes) + ' minutes before the cache ends),'",
                     "' minutes before the cache ends (60 minus the set minutes).'"):
            self.assertIn(part, page)


if __name__ == "__main__":
    unittest.main()

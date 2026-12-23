"""Every place that shows or sums USD names the models that have no price: the dashboard snapshot, report, task lines and quotas."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
import dashfix as fx  # noqa: E402

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
D = tkit.load_path("dashboard", Path(tkit.kit_path("dashboard", root=ROOT)))
M, DM = D.M, D._metrics
P = D.P
from smk.dashboard import api_panels, shared, snapshot_parts, task_tokens  # noqa: E402
from smk.usage import provider_quota  # noqa: E402

SESSION, AGENT, LEDGER = "claude-opus-5-7", "claude-opus-5-8", "claude-opus-5-9"


def build():
    """The dashboard fixture plus usage of models without a price: a master session, an agent row and two ledger-only records."""
    fx.build()
    rows = fx.stats_rows() + [
        fx.session_row("master-7777", "session", SESSION, -1200, 5000, input=5000, output=0),
        fx.session_row("agent-nop", "agent:t2-beta-job:opus", AGENT, -600, 700, agent_id="nop")]
    fx.write_jsonl(os.path.join(fx.STATE, "session-stats.jsonl"), rows)
    fx.cli("t-add", "--title", "Theta unpriced task", "--category", "docs", "theta text", check=True)
    fx.cli("t-tokens", 8, 900, "--seconds", 5, "--model", LEDGER, "--agent", "t8-theta-job", check=True)


PANEL_TEST = tkit.load_path("taskloop_panel_test", Path(__file__).with_name("test-kit-taskloop-panel.py"))
ASSETS = ROOT / "session-master-kit" / "assets" / "v2"


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    """Amounts and names of models without a price as the dashboard page shows them."""
    def test_money_text(self):
        """The page formats amounts and names the models that have no price, in texts and task tooltips."""
        script = """
const fmt = get('fmtUsd'), p = page();
const tip = t => (p.taskRows(Object.assign({tokens_total: 5, tokens_source: 'ledger'}, t)).find(r => String(r[1]).includes('est.') || r[0] === 'Tokens') || [])[1] || '';
print({text: [fmt(1.2, ['a', 'b']), fmt(0, ['a']), fmt(0, []), fmt(2)], both: tip({tokens_est_usd: 1.2, tokens_unpriced: ['a']}),
  only: tip({tokens_est_usd: 0, tokens_unpriced: ['a']}), none: tip({tokens_est_usd: 0})});"""
        out = subprocess.run(["node", "-", str(ASSETS / "app.js")], input=PANEL_TEST.HARNESS + script,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        self.assertEqual(got["text"], ["$1.20 + no price: a, b", "no price: a", "$0.00", "$2.00"])
        self.assertIn("est. $1.20 + no price: a", got["both"])
        self.assertIn("est. no price: a", got["only"])
        self.assertNotIn("est.", got["none"])

    def test_page_passes_the_names(self):
        """The page hands the names of unpriced models to the money formatter for every amount."""
        page = (ASSETS / "index.html").read_text(encoding="utf-8")
        for call in ("fmtUsd(t().est_usd, t().unpriced)", "fmtUsd((w()[k]||{}).est_usd, (w()[k]||{}).unpriced)",
                     "fmtUsd(u.est_usd, u.unpriced)", "fmtUsd(r.daily_usd, r.daily_unpriced)",
                     "fmtUsd(r.weekly_usd, r.weekly_unpriced)"):
            self.assertIn(call, page)


class Snapshot(unittest.TestCase):
    """One dashboard run over the fixture."""

    @classmethod
    def setUpClass(cls):
        """Build the test records and take one snapshot for all tests."""
        build()
        cls.snap = fx.fresh_snapshot()

    def test_totals_and_windows(self):
        """Totals, providers and usage windows name the models without a price."""
        both = [SESSION, AGENT]
        self.assertEqual(self.snap["totals"]["unpriced"], both)
        self.assertEqual(self.snap["by_provider"]["claude"]["unpriced"], both)
        for window in ("daily", "weekly"):
            self.assertEqual(set(self.snap["usage_windows"][window]["unpriced"]) & set(both), set(both), window)
            self.assertGreater(self.snap["usage_windows"][window]["est_usd"], 0)

    def test_task_groups(self):
        """The task group rows name the unpriced models of each period."""
        for prefix in ("daily", "weekly"):
            named = {n for row in self.snap["tokens_by_task_group"] for n in row.get(prefix + "_unpriced", [])}
            self.assertEqual(named, {SESSION, AGENT, LEDGER}, prefix)
        rows = {row["group"]: row for row in self.snap["tokens_by_task_group"]}
        self.assertIn(LEDGER, rows["docs"]["weekly_unpriced"])
        self.assertIn(SESSION, rows["master"]["daily_unpriced"])

    def test_quota(self):
        """The provider quota names the unpriced models of the last day and week."""
        card = next(c for c in self.snap["general_settings"]["providers_catalog"] if c["id"] == "claude")
        quota = card["quota"]
        for key in ("used_24h_unpriced", "used_7d_unpriced"):
            self.assertIn(SESSION, quota[key])
            self.assertIn(AGENT, quota[key])

    def test_task_line(self):
        """A task lists its unpriced models, and a task with only priced use lists none."""
        tasks = {t["id"]: t for t in self.snap["tasks_detail"]}
        self.assertEqual(tasks[8]["tokens_unpriced"], [LEDGER])
        self.assertEqual(tasks[2]["tokens_unpriced"], [AGENT])
        self.assertNotIn("tokens_unpriced", tasks[7])

    def test_report(self):
        """The text report names unpriced models in its summary and in every section."""
        out = fx.cli("report", check=True)[1]
        self.assertRegex(out, r"est\. spend \$[\d,.]+ \+ no price: %s, %s" % (SESSION, AGENT))
        for section in ("task", "category", "provider"):
            out = fx.cli("report", "--by", section, "--metric", "usd", check=True)[1]
            self.assertIn("no price: ", out, section)
            self.assertIn("no price: ", out.split("(total ")[1].split(")")[0], section)
        out = fx.cli("report", "--by", "task", "--metric", "usd", check=True)[1]
        self.assertRegex(out, r"T8 [^\n]*no price: " + LEDGER)
        self.assertNotRegex(out, r"\$0\.00 \+")


U = "claude-opus-5-7"


def part(names=(), usd=0.0):
    """Return a measured usage part with the given unpriced model names."""
    out = dict(fresh=5, total_in=5, est_usd=usd, sessions=1)
    if names:
        out["unpriced"] = list(names)
    return out


def native(model, kind="agent", names=None):
    """Return a run row whose measured windows name unpriced models."""
    measured = part(names if names is not None else [model])
    return {"session": "n", "kind": kind, "provider": "claude", "model": model, "_native": {"24h": measured, "7d": measured}}


class Sums(unittest.TestCase):
    """The sum functions, one source of an unpriced name at a time."""

    def windows(self, stats=(), ledger=()):
        """Return the window breakdowns for the given usage rows and ledger rows."""
        out = DM._collect_window_breakdowns(list(stats), ledger_rows=list(ledger), events=[], now=time.time())
        found = []

        def walk(value):
            """Collect every nested entry that has windows."""
            if isinstance(value, dict):
                if "windows" in value:
                    found.append(value)
                for item in value.values():
                    walk(item)
        walk(out)
        return out

    def check(self, out, provider_key=True):
        """Check that both usage windows name the unpriced model."""
        for name in ("daily", "weekly"):
            self.assertEqual(out["windows"][name]["unpriced"], [U], name)

    def providers(self, out):
        """Return the provider row of claude from a breakdown."""
        return next(v for k, v in out.items() if "provider" in k and isinstance(v, dict) and "claude" in v)["claude"]

    def groups(self, out):
        """Return the task group rows of a breakdown by group name."""
        key = next(k for k, v in out.items() if isinstance(v, list) and v and isinstance(v[0], dict) and "group" in v[0])
        return {r["group"]: r for r in out[key]}

    def test_measured_part(self):
        """A measured window part carries its unpriced model to the windows, provider and group."""
        out = self.windows([native(U)])
        self.check(out)
        for window in ("24h", "7d"):
            self.assertEqual(self.providers(out)["unpriced_" + window], [U])
        self.assertEqual(self.groups(out)["unattributed"]["daily_unpriced"], [U])

    def test_transcript_rows(self):
        """A transcript row of an unpriced model is named in its provider's totals."""
        out = self.windows([fx.session_row("a", "agent", U, -60, 10)])
        self.assertEqual(self.providers(out)["unpriced_7d"], [U])

    def test_master_session(self):
        """Unpriced use of a master session is booked to the master group only."""
        parent = fx.session_row("n", "agent", "claude-opus-5-6", -60, 0)	# makes "n" a parent, so the native row is a master
        for rows in ([fx.session_row("a", "session", U, -60, 10)], [native(U, "session"), parent]):
            groups = self.groups(self.windows(rows))
            self.assertEqual(groups["master"]["daily_unpriced"], [U])
            self.assertNotIn("daily_unpriced", groups.get("unattributed", {}))

    def test_ledger_fallback(self):
        """A ledger token row of an unpriced model is named in the windows and provider."""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60))
        out = self.windows(ledger=[{"time": stamp, "model": U, "tokens": 5, "agent": "z"}])
        self.check(out)
        self.assertEqual(self.providers(out)["unpriced_24h"], [U])

    def test_task_events(self):
        """Task events keep the unpriced model of the measured part, not of the run's own row."""
        now = time.time()
        row = dict(native(U), start=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60)), duration_s=1)
        row["model"] = "claude-opus-5-6"	# the row's own model has a price; its measured window part names another
        events = DM._task_events_with_run_tokens([], [], set(), [row], {id(row): {"agent": "a", "tasks": ["1"]}}, {},
                                                 (now - 86400, now + 60, "24h"))
        self.assertEqual(events[0]["_run_unpriced"], [U])
        sec = D.M.report_data(now - 86400, now + 60, overlap=True, events=events, stats_rows=[])[0]
        self.assertEqual(list(sec["task"]["unpriced"].values()), [[U]])
        self.assertEqual(list(sec["category"]["unpriced"].values()), [[U]])

    def test_report_line_without_any_amount(self):
        """The report summary names the unpriced models when there is no amount at all."""
        module = shared.reporting
        real = module.report_data

        def only_unpriced(*args, **kwargs):
            """Return the report data with no amount and one unpriced model."""
            sec, rates, ov = real(*args, **kwargs)
            ov.update({"in": 10, "est_usd": 0.0, "unpriced": [U]})
            return sec, rates, ov
        with patch.object(module, "report_data", only_unpriced), patch.dict(os.environ, {"MASTER_NO_STATS": "1"}), \
             patch("sys.stdout", new_callable=io.StringIO) as out:
            module.report()
        self.assertIn("est. spend no price: " + U, out.getvalue())

    def test_totals_from_providers(self):
        """Usage totals taken from the providers keep the unpriced names."""
        row = dict(sessions=1, total_in=5, cache_read=0, fresh=5, est_usd=0.0, unpriced=[U])
        self.assertEqual(snapshot_parts._usage_totals([], {"claude": row}, None)["unpriced"], [U])

    def test_session_estimate_of_a_done_task(self):
        """The estimate of a done task from its session usage names the unpriced model."""
        events = [{"kind": "t", "event": "add", "id": 1, "title": "x"},
                  {"kind": "t", "event": "done", "id": 1, "session": "abcdefgh"}]
        stats = [fx.session_row("abcdefgh", "session", U, -60, 10)]
        usage = task_tokens._collect_task_usage_by_id(stats, events=events, runs=[])
        self.assertEqual(usage[1]["tokens_unpriced"], [U])

    def test_saved_amount_keeps_its_names(self):
        """A saved amount of zero keeps the names of the models that have no price."""
        state = os.path.join(fx.TMP, "quota-saved")
        row = dict(fx.session_row("a", "session", "claude-opus-5-6", -60, 10, est_usd=0.0), unpriced=[U])
        fx.write_jsonl(os.path.join(state, "session-stats.jsonl"), [row])
        stats = provider_quota._collect_local_stats_usage(state, config={}, now=time.time())["claude"]
        self.assertEqual(stats["unpriced_24h"], [U])

    def test_unreadable_and_merged_usage(self):
        """Merged usage keeps the unpriced names, and unreadable statistics give none."""
        state = os.path.join(fx.TMP, "quota-merged")
        usage = dict(tokens_24h=1, tokens_7d=1, usd_24h=0.0, usd_7d=0.0, sessions_7d=1, unpriced_24h=[U], unpriced_7d=[U])
        merged = provider_quota.probe_all_providers(state_dir=state, config={}, providers=["claude"], usage_stats={"claude": usage},
                                                    measured_usage=True)["claude"]
        self.assertEqual((merged["used_24h_unpriced"], merged["used_7d_unpriced"]), ([U], [U]))
        stats = provider_quota._UnreadableStats(claude=usage)
        quota = provider_quota.probe_provider_quota("claude", state_dir=state, config={}, _stats=stats, _overrides={})
        self.assertNotIn("used_7d_unpriced", quota)


class Direct(unittest.TestCase):
    """Single functions on made-up rows."""

    def test_native_messages(self):
        """Stored native messages without a cost are named as unpriced, and priced ones are not."""
        now = time.time()
        row = ("m", now - 10, "s", "/p", "claude-opus-5-7", 5, 0, 0, 0, None)
        priced = ("n", now - 10, "s", "/p", "claude-opus-5-7", 5, 0, 0, 0, 1.5)
        totals = DM._store_usage_totals([("claude", row)], None, now)
        self.assertEqual(totals["24h"]["claude"]["unpriced"], ["claude-opus-5-7"])
        self.assertNotIn("unpriced", DM._store_usage_totals([("claude", priced)], None, now)["24h"]["claude"])
        runs = DM._native_runs([("claude", row)], None, now=now)
        self.assertEqual(runs[0]["_native"]["7d"]["unpriced"], ["claude-opus-5-7"])

    def test_stats_quota(self):
        """Quota and budget texts from the statistics name the unpriced models of each period."""
        state = os.path.join(fx.TMP, "quota")
        rows = [fx.session_row("a", "session", "claude-opus-5-7", -60, 10),
                fx.session_row("b", "session", "claude-opus-5-8", -3 * 86400, 10),
                fx.session_row("c", "session", "claude-opus-5-9", -60, 10, est_usd=2.0)]
        fx.write_jsonl(os.path.join(state, "session-stats.jsonl"), rows)
        stats = provider_quota._collect_local_stats_usage(state, config={}, now=time.time())["claude"]
        self.assertEqual(stats["unpriced_24h"], ["claude-opus-5-7"])
        self.assertEqual(stats["unpriced_7d"], ["claude-opus-5-7", "claude-opus-5-8"])
        config = {"provider_quotas": {"budgets": {"claude": {"daily_usd_budget": 10}}}}
        self.assertIn("24h USD: 2.00/10.00 (no price: claude-opus-5-7)", json.dumps(provider_quota._probe_budget_fallback("claude", stats, config=config)))
        config = {"provider_quotas": {"budgets": {"claude": {"weekly_usd_budget": 10}}}}
        self.assertIn("7d USD: 2.00/10.00 (no price: claude-opus-5-7, claude-opus-5-8)", json.dumps(provider_quota._probe_budget_fallback("claude", stats, config=config)))
        quota = provider_quota.probe_provider_quota("claude", state_dir=state, config={}, _overrides={})
        self.assertIn("no price: claude-opus-5-7, claude-opus-5-8", quota["detail"])

    def test_quota_lines(self):
        """The quota card shows the unpriced names beside each amount."""
        view = api_panels._quota_view({"status": "unknown", "used_24h_usd": 0.0, "used_7d_usd": 3.0,
                                       "used_24h_unpriced": ["x"], "used_7d_unpriced": ["y"]})
        self.assertIn("(no price: x)", view["details"][0])
        self.assertIn("($3.00 + no price: y)", view["details"][1])

    def test_known_quota_line(self):
        """A known quota line names unpriced models with and without an amount."""
        q = {"status": "ok", "remaining_pct": 50, "used_7d_tokens": 100, "used_7d_usd": 0.0, "used_7d_unpriced": ["x"]}
        self.assertIn("7d: 100 (no price: x)", api_panels._quota_view(q)["details"])
        q["used_7d_usd"] = 3.0
        self.assertIn("7d: 100 ($3.00 + no price: x)", api_panels._quota_view(q)["details"])

    def test_budget_line_with_only_unpriced_use(self):
        """A budget line with only unpriced use shows the names instead of a zero amount."""
        stats = dict(tokens_24h=5, tokens_7d=5, usd_24h=0.0, usd_7d=0.0, unpriced_7d=["x"])
        config = {"provider_quotas": {"budgets": {"claude": {"weekly_usd_budget": 10}}}}
        detail = provider_quota._probe_budget_fallback("claude", stats, config=config)["detail"]
        self.assertIn("7d USD: no price: x, budget 10.00", detail)
        self.assertNotIn("0.00/", detail)

    def test_budget_line_with_less_than_a_cent(self):
        """A budget line with less than a cent of priced use shows the names, not a zero amount."""
        stats = dict(tokens_24h=5, tokens_7d=5, usd_24h=0.0, usd_7d=0.001, unpriced_7d=["x"])
        config = {"provider_quotas": {"budgets": {"claude": {"weekly_usd_budget": 10}}}}
        detail = provider_quota._probe_budget_fallback("claude", stats, config=config)["detail"]
        self.assertIn("7d USD: no price: x, budget 10.00", detail)
        self.assertNotIn("0.00/", detail)

    def test_task_labels(self):
        """The task token label adds the unpriced names to the estimate."""
        for usd, names, text in ((0.0, ["x"], " (~no price: x)"), (2.0, ["x"], " (~$2.00 + no price: x)"), (2.0, None, " (~$2.00)")):
            item = {"tokens_total": 10, "tokens_est_usd": usd, "tokens_source": "ledger"}
            if names:
                item["tokens_unpriced"] = names
            self.assertTrue(api_panels._task_view(item)["tokens"]["label"].endswith(text), text)

    def test_applied_to_item(self):
        """The unpriced names of a task's usage are copied to its list item."""
        item = {}
        task_tokens._apply_task_usage(item, {"tokens_unpriced": ["x"]})
        self.assertEqual(item["tokens_unpriced"], ["x"])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])

#!/usr/bin/env python3
"""Live A/B token benchmark: the same scripted tasks with (arm B) and without (arm A) the Session Master Kit.

A synthetic fixture project is built in a temp dir. Arm A = the fixture as is. Arm B = the fixture plus the kit
(`master.py install`, the Claude hooks merged into .claude/settings.json, optional handover/hard-rules docs imported by CLAUDE.md).
Each run is one headless `claude -p` call (fresh copy of the fixture, no session persistence, only project/local settings so
the user's own hooks and memory do not leak in). Numbers come from claude's own JSON result (usage, total_cost_usd, num_turns).

Needs Python 3.8+, the `claude` CLI and (for real runs) a logged-in account. `--dry-run` calls nothing and costs nothing.
Examples:
  python3 -I benchmark/live_ab.py --dry-run
  python3 -I benchmark/live_ab.py --model haiku --tasks 2 --repeats 1 --max-usd 0.50
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KIT_ROOT = os.path.dirname(HERE)
KIT_MASTER = os.path.join(KIT_ROOT, "session-master-kit", "master.py")
KIT_TEMPLATES = os.path.join(KIT_ROOT, "session-master-kit", "templates")

# Rough per-run cost (USD) used ONLY for the pre-run estimate and the first stop check; after a run the observed maximum is used.
EST_USD_PER_RUN = {"haiku": 0.06, "sonnet": 0.25, "opus": 0.80, "fable": 1.00}
LEAK_ENV_PREFIXES = ("SESSION_MASTER", "MASTER_", "REREAD_GUARD", "CONTEXT_CAP", "CLAUDE_RAG", "CLAUDE_PROJECT_DIR",
                     "CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH")
# Host-project prefixes to strip as well: comma-separated, e.g. BENCH_EXTRA_ENV_PREFIXES="MYAPP_,BUILD_".
EXTRA_ENV_PREFIXES = tuple(p.strip() for p in os.environ.get("BENCH_EXTRA_ENV_PREFIXES", "").split(",") if p.strip())
ALLOWED_TOOLS = "Bash,Read,Edit,Write,Grep,Glob"
DEC = {"cost_usd": 4, "wall_s": 1}  # decimals per report column (default 0)


def default_bench_dir():
    """Return the per-user folder for benchmark results, outside the kit checkout (same rule as offline.py).

    $SESSION_MASTER_BENCH_DIR, else $XDG_CACHE_HOME/session-master-kit/bench, else ~/.cache/session-master-kit/bench.
    """
    env = os.environ.get("SESSION_MASTER_BENCH_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "session-master-kit", "bench")


# ---------------------------------------------------------------- fixture
def _catalog_py():
    """Return the source of shop/catalog.py: a tax constant, two helpers and 90 near-identical product functions."""
    lines = ['"""Product catalog (generated fixture)."""', "", "TAX_RATE = 0.20", "", "",
             "def gross(net):", '    """Net price plus tax."""', "    return round(net * (1 + TAX_RATE), 2)", "", "",
             "def bulk_label(quantity):", '    """Display label only; the discount maths lives in pricing.py."""',
             "    return 'bulk' if quantity >= 10 else 'single'", ""]
    names = ["anvil", "barrel", "candle", "dagger", "emblem", "flask", "goblet", "hammer", "ingot", "javelin", "kettle", "lantern"]
    for i in range(1, 91):
        nm = names[i % len(names)]
        lines += ["", "def product_%03d():" % i,
                  '    """%s variant %d."""' % (nm.capitalize(), i),
                  "    return {",
                  "        'sku': 'SKU-%03d'," % i,
                  "        'name': '%s %d'," % (nm, i),
                  "        'net': %d.%02d," % (5 + i % 40, (i * 7) % 100),
                  "        'stock': %d," % (i * 3 % 50),
                  "    }", ""]
    lines += ["", "def all_products():", "    return [" + ", ".join("product_%03d()" % i for i in range(1, 91)) + "]", ""]
    return "\n".join(lines)


FIXTURE_FILES = {
    "README.md": "# Shop fixture\n\nTiny shop library used as a benchmark fixture. Run tests with `python3 -m unittest discover -s tests`.\n",
    "docs/ARCHITECTURE.md": (
        "# Architecture\n\n## Modules\n\n- `shop/catalog.py` product definitions and the tax rate.\n"
        "- `shop/pricing.py` price rules (bulk discounts, coupons).\n- `shop/cart.py` the cart.\n"
        "- `shop/store.py` persistence: the `JsonStore` class writes orders to a JSON file, default file name `orders.json`.\n\n"
        "## Rules\n\n- Money is rounded to 2 decimals at the edges only.\n- Pricing never imports the cart.\n"),
    "docs/CHANGELOG.md": "# Changelog\n\n- 1.2 coupons\n- 1.1 bulk discounts\n- 1.0 first release\n",
    "shop/__init__.py": "",
    "shop/pricing.py": (
        '"""Price rules."""\n\n\ndef apply_bulk_discount(quantity, unit_price):\n'
        '    """Return the line total after the bulk discount (10+ items: 5 %, 50+ items: 10 %)."""\n'
        "    total = quantity * unit_price\n    if quantity >= 50:\n        return round(total * 0.90, 2)\n"
        "    if quantity >= 10:\n        return round(total * 0.95, 2)\n    return round(total, 2)\n\n\n"
        "def apply_coupon(total, code):\n    \"\"\"Coupons: SAVE5 takes 5 off, HALF takes half off.\"\"\"\n"
        "    if code == 'SAVE5':\n        return max(0.0, total - 5)\n    if code == 'HALF':\n        return round(total / 2, 2)\n    return total\n"),
    "shop/cart.py": (
        '"""Shopping cart."""\nfrom shop.pricing import apply_bulk_discount, apply_coupon\n\n\nclass Cart:\n'
        "    def __init__(self):\n        self.lines = []\n        self.coupon = None\n\n"
        "    def add(self, sku, quantity, unit_price):\n        self.lines.append((sku, quantity, unit_price))\n\n"
        "    def total(self):\n        total = sum(apply_bulk_discount(q, p) for _, q, p in self.lines)\n"
        "        return apply_coupon(total, self.coupon) if self.coupon else round(total, 2)\n"),
    "shop/store.py": (
        '"""Persistence."""\nimport json\n\n\nclass JsonStore:\n    def __init__(self, path="orders.json"):\n'
        "        self.path = path\n\n    def save(self, orders):\n        with open(self.path, 'w') as f:\n"
        "            json.dump(orders, f)\n\n    def load(self):\n        with open(self.path) as f:\n"
        "            return json.load(f)\n"),
    "tests/__init__.py": "",
    "tests/test_shop.py": (
        "import unittest\n\nfrom shop.cart import Cart\nfrom shop.catalog import TAX_RATE, all_products, gross\n\n\n"
        "class ShopTest(unittest.TestCase):\n    def test_gross(self):\n"
        "        self.assertEqual(gross(100.0), round(100.0 * (1 + TAX_RATE), 2))\n\n"
        "    def test_catalog(self):\n        self.assertEqual(len(all_products()), 90)\n\n"
        "    def test_bulk(self):\n        c = Cart()\n        c.add('a', 10, 2.0)\n        self.assertEqual(c.total(), 19.0)\n\n\n"
        "if __name__ == '__main__':\n    unittest.main()\n"),
    "CLAUDE.md": "# Shop fixture\n\nSmall Python library (shop/), tests in tests/, docs in docs/. Keep answers short.\n",
}


def build_fixture(dst):
    """Write the synthetic shop project (FIXTURE_FILES plus the generated catalog module) into the directory `dst`."""
    for rel, text in FIXTURE_FILES.items():
        p = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
    with open(os.path.join(dst, "shop", "catalog.py"), "w", encoding="utf-8") as f:
        f.write(_catalog_py())


def clean_env():
    """Return a copy of os.environ without kit, Claude session and BENCH_EXTRA_ENV_PREFIXES variables, so a benchmark run starts clean."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(LEAK_ENV_PREFIXES + EXTRA_ENV_PREFIXES)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def merge_hooks(settings_path, project, token_hooks=True):
    """Merge templates/hooks.claude.example.json into the fixture's .claude/settings.json; drop hooks whose script is missing."""
    with open(os.path.join(KIT_TEMPLATES, "hooks.claude.example.json"), encoding="utf-8") as f:
        hooks = json.load(f)["hooks"]
    if token_hooks:  # the token-relevant hooks that the example file leaves out
        hooks.setdefault("PostToolUse", []).extend([
            {"matcher": "Bash|Read", "hooks": [{"type": "command",
                "command": 'python3 -I "$CLAUDE_PROJECT_DIR/session-master-kit/master.py" post-hook', "timeout": 5}]},
            {"matcher": "Read", "hooks": [{"type": "command",
                "command": 'python3 -I "$CLAUDE_PROJECT_DIR/session-master-kit/reread-guard-hook.py"', "timeout": 5}]}])
    kept, dropped = {}, []
    for event, groups in hooks.items():
        for g in groups:
            hs = []
            for h in g["hooks"]:
                m = re.search(r"session-master-kit/([A-Za-z0-9_.-]+\.py)", h.get("command", ""))
                if m and not os.path.isfile(os.path.join(project, "session-master-kit", m.group(1))):
                    dropped.append(m.group(1))
                    continue
                hs.append(h)
            if hs:
                kept.setdefault(event, []).append(dict(g, hooks=hs))
    os.makedirs(os.path.dirname(settings_path), exist_ok=True)
    settings = {}
    if os.path.isfile(settings_path):
        with open(settings_path, encoding="utf-8") as f:
            settings = json.load(f)
    settings["hooks"] = kept
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    return sorted(set(dropped))


def install_kit(project, kit_docs=True, token_hooks=True):
    """Arm B: kit installed into the fixture + hooks + (optionally) handover and hard rules loaded by CLAUDE.md."""
    r = subprocess.run([sys.executable, "-I", KIT_MASTER, "install", project], cwd=project, env=clean_env(),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError("kit install failed: " + r.stdout[-500:])
    with open(os.path.join(project, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
        json.dump({"state_dir": ".sm-state"}, f)
    dropped = merge_hooks(os.path.join(project, ".claude", "settings.json"), project, token_hooks)
    if kit_docs:
        os.makedirs(os.path.join(project, "docs"), exist_ok=True)
        shutil.copy(os.path.join(KIT_TEMPLATES, "starter", "docs", "hard-rules.md"), os.path.join(project, "docs", "hard-rules.md"))
        shutil.copy(os.path.join(KIT_TEMPLATES, "handover-template.md"), os.path.join(project, "docs", "handover.md"))
        with open(os.path.join(project, "CLAUDE.md"), "a", encoding="utf-8") as f:
            f.write("\n@docs/handover.md\n@docs/hard-rules.md\n")
    return dropped


# ---------------------------------------------------------------- tasks and success checks
def _py(project, code):
    """Run the Python source `code` inside `project` and return True when it exits with status 0."""
    r = subprocess.run([sys.executable, "-c", code], cwd=project, env=clean_env(), stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
    return r.returncode == 0


def _tests_pass(project):
    """Run the fixture's unittest suite and return True when it passes."""
    r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=project, env=clean_env(),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
    return r.returncode == 0


def _read(project, rel):
    """Return the UTF-8 text of the file `rel` below `project`."""
    with open(os.path.join(project, rel), encoding="utf-8") as f:
        return f.read()


def check_find(project, answer):
    """Succeed when the answer names the module and function that compute the bulk discount."""
    return "pricing.py" in answer and "apply_bulk_discount" in answer


def check_tax(project, answer):
    """Succeed when TAX_RATE is 0.25 in the catalog module and the unit tests still pass."""
    code = ("from shop.catalog import TAX_RATE\n"
            "assert abs(TAX_RATE - 0.25) < 1e-9\n")
    return _py(project, code) and _tests_pass(project)


def check_shipping(project, answer):
    """Succeed when total_with_shipping adds 7.5 below the free-shipping threshold and nothing above it, and the tests pass."""
    code = ("from shop.cart import Cart, total_with_shipping\n"
            "c = Cart(); c.add('a', 1, 10.0)\n"
            "assert abs(total_with_shipping(c) - (c.total() + 7.5)) < 1e-6\n"
            "d = Cart(); d.add('b', 1, 150.0)\n"
            "assert abs(total_with_shipping(d) - d.total()) < 1e-6\n")
    return _py(project, code) and _tests_pass(project)


def check_docs(project, answer):
    """Succeed when the answer names the persistence module and its default data file."""
    return "store.py" in answer and "orders.json" in answer


TASKS = [
    {"id": "find-function", "check": check_find,
     "prompt": "Which function in this project computes the bulk discount for a cart line? Answer in one line as FOUND: <file>:<function>. Do not change any file."},
    {"id": "change-tax", "check": check_tax,
     "prompt": "In this project change the default tax rate TAX_RATE from 0.20 to 0.25, run the unit tests (python3 -m unittest discover -s tests -t .) and tell me in one line whether they pass."},
    {"id": "add-shipping", "check": check_shipping,
     "prompt": "Add a function total_with_shipping(cart, free_over=100.0, shipping=7.5) to shop/cart.py. It returns cart.total() plus the shipping cost, "
               "except when cart.total() is at least free_over (then no shipping is added). Run the unit tests and tell me in one line whether they pass."},
    {"id": "read-docs", "check": check_docs,
     "prompt": "According to the project docs, which module owns persistence and what is the default data file name? Answer in one line. Do not change any file."},
]


# ---------------------------------------------------------------- running claude
def claude_cmd(prompt, model, budget):
    """Return the argv of one non-interactive `claude -p` run (JSON output, no session persistence, per-run USD budget)."""
    return ["claude", "-p", prompt, "--output-format", "json", "--model", model, "--permission-mode", "acceptEdits",
            "--allowedTools", ALLOWED_TOOLS, "--no-session-persistence", "--setting-sources", "project,local",
            "--max-budget-usd", "%.2f" % budget]


def parse_result(stdout):
    """claude --output-format json: one object (or a list of events whose last `result` event is the summary)."""
    data = json.loads(stdout)
    if isinstance(data, list):
        data = [d for d in data if isinstance(d, dict) and d.get("type") == "result"][-1]
    return data


def run_once(project, prompt, model, budget, timeout):
    """Run one claude prompt in `project` and return its wall time, token usage, cost and answer.

    An unparsable result yields {"ok": False, "error": ..., "wall_s": ...}. A timeout raises subprocess.TimeoutExpired.
    """
    t0 = time.time()
    r = subprocess.run(claude_cmd(prompt, model, budget), cwd=project, env=clean_env(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
    wall = time.time() - t0
    try:
        d = parse_result(r.stdout)
    except (ValueError, IndexError):
        return {"ok": False, "error": "unparsable output (exit %d): %s" % (r.returncode, (r.stderr or r.stdout)[-300:]), "wall_s": wall}
    u = d.get("usage") or {}
    return {"ok": not d.get("is_error"), "answer": d.get("result") or "", "wall_s": wall,
            "input": int(u.get("input_tokens") or 0), "cache_creation": int(u.get("cache_creation_input_tokens") or 0),
            "cache_read": int(u.get("cache_read_input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
            "cost_usd": float(d.get("total_cost_usd") or 0.0), "turns": int(d.get("num_turns") or 0),
            "api_ms": int(d.get("duration_api_ms") or 0), "subtype": d.get("subtype")}


# ---------------------------------------------------------------- report
def _agg(vals, dec=0):
    """mean (min, max) with a fixed number of decimals."""
    if not vals:
        return "-"
    f = "{:,.%df}" % dec
    return "%s (%s-%s)" % (f.format(sum(vals) / float(len(vals))), f.format(min(vals)), f.format(max(vals)))


def _n(x):
    """Format a number with thousands separators, without decimals from 100 upwards, otherwise with one."""
    return "{:,.0f}".format(x) if abs(x) >= 100 else "{:,.1f}".format(x)


def render(runs, meta):
    """Return the Markdown report: per-arm means (min-max) for all tasks and for each task, plus the list of failed runs."""
    L = ["# Live A/B token benchmark", "",
         "Model %s, %d tasks x %d repeats x 2 arms = %d runs, fixture = synthetic shop library (%s). Numbers are `measured` (claude's own usage and total_cost_usd)."
         % (meta["model"], meta["tasks"], meta["repeats"], len(runs), "kit docs in arm B" if meta["kit_docs"] else "no kit docs"), ""]
    L.append("Kit version in arm B: %s. Hooks dropped (script missing): %s." % (meta.get("kit_version", "?"), ", ".join(meta.get("dropped", [])) or "none"))
    L.append("Total cost of this benchmark: $%.4f (budget $%.2f). Small N, one model: treat differences below ~15 %% as noise." % (meta["spent"], meta["max_usd"]))
    L.append("Success counts every run started: a timeout or an unreadable result is a failed run. The other cells are mean (min-max) over the runs that returned usage.")
    L.append("")
    fields = [("input", "input"), ("cache_creation", "cache creation"), ("cache_read", "cache read"), ("output", "output"),
              ("cost_usd", "cost USD"), ("turns", "turns"), ("wall_s", "wall s")]
    for scope, rs in [("All tasks", runs)] + [("Task " + t, [r for r in runs if r["task"] == t]) for t in meta["task_ids"]]:
        L.append("## %s" % scope)
        L.append("")
        L.append("| Arm | Runs | Success | " + " | ".join(lab for _, lab in fields) + " |")
        L.append("|---|---:|---:|" + "|".join("---:" for _ in fields) + "|")
        for arm, lab in (("A", "A no kit"), ("B", "B kit")):
            started = [r for r in rs if r["arm"] == arm]
            if not started:
                L.append("| %s | 0 | - |" % lab + " - |" * len(fields))
                continue
            # A run with an error has no usage numbers but still counts as started and failed; leaving it out would raise the success rate.
            ar = [r for r in started if r.get("ok") is not None and "error" not in r]
            succ = sum(1 for r in ar if r.get("success"))
            L.append("| %s | %d | %d/%d | " % (lab, len(started), succ, len(started)) + " | ".join(_agg([r[k] for r in ar], DEC.get(k, 0)) for k, _ in fields) + " |")
        a = [r for r in rs if r["arm"] == "A" and "error" not in r]
        b = [r for r in rs if r["arm"] == "B" and "error" not in r]
        if a and b:
            ta = sum(r["input"] + r["cache_creation"] + r["cache_read"] + r["output"] for r in a) / float(len(a))
            tb = sum(r["input"] + r["cache_creation"] + r["cache_read"] + r["output"] for r in b) / float(len(b))
            ca = sum(r["cost_usd"] for r in a) / float(len(a))
            cb = sum(r["cost_usd"] for r in b) / float(len(b))
            L.append("")
            L.append("Mean total tokens A %s vs B %s (B %+.1f %%); mean cost A $%.4f vs B $%.4f (B %+.1f %%)."
                     % (_n(ta), _n(tb), (tb - ta) * 100.0 / max(ta, 1), ca, cb, (cb - ca) * 100.0 / max(ca, 1e-9)))
        L.append("")
    errs = [r for r in runs if "error" in r]
    if errs:
        L.append("Runs with errors: %d (%s)" % (len(errs), "; ".join("%s/%s/%d: %s" % (r["task"], r["arm"], r["repeat"], r["error"][:80]) for r in errs)))
    return "\n".join(L) + "\n"


def main(argv=None):
    """Command-line entry point: run the scripted tasks with and without the kit under a hard USD budget and write the report.

    Returns the process exit status (2 when the claude CLI is missing).
    """
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", default="haiku", help="claude --model value (default haiku)")
    ap.add_argument("--tasks", type=int, default=2, help="number of scripted tasks to run, 1..%d (first N)" % len(TASKS))
    ap.add_argument("--repeats", type=int, default=1, help="repeats per task and arm")
    ap.add_argument("--max-usd", type=float, default=0.50, help="hard stop: no run starts when spent + projected next run would exceed this")
    ap.add_argument("--est-usd-per-run", type=float, default=0.0, help="override the per-run estimate (USD)")
    ap.add_argument("--timeout", type=int, default=300, help="seconds per run")
    ap.add_argument("--no-kit-docs", action="store_true", help="arm B without handover/hard-rules docs in CLAUDE.md (hooks and skills only)")
    ap.add_argument("--no-token-hooks", action="store_true", help="arm B with only the hooks of the template (no post-hook/reread-guard)")
    ap.add_argument("--out", default=os.path.join(default_bench_dir(), "results"),
                    help="result directory (default: <bench dir>/results, see SESSION_MASTER_BENCH_DIR)")
    ap.add_argument("--keep", action="store_true", help="keep the temp fixture dirs")
    ap.add_argument("--dry-run", action="store_true", help="build the fixtures, print the plan and the estimate, call nothing")
    args = ap.parse_args(argv)

    n_tasks = max(1, min(args.tasks, len(TASKS)))
    tasks = TASKS[:n_tasks]
    runs_total = n_tasks * args.repeats * 2
    est_run = args.est_usd_per_run or EST_USD_PER_RUN.get(args.model, 0.50)
    est_total = est_run * runs_total
    print("plan: %d tasks x %d repeats x 2 arms = %d runs, model %s" % (n_tasks, args.repeats, runs_total, args.model))
    print("estimated cost (estimate, %.2f USD per run): %.2f USD; budget %.2f USD%s" % (
        est_run, est_total, args.max_usd, "  -> estimate EXCEEDS budget, the run will stop early" if est_total > args.max_usd else ""))
    if not args.dry_run and shutil.which("claude") is None:
        print("claude CLI not found on PATH", file=sys.stderr)
        return 2

    root = tempfile.mkdtemp(prefix="smk-bench-")
    try:
        base_a = os.path.join(root, "base-A")
        base_b = os.path.join(root, "base-B")
        build_fixture(base_a)
        build_fixture(base_b)
        dropped = install_kit(base_b, kit_docs=not args.no_kit_docs, token_hooks=not args.no_token_hooks)
        with open(os.path.join(KIT_ROOT, "session-master-kit", "VERSION"), encoding="utf-8") as f:
            kit_version = f.read().strip()
        print("fixtures built in %s (kit %s in arm B; hooks dropped: %s)" % (root, kit_version, ", ".join(dropped) or "none"))
        if args.dry_run:
            for t in tasks:
                for rep in range(args.repeats):
                    for arm in ("A", "B") if rep % 2 == 0 else ("B", "A"):
                        print("  would run task %s repeat %d arm %s: %s" % (t["id"], rep + 1, arm, " ".join(claude_cmd(t["prompt"][:40] + "...", args.model, args.max_usd))))
            return 0
        runs, spent, seq = [], 0.0, 0
        stopped = None
        for t in tasks:
            for rep in range(args.repeats):
                for arm in ("A", "B") if rep % 2 == 0 else ("B", "A"):
                    observed = [r["cost_usd"] for r in runs if "error" not in r]
                    projected = max(observed) if observed else est_run
                    if spent + projected > args.max_usd:
                        stopped = "budget: spent %.4f + projected %.4f > %.2f" % (spent, projected, args.max_usd)
                        break
                    seq += 1
                    proj = os.path.join(root, "run-%02d-%s" % (seq, arm))
                    shutil.copytree(base_a if arm == "A" else base_b, proj)
                    print("run %d/%d task %s repeat %d arm %s ..." % (seq, runs_total, t["id"], rep + 1, arm), flush=True)
                    try:
                        res = run_once(proj, t["prompt"], args.model, max(0.05, args.max_usd - spent), args.timeout)
                    except subprocess.TimeoutExpired:
                        res = {"ok": False, "error": "timeout after %ds" % args.timeout, "wall_s": float(args.timeout)}
                    rec = {"task": t["id"], "arm": arm, "repeat": rep + 1}
                    if "error" in res:
                        rec.update(res)
                    else:
                        answer = res.pop("answer")
                        try:
                            success = bool(res["ok"] and t["check"](proj, answer))
                        except Exception:
                            success = False
                        rec.update(res)
                        rec.update(success=success, answer_chars=len(answer))
                        spent += res["cost_usd"]
                        print("   success=%s cost=$%.4f turns=%d tokens in/cc/cr/out=%d/%d/%d/%d wall=%.0fs" % (
                            success, res["cost_usd"], res["turns"], res["input"], res["cache_creation"], res["cache_read"], res["output"], res["wall_s"]))
                    runs.append(rec)
                if stopped:
                    break
            if stopped:
                break
        meta = {"model": args.model, "tasks": n_tasks, "repeats": args.repeats, "max_usd": args.max_usd, "spent": spent,
                "kit_docs": not args.no_kit_docs, "token_hooks": not args.no_token_hooks, "kit_version": kit_version,
                "dropped": dropped, "task_ids": [t["id"] for t in tasks], "stopped": stopped,
                "python": sys.version.split()[0], "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
        os.makedirs(args.out, exist_ok=True)
        stem = "live-%s-%s" % (re.sub(r"[^A-Za-z0-9._-]", "_", args.model), datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        with open(os.path.join(args.out, stem + ".json"), "w", encoding="utf-8") as f:
            json.dump({"meta": meta, "runs": runs}, f, indent=2, sort_keys=True)
        md = render(runs, meta)
        if stopped:
            md += "\nSTOPPED EARLY: %s\n" % stopped
        with open(os.path.join(args.out, stem + ".md"), "w", encoding="utf-8") as f:
            f.write(md)
        print(md)
        print("total cost $%.4f; wrote %s.{md,json}" % (spent, os.path.join(args.out, stem)))
        return 0
    finally:
        if args.keep:
            print("kept " + root)
        else:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

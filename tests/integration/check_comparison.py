"""End-to-end report windows and offline synthetic benchmark checks."""
import json
from pathlib import Path
import sys

import itlib


def report():
	"""An exact match crossing midnight belongs to the first period only."""
	project = itlib.temp_project("comparison")
	state = Path(project) / "state"
	state.mkdir()
	path = state / "ledger.jsonl"
	env = itlib.env_for(project, SESSION_MASTER_DIR=str(state), CLAUDE_MASTER_DIR=str(state), MASTER_LEDGER_FILE=str(path))
	stats = [
		dict(start="2025-03-01T23:58:00Z", duration_s=180, kind="agent", agent_id="first", fresh=100, base_context=25, peak_context=120),
		dict(start="2025-03-02T01:00:00+01:00", kind="agent", agent_id="second", input=30, output=10, peak_context=50),
		dict(start="2025-03-03T00:00:00Z", kind="session", fresh=999),
	]
	ledger = [
		dict(time="2025-03-02T00:01:00Z", kind="code", agent_id="first", tokens=999),
		dict(time="2025-03-02T00:02:00Z", kind="code", agent_id="second", tokens=999),
		dict(time="2025-03-02T01:00:00Z", kind="code", agent_id="third", tokens=60),
		dict(time="2025-03-01T00:00:00Z", kind="docs", tokens=20),
	]
	(state / "session-stats.jsonl").write_text("".join(json.dumps(r) + "\n" for r in stats), encoding="utf-8")
	fixture = itlib.tkit.load_path("ledger_fixture", str(Path(itlib.ROOT) / "tests/ledger_fixture.py"))
	fixture.add_runs(path, ledger)
	cmd = [sys.executable, "-I", "session-master-kit/master.py", "report", "--baseline", "2025-03-01..2025-03-02", "--current"]
	code, out = itlib.run(cmd + ["2025-03-02..2025-03-03"], env=env, cwd=project)
	assert code == 0 and "999" not in out, out
	for line in ("code | baseline | 1 | 0 | 100 | 100 | - | 25 (1) | 120 (1)",
	             "code | current | 1 | 1 | 100 | 50.0 | -50% | - | 50 (1)",
	             "docs | current | 0 | 0 | 0 | - | - | - | -"):
		assert line in out, out
	for span in ("2025-03-01..2025-03-03", "invalid", "2025-03-02..2025-03-02"):
		code, out = itlib.run(cmd + [span], env=env, cwd=project)
		assert code == 2 and "usage:" in out, out
	return "7 input rows, 2 periods, 3 invalid ranges refused"


def benchmark():
	"""Run both sides on the checkout to test hits, counts and timings without speed gates."""
	script = Path(itlib.ROOT) / "benchmark/compare.py"
	kit = str(Path(itlib.temp_project()) / "session-master-kit")
	code, out = itlib.run([sys.executable, "-I", str(script), kit, kit, "--repeats", "2"], cwd=itlib.TMP)
	assert not code, out
	data = json.loads(out)
	for name in ("baseline", "current"):
		row = data[name]
		assert row["hits"] == data["queries"] == 2 and row["lookup_tokens_estimate"] > 0, row
		for key in ("cold_hook", "index", "warm_hook", "lookup", "snapshot"):
			assert row["medians_ms"][key]["n"] == (1 if key in ("cold_hook", "index") else 2), row
	assert data["hit_change"] == 0, data
	return "2 synthetic projects, 4 lookup hits, 5 scenarios per project"


CHECKS = [("report_cohorts", itlib.wrap(report)), ("benchmark_compare", itlib.wrap(benchmark))]

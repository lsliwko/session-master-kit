"""Check the provider allowance across four separate dashboard snapshots."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-dash-data-providers")
F = base.F
_row = base._row
_with_budget = base._with_budget


def test_allowance_states_follow_the_budget():
	"""Budget 150000 leaves 8.7 % = low; 140000 leaves 2.1 % = exhausted; a huge budget = 100 % ok; no budget = no allowance."""
	for budget, pct, status in ((150000, 8.7, "low"), (140000, 2.1, "exhausted"), (1000000000, 100.0, "ok")):
		with _with_budget(budget):
			q = _row(F.fresh_snapshot())["quota"]
		assert (q["remaining_pct"], q["status"]) == (pct, status), (budget, q["remaining_pct"], q["status"])
	with _with_budget(None):
		q = _row(F.fresh_snapshot())["quota"]
	assert q["remaining_pct"] is None and q["status"] == "unknown" and q["source"] == "local-stats", q


if __name__ == "__main__":
	sys.exit(F.run_tests(globals()))

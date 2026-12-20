#!/usr/bin/env python3
"""Offline regressions: a time-only run reports unknown (not 0) tokens, partial totals are marked, one run's seconds count once,
and the task trace keeps runs of one job name apart."""
import os
import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
D = tkit.load_path("dashboard", Path(tkit.kit_path("dashboard", root=ROOT)))
M = D.M
TRACE = M._submod("task_trace")
JOB = "synthetic-job"


def stamp(seconds):
	"""Render a fixture epoch in UTC."""
	return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat()


def _tok(seconds=None, tokens="absent", **extra):
	"""Return one synthetic manual `tokens` event of task 1 (pass agent= for an agent run); TOKENS "absent" leaves the field out."""
	ev = {"kind": "t", "event": "tokens", "id": 1, "ts": stamp(1800000000)}
	if seconds is not None:
		ev["seconds"] = seconds
	if tokens != "absent":
		ev["tokens"] = tokens
	ev.update(extra)
	return ev


def _trace(events, procs):
	"""Return the trace of task 1 for synthetic EVENTS and PROCS without reading any status file."""
	events = [{"kind": "t", "event": "add", "id": 1, "title": "synthetic", "ts": "2030-01-01T09:00:00"}] + events
	with patch.object(TRACE, "_status_last_line", return_value=("", "")):
		return TRACE.trace(1, events=events, procs=procs)


class UsageFactsMissingTokens(unittest.TestCase):
	"""Missing measurements stay unknown; recorded zero and recorded counts keep their value."""

	def test_status_paths_share_one_registry_read(self):
		"""One summary resolves names, IDs and fallback paths with one registry read."""
		from smk.ledger import host, timing
		with tempfile.TemporaryDirectory() as tmp, patch.dict(timing._STATUS_PATHS, clear=True):
			for name, minute in (("new", 1), ("old", 2), ("fallback", 3)):
				Path(tmp, name + ".md").write_text(f"- 2026-01-01 00:0{minute} mark\n", encoding="utf-8")
			rows = [{"kind": "agent", "agent": "job", "agent_id": "alias", "status": n + ".md"} for n in ("old", "new", "missing")]
			rows.append({"kind": "agent", "agent": "other", "status": 1})
			events = [_tok(60, agent=name) for name in ("job", "alias", "fallback")]
			with patch.object(M, "read_procs", return_value=rows) as read, host.read_scope(REPO=tmp, TOOLING={"status_dir": "."}):
				result = M.task_token_summary(events)[1]
				self.assertEqual(result["activity"], [timing.format._epoch("2026-01-01 00:0%d" % n) for n in (1, 1, 3)])
				self.assertEqual(M.task_token_summary(events)[1], result)
				read.assert_called_once_with()
				timing._STATUS_PATHS.clear()
				read.side_effect = OSError("registry unavailable")
				self.assertEqual(M.task_token_summary(events)[1]["activity"], result["activity"][-1:])

	def test_usagefacts_time_only_event_is_unknown_not_zero(self):
		"""A time-only record keeps the numeric shape (0) but the note says unknown and has no model entry."""
		s = M.task_token_summary([_tok(60, model="synthetic-model-1")])[1]
		self.assertEqual((s["tokens"], s["seconds"], s["tokens_known"], s["tokens_missing"], s["models"]), (0, 60, 0, 1, {}))
		note = M.tokens_note(s)
		self.assertIn("tokens unknown", note)
		self.assertNotIn("models:", note)
		self.assertTrue(note.startswith("tokens unknown, agent time: "), note)

	def test_usagefacts_explicit_zero_stays_a_known_total(self):
		"""An explicit zero count is a measurement: plain total, counted as known, listed under its model."""
		s = M.task_token_summary([_tok(30, tokens=0, model="synthetic-model-1")])[1]
		self.assertEqual((s["tokens_known"], s["tokens_missing"], s["models"]), (1, 0, {"synthetic-model-1": 0}))
		self.assertTrue(M.tokens_note(s).startswith("0, agent time: "), M.tokens_note(s))

	def test_usagefacts_partial_total_is_marked_not_complete(self):
		"""One counted and one uncounted record give the exact measured count with a partial marker, and the count stays the numeric sum of the known ones."""
		s = M.task_token_summary([_tok(10, tokens=1500), _tok(10)])[1]
		self.assertEqual((s["tokens"], s["tokens_known"], s["tokens_missing"]), (1500, 1, 1))
		note = M.tokens_note(s)
		self.assertIn("1,500 measured, partial (1 record without count)", note)
		self.assertNotIn("at least", note)
		self.assertNotIn("2k", note)
		complete = M.task_token_summary([_tok(10, tokens=1500)])[1]
		self.assertNotIn("partial", M.tokens_note(complete))

	def test_usagefacts_time_then_measured_run_is_not_partial(self):
		"""A time-only record resolved by a counted record of the same run leaves a complete total; unknown legacy stays partial."""
		run = [_tok(30, run_id="run-a", ts=stamp(1800000600)), _tok(None, tokens=900, run_id="run-a", ts=stamp(1800000700))]
		s = M.task_token_summary(run)[1]
		self.assertEqual((s["tokens"], s["tokens_known"], s["tokens_missing"]), (900, 1, 0))
		self.assertNotIn("partial", M.tokens_note(s))
		other_run = M.task_token_summary(run + [_tok(30, run_id="run-b", ts=stamp(1800009000))])[1]
		self.assertEqual(other_run["tokens_missing"], 1)	# a different run without count is not resolved by run-a
		legacy = M.task_token_summary(run + [_tok(30, ts=stamp(1800009000))])[1]
		self.assertEqual(legacy["tokens_missing"], 1)	# no run id: never matched to a counted run
		unresolved = M.task_token_summary([_tok(30, run_id="run-a")])[1]
		self.assertEqual((unresolved["tokens_known"], unresolved["tokens_missing"]), (0, 1))
		self.assertIn("tokens unknown", M.tokens_note(unresolved))

	def test_usagefacts_time_then_measured_run_counts_seconds_once(self):
		"""A time-only record and the measured record of the same run share one duration; another run adds its own."""
		events = [_tok(100, run_id="run-a", ts=stamp(1800000600)), _tok(100, tokens=700, run_id="run-a", ts=stamp(1800000660)),
		          _tok(50, tokens=300, run_id="run-b", ts=stamp(1800007200))]
		s = M.task_token_summary(events)[1]
		self.assertEqual((s["seconds"], s["tokens"], s["tokens_known"], s["tokens_missing"]), (150, 1000, 2, 0))	# the time-only record is resolved by the counted record of its run
		self.assertEqual(len(s["intervals"]), 2)
		for e in events:
			e["id"] = 2
		untagged = [dict(e, run_id=None) for e in events[:2]]
		self.assertEqual(M.task_token_summary(untagged)[2]["seconds"], 200)	# no run id: never guessed to be the same run

	def test_usagefacts_summary_keeps_older_note_shape_without_counters(self):
		"""A summary dict from before the counters (or the t-tokens fallback) still prints a plain total."""
		old = {"tokens": 2500, "seconds": 0, "agents": set(), "manual": 1, "models": {}}
		self.assertTrue(M.tokens_note(old).startswith("3k (1 manual)"), M.tokens_note(old))

	def test_usagefacts_trace_keeps_runs_of_one_job_name_apart(self):
		"""Two runs of the same job name show their own tokens; an unrecorded run is not given the other run's count."""
		events = [_tok(None, tokens=500, run_id="run-a", model="m-a", agent=JOB), _tok(20, run_id="run-b", agent=JOB)]
		procs = [{"kind": "agent", "agent": JOB, "run_id": "run-a", "tasks": [1], "added": "2030-01-01 10:00"},
		         {"kind": "agent", "agent": JOB, "run_id": "run-b", "tasks": [1], "added": "2030-01-02 10:00", "done": True}]
		t = _trace(events, procs)
		self.assertEqual([(a["run_id"], a["tokens"], a["model"]) for a in t["agents"]], [("run-a", 500, "m-a"), ("run-b", None, "")])
		self.assertIn("no token count recorded for agent synthetic-job", t["missing"])

	def test_usagefacts_trace_leaves_untagged_legacy_events_alone(self):
		"""Events without a run id keep the earlier per-name total; with tagged runs present they are not assigned to any run."""
		legacy = _trace([_tok(None, tokens=400, agent=JOB), _tok(None, tokens=100, agent=JOB)],
		                [{"kind": "agent", "agent": JOB, "run_id": "run-a", "tasks": [1]}])
		self.assertEqual([(a["run_id"], a["tokens"]) for a in legacy["agents"]], [("run-a", 500)])
		mixed = _trace([_tok(None, tokens=400, agent=JOB), _tok(None, tokens=100, run_id="run-a", agent=JOB)],
		               [{"kind": "agent", "agent": JOB, "run_id": "run-a", "tasks": [1]}])
		self.assertEqual(sorted((a["run_id"], a["tokens"]) for a in mixed["agents"]), [("", 400), ("run-a", 100)])

	def test_usagefacts_trace_untagged_count_is_not_given_to_two_runs(self):
		"""One untagged legacy count and two registered runs of the job: neither run gets it, it stays a separate legacy row."""
		procs = [{"kind": "agent", "agent": JOB, "run_id": "run-a", "tasks": [1]}, {"kind": "agent", "agent": JOB, "run_id": "run-b", "tasks": [1]}]
		t = _trace([_tok(None, tokens=400, agent=JOB)], procs)
		self.assertEqual(sorted((a["run_id"], a["tokens"]) for a in t["agents"]), [("", 400), ("run-a", None), ("run-b", None)])

	def test_usagefacts_trace_skips_runs_linked_only_to_other_tasks(self):
		"""A run of the same job registered only for another task is not attached; one with a token event of its own run id is."""
		procs = [{"kind": "agent", "agent": JOB, "run_id": "run-a", "tasks": [1]}, {"kind": "agent", "agent": JOB, "run_id": "run-x", "tasks": [2]}]
		t = _trace([_tok(None, tokens=400, agent=JOB)], procs)
		self.assertEqual([(a["run_id"], a["tokens"]) for a in t["agents"]], [("run-a", 400)])	# a single matching run keeps the legacy count
		t = _trace([_tok(None, tokens=400, agent=JOB, run_id="run-x")], procs)
		self.assertEqual(sorted((a["run_id"], a["tokens"]) for a in t["agents"]), [("run-a", None), ("run-x", 400)])


if __name__ == "__main__":
	unittest.main()

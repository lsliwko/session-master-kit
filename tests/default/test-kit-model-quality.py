#!/usr/bin/env python3
"""model_quality: model normalisation, store path, record validation, per-provider/model summary, routing hint, command line.

Usage: test-kit-model-quality.py [KIT_ROOT] (default: the repository root above this file).
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
import model_quality as mq  # noqa: E402


class TestModelQuality(unittest.TestCase):
    """Behaviour of the quality store and its summaries in a temp project."""

    def setUp(self):
        """Fresh project folder."""
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        scope = patch.dict(os.environ, MASTER_LEDGER_FILE="", MASTER_QUESTIONS_FILE="", MASTER_TASKS_FILE="")
        scope.start()
        self.addCleanup(scope.stop)

    def tearDown(self):
        """Remove the project folder."""
        self.tmp.cleanup()

    def test_normalize_models(self):
        """Strings, dicts, duplicates and empty entries."""
        out = mq.normalize_models("a:m1, m2,a:m1,,", "dflt")
        self.assertEqual([(x["provider"], x["model"]) for x in out], [("a", "m1"), ("dflt", "m2")])
        out = mq.normalize_models([{"provider": "p", "model": "x", "role": "r"}, {"model": ""}, 5], "d")
        self.assertEqual(out, [{"provider": "p", "model": "x", "role": "r"}])
        self.assertEqual(mq.normalize_models(None), [])

    def test_store_path(self):
        """Default, relative and absolute project ledger paths."""
        self.assertEqual(mq._store_path(self.dir), os.path.join(self.dir, "docs/ledger.jsonl"))
        self.assertEqual(mq._store_path(self.dir, {"tooling": {"ledger_file": "q.jsonl"}}), os.path.join(self.dir, "q.jsonl"))
        path = os.path.abspath("q.jsonl")
        self.assertEqual(mq._store_path(self.dir, {"tooling": {"ledger_file": path}}), path)

    def test_load_rejects_bad_lines(self):
        """A missing file gives [], corrupt history stops both writes and reads."""
        from smk.base.errors import KitError
        self.assertEqual(mq.load_records(self.dir), [])
        p = mq._store_path(self.dir)
        os.makedirs(os.path.dirname(p))
        with open(p, "w") as f:
            f.write('\n{bad\n[1]\n{"task_id": "1"}\n')
        with self.assertRaises(KitError):
            mq.load_records(self.dir)
        with self.assertRaises(KitError):
            mq.record_task_outcome(self.dir, "2")

    def test_record_validation(self):
        """Invalid complexity/quality/confidence raise; labels and 'Very High' are normalised."""
        with self.assertRaises(ValueError):
            mq.record_task_outcome(self.dir, "1", complexity="huge")
        with self.assertRaises(ValueError):
            mq.record_task_outcome(self.dir, "1", quality=9)
        with self.assertRaises(ValueError):
            mq.record_task_outcome(self.dir, "1", confidence="sure")
        rec = mq.record_task_outcome(self.dir, 2, models="p:m", complexity="Very High", quality="great", confidence="High",
                                     confidence_note="x" * 400)
        self.assertEqual((rec["complexity"], rec["quality"], rec["confidence"]), ("very_high", 4, "high"))
        self.assertEqual(len(rec["confidence_note"]), 300)
        self.assertEqual(len(mq.load_records(self.dir)), 1)
        self.assertIsNone(mq.record_task_outcome(self.dir, 3)["quality"])
        self.assertEqual([n for n in os.listdir(os.path.dirname(mq._store_path(self.dir))) if n.endswith("lock")], [], "no lock in the project")

    def test_summary_and_hint(self):
        """Averages, per-complexity data, recommended max complexity, notes and the one-line hint."""
        mq.record_task_outcome(self.dir, "1", "p:m", "low", 5, "medium", "n1")
        mq.record_task_outcome(self.dir, "2", "p:m", "high", 4, "high", "n2")
        mq.record_task_outcome(self.dir, "3", "p:m", "very_high", 1, "low", "n2")
        mq.record_task_outcome(self.dir, "4", "q:z", "", None, "", "")
        mq.record_task_outcome(self.dir, "5", [{"model": "nop"}], "low", 3)
        s = mq.summarize_by_provider_and_model(self.dir)
        p = s["by_provider"]["p"]
        self.assertEqual((p["count"], p["avg_quality"], p["recommended_max_complexity"], p["latest_confidence"]), (3, 3.33, "high", "low"))
        self.assertEqual(p["confidence_notes"], ["n1", "n2"])
        self.assertIsNone(s["by_provider"]["q"]["avg_quality"])
        self.assertEqual(s["by_provider"]["q"]["recommended_max_complexity"], "")
        self.assertIn("nop", s["by_model"])
        hint = mq.format_routing_hint(self.dir)
        self.assertTrue(hint.startswith("MODEL QUALITY & CONFIDENCE: p avg 3.3/5 (3 tasks, up to high, conf: low"))
        self.assertNotIn("q avg", hint)
        self.assertEqual(mq.format_routing_hint(self.dir, ["zzz"]), "")
        self.assertEqual(mq.format_routing_hint(self.dir, ["q"]), "")

    def test_hint_unknown_level(self):
        """No level reaches 3 -> 'up to unknown'."""
        mq.record_task_outcome(self.dir, "1", "p:m", "low", 2)
        self.assertIn("up to unknown, conf: unknown", mq.format_routing_hint(self.dir, ["p"]))

    def test_main(self):
        """`record` and `summary [--json]` through main()."""
        old = os.environ.get("SESSION_MASTER_PROJECT_DIR")
        os.environ["SESSION_MASTER_PROJECT_DIR"] = self.dir
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                mq.main(["record", "7", "--models", "p:m", "--quality", "4", "--complexity", "medium"])
            self.assertEqual(json.loads(buf.getvalue())["task_id"], "7")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                mq.main(["summary"])
            self.assertEqual(json.loads(buf.getvalue())["by_provider"]["p"]["count"], 1)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                mq.main(["summary", "--json"])
            self.assertIn("\n", buf.getvalue().strip())
        finally:
            if old is None:
                os.environ.pop("SESSION_MASTER_PROJECT_DIR", None)
            else:
                os.environ["SESSION_MASTER_PROJECT_DIR"] = old


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"])

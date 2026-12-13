#!/usr/bin/env python3
"""Offline checks for dashboard search and session metrics. Uses temporary indexes."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1] / "session-master-kit"


def load(name):
    spec = importlib.util.spec_from_file_location(name, KIT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dashboard = load("dashboard")
sessions = load("session-stats")


class Metrics(unittest.TestCase):
    def analyse(self, events):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in events))
            return sessions.analyse(str(path), "session")

    def test_codex_turns(self):
        events = [{"timestamp": "2026-12-12T10:00:00+01:00", "type": "session_meta"}]
        for kind, stamp in (("task_started", "09:01"), ("task_complete", "09:08"),
                            ("task_started", "10:00"), ("turn_aborted", "10:02")):
            events.append({"timestamp": "2026-12-12T" + stamp + ":00Z", "type": "event_msg",
                           "payload": {"type": kind}})
        row = dashboard._recorded_session_timing(self.analyse(events))
        self.assertEqual(row["start"], "2026-12-12T09:00")
        self.assertEqual(row["duration_s"], 3720)
        self.assertEqual(row["active_s"], 540)
        self.assertEqual(dashboard._active_time(row), "9m")
        events[-1]["payload"] = {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 1}}}
        row = self.analyse(events)
        self.assertEqual(row["requests"], 1)
        self.assertEqual(dashboard._active_time(row), "9m (so far)")

    def test_estimated_and_missing_timing(self):
        events = [{"timestamp": "2026-12-12T" + stamp + ":00Z", "type": "assistant"}
                  for stamp in ("09:00", "09:05", "10:00", "10:01")]
        row = self.analyse(events)
        self.assertEqual(row["duration_s"], 3660)
        self.assertEqual(dashboard._active_time(row), "6m (est.)")
        for row in (self.analyse([]), self.analyse(events[:1]), self.analyse([{"timestamp": "bad"}]),
                    {"duration_s": 240}, {"duration_s": 30, "active_s": 400, "active_basis": "turns"}):
            self.assertEqual(dashboard._active_time(dashboard._recorded_session_timing(row)), "—")

    def test_index_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / ".cache"
            env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), CLAUDE_MASTER_DIR=str(state),
                       CLAUDE_RAG_DIR=str(state / "rag"))
            env.pop("CODE_SEARCH_DB", None)

            def search(tool, *args):
                subprocess.run([sys.executable, "-I", str(KIT / (tool + "-search.py")), *args],
                               env=env, cwd=root, check=True, stdout=subprocess.DEVNULL)

            for tool, filename, op in (("doc", "README.md", "q"), ("code", "PrivateName.java", "hier")):
                source = root / filename
                source.write_text("public class PrivateName {}")
                search(tool, "index")
                search(tool, "index")
                source.write_text("public class EditedName {}")
                updated = source.stat().st_mtime + 10
                os.utime(source, (updated, updated))
                if tool == "code":
                    search(tool, "index")
                search(tool, op, "EditedName")
                source.unlink()
                if tool == "code":
                    search(tool, "index")
                search(tool, op, "UnknownName")

            path = state / "sqlite-metrics.jsonl"
            self.assertNotIn("Name", path.read_text())
            with path.open("a") as f:
                for row in ({"ok": False, "result_count": 0}, {"index": {"reused": "bad"}}, {}):
                    f.write(json.dumps(dict(row, tool="code-search", db="code.sqlite", ms=1)) + "\n")
            with patch.object(dashboard.M, "STATE", str(state)):
                stats = dashboard._collect_sqlite_stats()
            for tool in ("doc-search", "code-search"):
                row = stats["rag_reads"][tool]
                self.assertEqual((row["read_count"], row["matched_reads"], row["empty_reads"]), (2, 1, 1))
                self.assertEqual((row["checks"], row["reused"], row["changed"], row["removed"]), (4, 1, 2, 1))
                self.assertEqual(row["reuse_pct"], 33.3)
                self.assertTrue(row["last_check"] >= row["last_refresh"] > "")
                self.assertGreaterEqual(row["p95_command_ms"], 0)


if __name__ == "__main__":
    unittest.main()

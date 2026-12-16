#!/usr/bin/env python3
"""Offline tests for guard telemetry. Copies kit scripts and assets into a disposable project."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


class GuardSavings(unittest.TestCase):
    """Guard hooks record their savings in the statistics store."""
    def setUp(self):
        """Create an isolated project and state folder for each test."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.kit = self.root / "session-master-kit"
        self.kit.mkdir()
        spec = importlib.util.spec_from_file_location("kitcopy", Path(__file__).resolve().parents[1] / "kitcopy.py")
        kitcopy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kitcopy)
        kitcopy.copy_kit(str(self.kit), str(KIT))	# the whole kit tree (scripts, providers/, assets/, templates/)
        self.env = dict(PATH=os.environ["PATH"], HOME=tmp.name, USERPROFILE=tmp.name, MASTER_NO_STATS="1",
                        SESSION_MASTER_DIR=tmp.name + "/state", CLAUDE_RAG_DIR=tmp.name + "/rag",
                        CONTEXT_CAP_TOKENS="100", REREAD_GUARD_THRESHOLD="2",
                        MASTER_NO_SELF_TEST="1", SMK_QUOTA_CACHE_ONLY="1")
        (self.kit / "session-master-config.json").write_text(json.dumps({"pricing": {"testmodel": {"input": 2}}}))
        self.log = self.root / "state/guard-savings.jsonl"

    def cli(self, script, *args, data=None):
        """Run the kit script SCRIPT with ARGS and DATA as JSON stdin; return stdout."""
        result = subprocess.run([sys.executable, "-I", str(self.kit / script), *args],
                                env=self.env, cwd=self.root, input=json.dumps(data), capture_output=True,
                                text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def totals(self):
        """Return the guard savings totals from `dashboard.py --json`."""
        return json.loads(self.cli("dashboard.py", "--json"))["guard_savings"]

    def test_reread(self):
        """Check: reread."""
        path = self.root / "private-name.md"
        path.write_text("sensitive" * 4)
        event = {"session_id": "private-session", "tool_name": "Read", "tool_input": {"file_path": str(path)},
                 "model": "testmodel", "tool_response": {"file": {"content": path.read_text()}}}
        self.cli("reread-guard-hook.py", data=event)
        self.assertFalse(self.log.exists())
        event["tool_use_id"] = "private-call"
        for _ in range(2):
            self.assertIn("REREAD GUARD", self.cli("reread-guard-hook.py", data=event))
        first = self.totals()
        self.assertEqual((first["reread"], first["potential_tokens"], first["tokens_saved"]), (1, 9, 0))
        self.assertAlmostEqual(first["potential_usd"], 0.000018)
        self.assertEqual(first, self.totals())
        self.assertNotRegex(self.log.read_text(), "sensitive|private|testmodel")
        event.update(model="unknown", tool_use_id="new")
        self.cli("reread-guard-hook.py", data=event)
        self.assertIsNone(self.totals()["potential_usd"])
        saved = self.totals()
        self.assertEqual((saved["reread"], saved["potential_tokens"], saved["tokens_saved"]), (2, 18, 0))
        self.assertIsNone(saved["potential_usd"])

    def test_context(self):
        """Check: context."""
        folder = self.root / "subagents"
        folder.mkdir()
        path = folder / "agent-private.jsonl"
        path.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 120}}}) + "\n")
        event = {"session_id": "private", "transcript_path": str(path)}
        self.assertIn("CONTEXT CAP", self.cli("context-cap-hook.py", data=event))
        self.cli("context-cap-hook.py", data=event)
        self.assertNotIn("private", self.log.read_text())
        self.assertEqual(json.loads(self.log.read_text())["over_cap"], 20)
        totals = self.totals()
        self.assertEqual((totals["context"], totals["tokens_saved"], totals["potential_tokens"]), (1, 0, 0))


if __name__ == "__main__":
    unittest.main()

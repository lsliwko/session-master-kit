#!/usr/bin/env python3
"""Offline tests for guard telemetry. Copies kit scripts and assets into a disposable project."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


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
        tkit.copy_kit(str(self.kit), str(KIT))	# the whole kit tree (scripts, providers/, assets/, templates/)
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
                                text=True, timeout=225)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def rows(self):
        """Return the recorded guard events."""
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_reread(self):
        """A repeated read is recorded once per call, with its price when the model has one."""
        path = self.root / "private-name.md"
        path.write_text("sensitive" * 4)
        event = {"session_id": "private-session", "tool_name": "Read", "tool_input": {"file_path": str(path)},
                 "model": "testmodel", "tool_response": {"file": {"content": path.read_text()}}}
        self.cli("reread-guard-hook.py", data=event)
        self.assertFalse(self.log.exists())
        event["tool_use_id"] = "private-call"
        for _ in range(2):
            self.assertIn("REREAD GUARD", self.cli("reread-guard-hook.py", data=event))
        first = self.rows()
        self.assertEqual({(r["guard"], r["event_id"], r["potential_tokens"]) for r in first}, {("reread", first[0]["event_id"], 9)})
        self.assertAlmostEqual(first[0]["potential_usd"], 0.000018)
        self.assertNotRegex(self.log.read_text(), "sensitive|private|testmodel")
        event.update(model="unknown", tool_use_id="new")
        self.cli("reread-guard-hook.py", data=event)
        last = self.rows()[-1]
        self.assertIsNone(last.get("potential_usd"))
        self.assertEqual(last["potential_tokens"], 9)
        self.assertNotEqual(last["event_id"], first[0]["event_id"])

    def test_context(self):
        """A context overrun is recorded once, without private names."""
        folder = self.root / "subagents"
        folder.mkdir()
        path = folder / "agent-private.jsonl"
        path.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 120}}}) + "\n")
        event = {"session_id": "private", "transcript_path": str(path)}
        self.assertIn("CONTEXT CAP", self.cli("context-cap-hook.py", data=event))
        self.cli("context-cap-hook.py", data=event)
        self.assertNotIn("private", self.log.read_text())
        self.assertEqual([(r["guard"], r["over_cap"]) for r in self.rows()], [("context", 20)])


if __name__ == "__main__":
    unittest.main()

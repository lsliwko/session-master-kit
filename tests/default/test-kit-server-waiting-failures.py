"""Waiting writes taken in at the server start: every result lands in done/, and the failed ones make exactly one inbox post."""
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
from smk.dashboard import server_v3  # noqa: E402


class Files:
    """Stand-in for the state files module of the kit."""
    def write_file(self, path, text):
        """Write TEXT to PATH and create its folder."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")


class WaitingFailures(unittest.TestCase):
    """Failed queued writes are reported in one inbox post."""

    def setUp(self):
        """Give each test its own temporary folder and settings."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        self.posts = []
        fake = types.SimpleNamespace(PC=types.SimpleNamespace(state_files=Files),
                                     M=types.SimpleNamespace(post=lambda sender, text, **kw: self.posts.append((sender, text)) or 1))
        for p in (patch.object(server_v3, "shared", fake), patch.dict(server_v3._STATE, waiting_done=0, waiting_failed=0)):
            p.start()
            self.addCleanup(p.stop)

    def take_in(self, results):
        """Run one queued request per exit code in RESULTS; return their names."""
        names = []
        for i, rc in enumerate(results):
            names.append("%02d-req.json" % i)
            Path(self.folder, names[-1]).write_text(json.dumps({"id": "r%d" % i, "argv": ["t-done", str(i)]}))
        runs = iter({"rc": rc, "out": "", "err": "boom %d\n" % i} for i, rc in enumerate(results))
        with patch.object(server_v3, "run_request", side_effect=lambda req, waiting: (200, next(runs))):
            server_v3._take_in(self.folder, names)
        return names

    def test_state_folder_cannot_be_made(self):
        """A file where the state folder's parent should be: the start report says not writable instead of failing."""
        from smk.ledger import places, store
        Path(self.folder, "file").write_text("x")
        state = os.path.join(self.folder, "file", "state")
        master = types.SimpleNamespace(STATE=state, PROJECT=self.folder, kit_version=lambda: "0", read_lock=lambda: None)
        with patch.object(server_v3, "shared", types.SimpleNamespace(M=master)), \
                patch.object(places, "ledger_path", return_value=os.path.join(self.folder, "no-ledger")), \
                patch.object(store, "_database_for", return_value=None):
            report = server_v3.startup_report()
        self.assertFalse(report["state_writable"])

    def test_one_post_for_all_failures(self):
        """Several failures give one post."""
        names = self.take_in([0, 1, 0, 2])
        self.assertEqual(len(self.posts), 1, self.posts)
        sender, text = self.posts[0]
        self.assertEqual(sender, "smk-server")
        self.assertIn("2 waiting writes failed", text)
        self.assertIn("master.py t-done 1 -> exit 1: boom 1", text)
        self.assertIn("master.py t-done 3 -> exit 2: boom 3", text)
        self.assertNotIn("t-done 0 ", text)
        self.assertEqual(sorted(os.listdir(os.path.join(self.folder, "done"))), names)
        self.assertEqual([n for n in os.listdir(self.folder) if n.endswith(".json")], [])
        self.assertEqual((server_v3._STATE["waiting_done"], server_v3._STATE["waiting_failed"]), (2, 2))

    def test_no_post_when_all_succeed(self):
        """Successful requests give no post."""
        self.take_in([0, 0])
        self.assertEqual(self.posts, [])

    def test_unreadable_request(self):
        """An unreadable request file is reported."""
        Path(self.folder, "00-bad.json").write_text("{broken")
        server_v3._take_in(self.folder, ["00-bad.json"])
        self.assertEqual(len(self.posts), 1)
        self.assertIn("master.py (unreadable) -> exit 2: unreadable waiting request", self.posts[0][1])


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])

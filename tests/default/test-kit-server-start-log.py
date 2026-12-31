"""smk-server start log: every failed start names the cause and the fix in its first line (RESULT ...), a damaged database or a taken
port does not stop the start, and a server that dies right after the start is reported. The startup check is simulated."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.path.insert(0, str(KIT))
import kit_cli  # noqa: E402

REAL_RUN = subprocess.run


class StartLog(unittest.TestCase):
    """cmd_server with a simulated startup check, a simulated launch and a private state folder."""

    def setUp(self):
        """Give each test its own temporary folder and settings."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = os.path.join(temp.name, "state")
        os.makedirs(self.state)
        self.check = (0, {}, "")
        self.launches, self.found, self.launched = [], [None, None], 0
        for p in (patch.object(kit_cli, "installed_master", return_value=str(KIT / "master.py")),
                  patch.object(kit_cli, "_child_env", return_value={}),
                  patch.object(kit_cli.subprocess, "run", side_effect=self.fake_run),
                  patch.object(kit_cli, "cmd_dashboard", side_effect=self.launch),
                  patch.object(kit_cli.ownership, "find", side_effect=lambda *a: self.found.pop(0) if self.found else None),
                  patch.object(kit_cli.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)

    def fake_run(self, argv, **kw):
        """The startup check answers with self.check (exit code, report, stderr); other programs run for real."""
        if argv[0] in ("lsof", "netstat"):	# who holds the port
            return subprocess.CompletedProcess(argv, 0, "COMMAND PID\nholder 4321 TCP 127.0.0.1:8791 LISTENING 4321\n", "")
        if "--startup-check" not in argv:
            return REAL_RUN(argv, **kw)
        rc, report, err = self.check
        rep = {"state": self.state, "state_writable": True, "free_mb": 5000, "ledger": "ledger.jsonl", **report}
        return subprocess.CompletedProcess(argv, rc, "" if rc and not report else json.dumps(rep) + "\n", err)

    def launch(self, args):
        """Record a launch instead of starting a server."""
        self.launches.append(args)
        return self.launched

    def start(self, *args):
        """Run one start; return (exit code, start log text)."""
        with patch("sys.stderr"), patch("sys.stdout"):
            code = kit_cli.cmd_server(["--dir", self.state, "--quiet", *args])
        folder = os.path.join(self.state, "server-start")
        logs = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        return code, (Path(folder, logs[-1]).read_text(encoding="utf-8") if logs else "")

    def failed(self, words, *, report=None, rc=0, err=""):
        """Start with the given startup report and expect a failure that contains WORDS."""
        self.check = (rc, report or {}, err)
        code, log = self.start()
        head = log.splitlines()[0] if log else ""
        self.assertEqual(code, 1, log)
        self.assertTrue(head.startswith("RESULT failed: ") and " -- " in head, head)
        self.assertIn(words, head)
        self.assertEqual(self.launches, [], "a failed check never launches the server")

    def test_old_python(self):
        """A Python that is too old is named in the log."""
        # the log folder comes from SESSION_MASTER_DIR before the check runs
        with patch.object(kit_cli.sys, "version_info", (3, 11, 9)), patch.dict(os.environ, {"SESSION_MASTER_DIR": self.state}):
            code, log = self.start()
        self.assertEqual(code, 1)
        self.assertTrue(log.startswith("RESULT failed: Python") and "3.12" in log.splitlines()[0], log[:300])

    def test_broken_config(self):
        """A broken configuration is named in the log."""
        with patch.dict(os.environ, {"SESSION_MASTER_DIR": self.state}):
            self.failed("startup check failed (KitError: cannot read config x.json)", rc=1, err="Traceback\nKitError: cannot read config x.json\n")

    def test_read_only_folder(self):
        """A state folder without write access is named."""
        self.failed("is not writable", report={"state_writable": False})

    def test_full_disk(self):
        """Too little free disk space is named."""
        self.failed("only 12 MB free", report={"free_mb": 12})

    def test_damaged_ledger(self):
        """A damaged ledger line is named."""
        self.failed("damaged ledger line 3", report={"ledger_bad_line": '3: {"broken'})

    def test_damaged_database_starts(self):
        """A damaged database does not stop the start."""
        self.check = (0, {"database_check": "error: file is not a database"}, "")
        self.found = [None, (8790, os.getpid())]
        code, log = self.start()
        self.assertEqual(code, 0, log)
        self.assertTrue(log.startswith("RESULT ok: started at http://127.0.0.1:8790"), log[:300])
        self.assertIn("damaged database: moved aside on the next write and rebuilt from the ledger", log)

    def test_crash_right_after_start(self):
        """A server that ends at once is reported as failed."""
        self.found = [None, None]
        code, log = self.start()
        self.assertEqual(code, 1)
        self.assertTrue(log.startswith("RESULT failed: the server died right after the start"), log[:300])

    def test_failed_launch_ends_at_once(self):
        """The server of the project itself is started, and its failed launch is not waited for while no other start is under way."""
        self.launched = 1
        t0 = time.monotonic()
        with patch.object(kit_cli.ownership, "records", return_value=[]):
            code, log = self.start()
        self.assertEqual(code, 1, log)
        self.assertLess(time.monotonic() - t0, 25)
        self.assertIn("--own", self.launches[0])

    def test_failed_launch_other_start(self):
        """A start that lost against another one reports the server of the winner."""
        self.launched = 1
        self.found = [None, None, (8792, os.getpid())]
        with patch.object(kit_cli.ownership, "records", return_value=[(8792, "x")]), \
             patch.object(kit_cli.ownership, "state_of", return_value="alive"):
            code, log = self.start()
        self.assertEqual(code, 0, log)
        self.assertTrue(log.startswith("RESULT ok: already running at http://127.0.0.1:8792"), log[:300])

    def test_client_queues_after_failed_start(self):
        """A write waits in the waiting folder after one failed start; no second start is tried."""
        from smk.session import server_client
        home = SimpleNamespace(STATE=self.state, PROJECT=self.state)
        with patch.object(server_client, "start_server", return_value=(False, "no")) as start, \
             patch.object(server_client, "_client_env", return_value={}), patch("sys.stderr"):
            self.assertEqual(server_client.forward(home, ["t-add", "x"]), server_client.QUEUED_EXIT)
        start.assert_called_once()
        self.assertEqual(len(os.listdir(server_client.waiting_dir(self.state))), 1)

    def test_port_taken(self):
        """A remembered port in use is named in the log and not passed on."""
        port = 8791
        Path(self.state, "dashboard-port").write_text(str(port))
        self.found = [None, (port + 1, os.getpid())]
        with patch.object(kit_cli, "_port_open", return_value=True):
            code, log = self.start()
        self.assertEqual(code, 0, log)
        self.assertIn("port %d: in use" % port, log)
        self.assertNotIn("--port", self.launches[0], "a remembered port that is taken is not passed on")

    def test_logs_kept(self):
        """Only the newest start logs are kept."""
        self.check = (0, {"state_writable": False}, "")
        for _ in range(kit_cli.START_LOGS + 3):
            self.start()
        self.assertLessEqual(len(os.listdir(os.path.join(self.state, "server-start"))), kit_cli.START_LOGS)

    def test_status_only_reads(self):
        """--status reads and changes nothing."""
        # --status never runs the startup check, never launches and writes no start log
        self.found = [None]
        code, log = self.start("--status")
        self.assertEqual((code, log, self.launches), (1, "", []))
        self.found = [(8799, os.getpid())]
        code, log = self.start("--status")
        self.assertEqual((code, log, self.launches), (0, "", []))
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            kit_cli.cmd_server(["--dir", self.state, "--status", "--stop"])


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])

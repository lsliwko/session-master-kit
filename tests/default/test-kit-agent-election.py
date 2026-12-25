"""An agent process is never elected master, also when no record names it; a session beside it is."""
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
import master  # noqa: E402,F401  (sets up the kit's modules)
from smk.session import home, master_lock, processes, running  # noqa: E402


@unittest.skipIf(sys.platform == "win32", "no process scan on Windows")
class Election(unittest.TestCase):
    def start(self, **extra):
        """A live process with a clean environment plus EXTRA."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("SMK_AGENT_")}
        child = subprocess.Popen([sys.executable, "-c", "print(1, flush=True); import time; time.sleep(60)"],
                                 env=dict(env, **extra), stdout=subprocess.PIPE)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        child.stdout.readline()  # it runs with its own environment
        return child.pid

    def elected(self, *pids, registry=()):
        """The pid that would be elected among PIDS, listed youngest first; None = nobody."""
        rows = [{"pid": p, "ppid": 1, "cmd": "claude", "start": processes.proc_start_time(p), "age": i} for i, p in enumerate(pids)]
        with patch.object(processes, "proc_rows", return_value=rows), patch.object(processes, "proc_cwd", return_value=home.REPO), \
                patch.object(processes, "is_agent_session_cmd", return_value=True), patch.object(running, "read_procs", return_value=list(registry)), \
                patch.object(master_lock, "read_lock", return_value=None):
            lock = master_lock.live_lock(record=False)
        return lock and lock["pid"]

    def test_agent_only(self):
        self.assertIsNone(self.elected(self.start(SMK_AGENT_JOB="job", SMK_AGENT_RUN="run")))

    def test_agent_beside_a_session(self):
        agent, session = self.start(SMK_AGENT_JOB="job"), self.start()
        self.assertEqual(self.elected(agent, session), session)

    def test_a_finished_job_name_does_not_exclude(self):
        session = self.start(SMK_AGENT_JOB="old")
        row = {"kind": "agent", "agent": "old"}
        self.assertIsNone(self.elected(session))  # unknown job
        self.assertIsNone(self.elected(session, registry=[row]))  # still running
        self.assertIsNone(self.elected(session, registry=[dict(row, done=True), row]))  # running again
        self.assertEqual(self.elected(session, registry=[dict(row, done=True)]), session)
        self.assertEqual(self.elected(session, registry=[dict(row, ended="2026-01-01")]), session)
        run = self.start(SMK_AGENT_JOB="old", SMK_AGENT_RUN="r")
        self.assertIsNone(self.elected(run, registry=[dict(row, done=True)]))

    def test_the_command_line_is_no_environment(self):
        command = "claude -p SMK_AGENT_JOB=job"
        with patch.object(master_lock.PC, "process_environment", return_value=command + " HOME=/x"):
            self.assertFalse(master_lock._agent_process({"pid": 1, "cmd": command}))

    def test_session_alone(self):
        session = self.start()
        self.assertEqual(self.elected(session), session)

    def test_ended_candidate_is_passed_over(self):
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        session = self.start()
        self.assertEqual(self.elected(gone.pid, session), session)
        self.assertIsNone(self.elected(gone.pid))


if __name__ == "__main__":
    unittest.main()

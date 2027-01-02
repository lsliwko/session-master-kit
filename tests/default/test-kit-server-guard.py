"""Guard of the SMK server (smk.session.server_guard) with a small dummy child instead of the server: restarts after crashes, gives up
after too many in a row, ends on a wanted stop, priority; and an agent start that waits out a busy lock. Usage: python3 -I test-kit-server-guard.py"""
import contextlib
import os
import json
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.dont_write_bytecode = True
KIT = tkit.kit_dir(root=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
tkit.load("master", folder=KIT)	# the entry file sets up the package smk
from smk.base import platform_compat as PC  # noqa: E402
from smk.session import locking, server_guard as G  # noqa: E402
cli = tkit.load("kit_cli", folder=KIT)


class Proc:
    """A server process: wait() runs ON_WAIT and answers CODE."""
    pids = 100

    def __init__(self, code, on_wait=lambda: None):
        """Keep the exit code and what to run while waiting."""
        Proc.pids += 1
        self.pid, self.code, self.on_wait, self.ended = Proc.pids, code, on_wait, 0

    def poll(self):
        return self.code

    def wait(self):
        """Run the callback and return the exit code."""
        self.on_wait()
        return self.code

    def terminate(self):
        """Count the request to end."""
        self.ended += 1


class Fixture(unittest.TestCase):
    """A temporary state folder with a server file and an owner (smk.dashboard.ownership) without records."""

    def setUp(self):
        """Make a state folder and a server order."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = temp.name
        self.script = os.path.join(temp.name, "dashboard.py")
        open(self.script, "w").close()
        answer = os.path.join(temp.name, "answer")
        os.mkdir(answer)
        self.spec = dict(argv=[sys.executable, "-I", self.script], state=temp.name, project=temp.name, port=None, env={},
                         ready=os.path.join(answer, "ready"))
        self.live = {}  # port -> record of a running server
        self.owner = Mock(find=Mock(return_value=None), transition=Mock(side_effect=lambda kit: contextlib.nullcontext()),
                          folders=Mock(return_value=()), records=Mock(side_effect=lambda *f: [(p, p) for p in self.live]),
                          read=Mock(side_effect=self.live.get), state_of=Mock(return_value="alive"))
        handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in handlers.items()])
        for p in (patch.object(G, "POLL", 0), patch("sys.stderr")):
            p.start()
            self.addCleanup(p.stop)


class Guard(Fixture):
    """_guard() over scripted server processes."""

    def setUp(self):
        """Set up fake server processes and record starts and reports."""
        super().setUp()
        self.procs, self.spawns, self.reports = [], [], []

    def spawn(self, spec, port, owner):
        """Record the start and hand out the next fake process."""
        self.spawns.append(port)
        return {"port": 8799, "pid": 1}, self.procs[min(len(self.spawns), len(self.procs)) - 1]

    def guard(self, *procs):
        """Run the guard over the given processes or exit codes."""
        self.procs = [p if isinstance(p, Proc) else Proc(p) for p in procs]
        with patch.object(G, "_spawn", side_effect=self.spawn):
            return G._guard(self.spec, lambda spec, text: self.reports.append(text), self.owner)

    def test_gives_up_after_three_restarts_on_one_port(self):
        """Three restarts on one port, then the guard gives up."""
        G.want_stop(self.state)  # left by an earlier stop: the new guard drops it
        self.assertEqual(self.guard(1, 1, 1, 1), 1)
        self.assertEqual(self.spawns, [None, 8799, 8799, 8799])
        self.assertIn("4 times in a row", self.reports[0])

    def test_a_clean_end_is_no_crash(self):
        """A server that ends with code 0 is not restarted."""
        self.assertEqual(self.guard(1, 0), 0)
        self.assertEqual((len(self.spawns), self.reports), (2, []))

    def test_only_a_long_run_starts_the_count_again(self):
        """The restart count starts again only after a long run."""
        clock = [0.0]

        def lasts(seconds):
            """Return a server that runs for this long on the fake clock."""
            return Proc(1, lambda: clock.__setitem__(0, clock[0] + seconds))
        with patch.object(G.time, "monotonic", lambda: clock[0]):
            self.assertEqual(self.guard(lasts(1), lasts(1), lasts(700), lasts(1), lasts(1), lasts(1), lasts(1)), 1)
        self.assertEqual(len(self.spawns), 6)

    @unittest.skipIf(PC.is_windows(), "no signals")
    def test_a_signal_stops_the_current_server(self):
        """A signal to the guard ends the server it watches."""
        second = Proc(-15, lambda: signal.raise_signal(signal.SIGTERM))
        self.assertEqual(self.guard(1, second), 0)
        self.assertEqual((second.ended, len(self.spawns)), (1, 2))

    def test_a_stop_asked_during_a_start_ends_that_server(self):
        """A stop asked while a server starts ends that server."""
        second, real = Proc(-15), self.spawn
        self.spawn = lambda *a: (real(*a), G.want_stop(self.state) if len(self.spawns) == 2 else None)[0]
        self.assertEqual(self.guard(Proc(1), second), 0)
        self.assertEqual((second.ended, len(self.spawns)), (1, 2))

    def test_no_restart_after_a_late_stop_or_without_the_kit(self):
        """No restart after a late stop request or when the kit is gone."""
        for change in (lambda: G.want_stop(self.state), lambda: os.remove(self.script)):
            self.spawns = []

            def transition(kit, change=change):
                """Make the change while the kit is being checked."""
                change()
                return contextlib.nullcontext()
            self.owner.transition.side_effect = transition
            self.assertEqual(self.guard(1), 0)
            self.assertEqual(len(self.spawns), 1)

    def test_a_first_start_that_fails_is_answered(self):
        """A failed first start is reported to the starter."""
        with patch.object(G, "_spawn", side_effect=OSError("no listener")):
            self.assertEqual(G._guard(self.spec, None, self.owner), 1)
        with open(self.spec["ready"]) as f:
            self.assertEqual(json.load(f), {"error": "no listener"})

    def test_a_starter_that_gave_up_gets_no_server(self):
        """No server is started once the starter has given up."""
        os.rmdir(os.path.dirname(self.spec["ready"]))
        late = Proc(0)
        self.assertEqual(self.guard(late), 1)
        self.assertEqual(late.ended, 1)

    def test_a_replacement_is_watched_and_restarted_when_it_dies(self):
        """A replacement server is watched and restarted."""
        replace = lambda: self.live.update({8799: {"pid": 7, "detached": True}})
        with patch.object(G, "_gone", side_effect=lambda pid: self.live.clear() or True):
            self.assertEqual(self.guard(Proc(0, replace), 0), 0)
        self.assertEqual(self.spawns, [None, 8799])

    def test_a_wanted_stop_ends_the_replacement_too(self):
        """A wanted stop ends the replacement server too."""
        def replace_and_stop():
            """Record a replacement and ask for a stop."""
            self.live[8799] = {"pid": 7, "detached": True}
            G.want_stop(self.state)
        with patch.object(PC, "terminate") as end:
            self.assertEqual(self.guard(Proc(0, replace_and_stop)), 0)
        end.assert_called_once_with(7)

    @unittest.skipIf(PC.is_windows(), "no signals")
    def test_a_signal_stops_the_replacement(self):
        """A signal to the guard ends the replacement server."""
        def gone(pid):
            """Send the stop signal and report the process as gone."""
            signal.raise_signal(signal.SIGTERM)
            return True
        with patch.object(G, "_gone", side_effect=gone), patch.object(PC, "terminate") as end:
            self.assertEqual(self.guard(Proc(0, lambda: self.live.update({8799: {"pid": 7, "detached": True}}))), 0)
        end.assert_called_with(7)

    def test_adoption_waits_for_the_record(self):
        """Adoption waits until the server is recorded."""
        self.spec.update(adopt=7)

        def gone(pid):
            """Ask for a stop once the record is there."""
            if self.live:
                G.want_stop(self.state)
                return True
            self.live[8799] = {"pid": 7, "detached": True}  # accepted by its parent meanwhile
            return False
        with patch.object(G, "_gone", side_effect=gone) as looked, patch.object(PC, "terminate"):
            self.assertEqual(self.guard(0), 0)
        self.assertEqual(looked.call_count, 2)

    def test_a_wanted_stop_counts_no_crash(self):
        """A wanted stop is not counted as a crash."""
        self.assertEqual(self.guard(1, 1, 1, Proc(-15, lambda: G.want_stop(self.state))), 0)
        self.assertEqual(self.reports, [])

    def test_an_adopted_server_that_ended_normally_stays_ended(self):
        """An adopted server that ended normally is not restarted."""
        self.spec.update(adopt=7)
        self.live[8799] = {"pid": 7, "detached": True}

        def gone(pid):
            """Record the normal end of the adopted server."""
            self.live.clear()
            with patch.object(G.os, "getpid", return_value=7):
                G.ended(self.state)
            return True
        with patch.object(G, "_gone", side_effect=gone):
            self.assertEqual((self.guard(0), self.spawns), (0, []))

    def test_the_watched_server_is_recorded_and_a_foreground_one_is_not_adopted(self):
        """The watched server is recorded; a foreground server is not adopted."""
        first = Proc(0, lambda: self.live.update({8001: {"pid": 9, "detached": False}}))
        with patch.object(G, "_gone", side_effect=lambda pid: self.live.clear() or True):
            self.assertEqual(self.guard(first), 0)
        self.assertEqual((G.served(self.state), len(self.spawns)), (first.pid, 1))

    def test_an_adopting_order_that_fails_needs_no_answer(self):
        """A failed adoption writes no answer."""
        del self.spec["ready"]
        self.spec.update(adopt=7)
        with patch.object(G, "_read_spec", return_value=self.spec), patch.object(G, "SERVICE_WAIT", 0), patch.dict(os.environ), \
             PC.state_files().locked(G._lock_path(self.state)):
            self.assertEqual(G.run("-", None, self.owner), 1)

    def test_adopts_the_server_that_asked(self):
        """The server that asked for a guard is adopted."""
        self.spec.update(adopt=7)
        self.live[8799] = {"pid": 7, "detached": True}
        with patch.object(G, "_gone", side_effect=lambda pid: self.live.clear() or True):
            self.assertEqual(self.guard(0), 0)
        self.assertEqual(self.spawns, [8799])  # it died: started again
        with patch.object(G, "_gone", return_value=True):  # it never got a record
            self.spawns = []
            self.assertEqual((self.guard(0), self.spawns), (0, []))


class Processes(Fixture):
    """What starts the guard, the server and the replacement."""

    def test_server_start_keeps_the_port(self):
        """A restart uses the same port."""
        self.owner.launch.return_value = {"port": 8799}
        G._spawn(self.spec, None, self.owner)
        G._spawn(self.spec, 8799, self.owner)
        first, second = self.owner.launch.call_args_list
        self.assertNotIn("--port", first.args[0])
        self.assertEqual(second.args[0][-2:], ["--port", "8799"])

    def test_one_guard_per_state_folder(self):
        """Only one guard runs per state folder."""
        seen = []
        with patch.object(G, "_read_spec", return_value=self.spec), patch.object(PC.state_files(), "locked", wraps=PC.state_files().locked), \
             patch.object(G, "_guard", side_effect=lambda *a: seen.append((G.alive(self.state), G.between_starts(self.state))) or 0), \
             patch.dict(os.environ):
            self.assertEqual(G.run("-", None, self.owner), 0)
        self.assertEqual(seen, [(True, True)])
        with PC.state_files().locked(G._lock_path(self.state)):
            G.want_stop(self.state)
            self.assertEqual((G.alive(self.state), G.between_starts(self.state)), (True, False))

    def test_a_server_without_a_guard_gets_one(self):
        """A server without a guard gets one."""
        with patch.object(G, "_start") as start, patch.object(G.folders, "temp_folder", lambda p, n, dir: tempfile.mkdtemp(dir=dir)):
            G.adopt("cli", self.spec["argv"], self.state, self.state, {}, "log")
            self.assertEqual(start.call_args.args[1]["adopt"], os.getpid())
            with PC.state_files().locked(G._lock_path(self.state)):
                G.adopt("cli", self.spec["argv"], self.state, self.state, {}, "log")
        start.assert_called_once()

    def test_a_guard_that_is_not_ready_in_time_leaves_no_answer_folder(self):
        """A guard that is not ready in time leaves no answer folder behind."""
        with patch.object(G, "_start", return_value=(None, "")), patch.object(G, "START_WAIT", 0), \
             patch.object(G.folders, "temp_folder", lambda p, n, dir: tempfile.mkdtemp(prefix=n, dir=dir)), self.assertRaises(OSError):
            G.launch("cli", self.spec["argv"], self.state, self.state, None, {}, "log")
        self.assertFalse([n for n in os.listdir(self.state) if n.startswith("server-guard")])

    def test_windows_replacement_has_high_priority(self):
        """On Windows the replacement starts with high priority."""
        child = Mock(pid=5)
        child.poll.return_value = 3
        with patch.object(PC, "is_windows", return_value=True), patch.object(subprocess, "HIGH_PRIORITY_CLASS", 0x80, create=True), \
             patch.object(subprocess, "Popen", return_value=child) as start, self.assertRaises(OSError):
            PC.start_replacement(["x"], self.state, None)
        self.assertEqual(start.call_args.kwargs["creationflags"], 0x80)

    def test_service_manager_commands(self):
        """The commands of the service managers."""
        with patch.object(PC, "PLATFORM", "linux"):
            argv = G._service_argv("x", ["py"], "log")
        self.assertEqual((argv[0], argv[-1]), ("systemd-run", "py"))
        with patch.object(PC, "PLATFORM", "darwin"):
            self.assertEqual(G._service_argv("x", ["py"], "log")[:2], ["/bin/launchctl", "submit"])


class Commands(Fixture):
    """`dashboard`, `--stop` and the report of the guard."""

    def setUp(self):
        """Make records and fake output for the command line."""
        super().setUp()
        self.records = []
        self.out = MagicMock()
        for p in (patch.object(cli, "installed_master", return_value=os.path.join(self.state, "master.py")),
                  patch.object(cli, "_child_env", return_value={}), patch.object(G, "START_WAIT", 0.3),
                  patch.object(cli.ownership, "transition", side_effect=lambda kit: contextlib.nullcontext(self.state)),
                  patch.object(cli.ownership, "records", side_effect=lambda *f: self.records),
                  patch.object(G, "launch", return_value=(dict(pid=4, port=8799), "")), patch("builtins.print", self.out)):
            p.start()
            self.addCleanup(p.stop)
        self.stop = G._stop_path(self.state)

    def guarded(self):
        """Hold the guard lock of the state folder."""
        return PC.state_files().locked(G._lock_path(self.state))

    def run_cli(self, *args):
        """Run the dashboard command on the test state folder."""
        return cli.cmd_dashboard(["--dir", self.state, *args])

    def test_stop(self):
        """`--stop` also handles a guard without a recorded server."""
        with self.guarded():
            with patch.object(cli.ownership, "read", return_value=None):  # nothing recorded for that port
                self.assertEqual(self.run_cli("--stop", "--port", "8001"), 1)
            self.assertFalse(os.path.exists(self.stop))
            self.assertEqual(self.run_cli("--stop"), 0)  # between two starts, no record
            self.assertTrue(os.path.exists(self.stop))
            os.remove(self.stop)
            self.records = [(8799, cli.ownership.marker(self.state, 8799))]
            with patch.object(cli.ownership, "read", return_value={"pid": 4}), \
                 patch.object(cli.ownership, "state_of", return_value="dead"), patch.object(cli.ownership, "clear"):  # crashed
                self.assertEqual(self.run_cli("--stop"), 0)
            self.assertTrue(os.path.exists(self.stop))
        os.remove(self.stop)
        with self.guarded(), patch.object(cli.ownership, "read", return_value={"pid": 4}), patch.object(cli.ownership, "state_of", return_value="alive"), \
             patch.object(cli.ownership, "serving", return_value=True), patch.object(cli.ownership, "publish"), \
             patch.object(cli.ownership, "clear", return_value=True), patch.object(cli.PC, "stop_process_wait", return_value=True):
            self.assertEqual(self.run_cli("--stop", "--takeover"), 0)
        self.assertTrue(os.path.exists(self.stop))

    def test_stop_of_another_server_leaves_the_guard(self):
        """A dead or a living record that is not the guard's, while another server lives."""
        self.records = [(port, cli.ownership.marker(self.state, port)) for port in (8001, 8799)]
        recs = {self.records[0][1]: {"pid": 5}, self.records[1][1]: {"pid": 4}}
        PC.state_files().write_file(G._served_path(self.state), "4\n")
        for state in ("dead", "alive"):
            with self.guarded(), patch.object(cli.ownership, "read", side_effect=recs.get), patch.object(cli.ownership, "serving", return_value=True), \
                 patch.object(cli.ownership, "state_of", side_effect=lambda rec, *a: state if rec["pid"] == 5 else "alive"), \
                 patch.object(cli.ownership, "publish"), patch.object(cli.ownership, "clear", return_value=True), \
                 patch.object(cli.PC, "stop_process_wait", return_value=True):
                self.run_cli("--stop", "--port", "8001", "--takeover")
                self.assertFalse(os.path.exists(self.stop), state)
        with self.guarded(), patch.object(cli.ownership, "read", side_effect=recs.get), patch.object(cli.ownership, "clear"), \
             patch.object(cli.ownership, "state_of", side_effect=lambda rec, *a: "dead" if rec["pid"] == 4 else "alive"):
            self.assertEqual(self.run_cli("--stop", "--port", "8799", "--takeover"), 0)  # the guard's own, crashed
        self.assertTrue(os.path.exists(self.stop))

    def test_start_beside_a_guard_between_two_starts(self):
        """A start beside a guard that is between two servers starts no second one."""
        def find(kit, project, port=None, **kw):
            """Find a server only when no port is asked for."""
            return (8799, 4) if port is None and not kw else None
        with self.guarded(), patch.object(cli.ownership, "find", side_effect=find), \
             patch.object(cli.ownership, "find_shared", return_value=None):
            self.assertEqual(self.run_cli(), 0)
            self.assertEqual(self.run_cli("--port", "8001"), 1)
            self.assertIn("runs on port 8799", self.out.call_args.args[0])
        G.launch.assert_not_called()

    def test_a_start_removes_the_stopped_marker(self):
        """A start removes the stopped marker."""
        marker = cli.stopped_marker(self.state)
        open(marker, "w").close()
        with patch.object(cli.ownership, "find", return_value=None), patch.object(cli.ownership, "find_shared", return_value=None):
            self.assertEqual(self.run_cli(), 0)
        self.assertFalse(os.path.exists(marker))

    def test_the_report_does_not_start_a_server(self):
        """The report of a given up guard starts no server."""
        with patch.object(cli.subprocess, "run", return_value=Mock(stdout="{}")) as run, patch.object(cli, "_StartLog"):
            cli._guard_gave_up(self.spec, "crashed")
        self.assertEqual(run.call_args.kwargs["env"]["SESSION_MASTER_SERVER"], "off")


class AgentStart(unittest.TestCase):
    """A step of an agent start that meets a busy lock or database is tried again."""

    def setUp(self):
        """Remove the pauses of the start retries."""
        for p in (patch.object(locking, "START_PAUSE", (0, 0)), patch.object(locking, "LOCK_WAIT", None), patch("sys.stderr")):
            p.start()
            self.addCleanup(p.stop)

    def failing(self, *errors):
        """A step that raises ERRORS one by one, then succeeds."""
        left = list(errors)

        def step():
            """Raise the next error, then succeed."""
            if left:
                raise left.pop(0)
            return "done"
        return step

    def test_a_random_pause_between_the_tries(self):
        """The pause between two tries is taken from the set range."""
        with patch.object(locking.time, "sleep") as sleep, patch.object(locking, "START_PAUSE", (7, 7)):
            locking.start_retry(self.failing(PC.state_files().LockTimeout("busy")))
        sleep.assert_called_once_with(7)

    def test_busy_is_tried_again(self):
        """A busy lock or database is tried again."""
        busy = sqlite3.OperationalError("database is locked")
        self.assertEqual(locking.start_retry(self.failing(PC.state_files().LockTimeout("busy"), busy)), "done")

    def test_other_errors_hooks_and_the_last_try_are_not(self):
        """Other errors, hooks and the last try are not repeated."""
        with self.assertRaises(sqlite3.OperationalError):
            locking.start_retry(self.failing(sqlite3.OperationalError("no such table")))
        with self.assertRaises(PC.state_files().LockTimeout):
            locking.start_retry(self.failing(*[PC.state_files().LockTimeout("busy")] * locking.START_TRIES))
        with patch.object(locking, "LOCK_WAIT", 2.0), self.assertRaises(PC.state_files().LockTimeout):
            locking.start_retry(self.failing(PC.state_files().LockTimeout("busy")))

    def test_agent_add_survives_a_locked_database(self):
        """End to end: registration and the start of a run, each step meeting a busy lock or database once."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        project, state = os.path.join(temp.name, "proj"), os.path.join(temp.name, "state")
        os.makedirs(project)
        kit = os.path.join(project, "session-master-kit")
        tkit.copy_kit(kit, KIT, skip=("__pycache__", ".DS_Store"))
        code = ("import sqlite3, sys; sys.path.insert(0, %r); import master\n"
                "from smk.agents import registry\n"
                "from smk.session import locking\n"
                "locking.START_PAUSE = (0, 0)\n"
                "real, left = registry.token_ledger_append, [sqlite3.OperationalError('database is locked')]\n"
                "def flaky(*a, **k):\n"
                "    if left: raise left.pop()\n"
                "    return real(*a, **k)\n"
                "registry.token_ledger_append = flaky\n"
                "def once(module, name, error):\n"
                "    real, fails = getattr(module, name), [error]\n"
                "    def step(*a, **k):\n"
                "        if fails: raise fails.pop()\n"
                "        return real(*a, **k)\n"
                "    setattr(module, name, step)\n"
                "    once.left.append(fails)\n"
                "once.left = [left]\n"
                "busy = locking.PC.state_files().LockTimeout('busy')\n"
                "once(locking, 'lock_ex', busy)\n"
                "registry.agent_add('master', 'job1', 'work', None)\n"
                "import agent_run\n"
                "agent_run.M = master\n"
                "once(master, 'lock_ex', busy)\n"
                "once(registry, 'observe_run', sqlite3.OperationalError('database is locked'))\n"
                "agent_run._record('job1', {}, new_run='run-2')\n"
                "print('left', sum(map(len, once.left)))\n") % kit
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_"))}
        env.update(SESSION_MASTER_DIR=state, SESSION_MASTER_PROJECT_DIR=project, CLAUDE_SESSION_PID=str(os.getpid()),
                   SESSION_MASTER_SERVER="off", MASTER_LEDGER_FILE=os.path.join(project, "ledger.jsonl"), MASTER_NO_CAFFEINE="1",
                   MASTER_NO_STATS="1")
        r = subprocess.run([sys.executable, "-I", "-c", code], env=env, cwd=project, capture_output=True, text=True, timeout=300,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertIn("left 0", r.stdout)


if __name__ == "__main__":
    unittest.main()

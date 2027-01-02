"""The server record and hook config of a state folder: another project's running server keeps them, a gone or dead one is replaced,
`server` asks a running server to publish them again, and `--stop` ends only the recorded dashboard."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import MagicMock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
import master  # noqa: E402,F401  (sets up the kit's modules)
import kit_cli as cli  # noqa: E402
from smk.base import platform_compat as PC  # noqa: E402
from smk.dashboard import hook_api, server_v3  # noqa: E402
from smk.project import folders  # noqa: E402
from smk.session import server_client  # noqa: E402


class Server(unittest.TestCase):
    """server_v3 on a state folder of its own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state, self.project = os.path.join(temp.name, "state"), os.path.join(temp.name, "mine")
        self.other = os.path.join(temp.name, "other")
        os.makedirs(self.project)
        os.makedirs(self.other)
        master = types.SimpleNamespace(STATE=self.state, PROJECT=self.project, CONFIG={}, kit_version=lambda: "1")
        fake = types.SimpleNamespace(PC=PC, M=master)
        self.taken = MagicMock()
        self.taken_real = patch.object(server_v3, "take_in_waiting", server_v3.take_in_waiting)
        for p in (patch.object(server_v3, "shared", fake), patch.object(hook_api, "shared", fake), patch.dict(server_v3._STATE),
                  patch.object(server_v3, "take_in_waiting", self.taken), patch.object(server_v3, "REPUBLISH_SECONDS", 60),
                  patch.object(hook_api, "stop"), patch.object(sys, "stderr", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(server_v3.stopped, "me")
        self.conf = os.path.join(self.state, "server.curl")

    def foreign(self):
        """The record and hook config of another project's server with a running process."""
        server_client.write_record(self.state, {"pid": os.getppid(), "port": 8001, "server_id": "them", "project": self.other})
        Path(self.conf).write_text("# pid %d\n" % os.getppid(), encoding="ascii")

    def pid_of(self):
        return (server_client.read_record(self.state) or {}).get("pid")

    def repair(self):
        """One round of the check, then wait until the waiting folder is taken in."""
        server_v3.republish()
        self.assertTrue(server_v3._READY.wait(25))

    def test_record_of_a_running_project_is_kept(self):
        self.foreign()
        before = Path(self.conf).read_text(), server_client.read_record(self.state)
        with patch.object(server_client, "ping", return_value={"ok": True}):
            server_v3.started(8002, "me")
            self.assertEqual(server_v3.republish()["project"], self.other)
        self.assertEqual((Path(self.conf).read_text(), server_client.read_record(self.state)), before)
        self.assertIn("running without the server record", sys.stderr.getvalue())
        self.taken.assert_not_called()

    def test_running_server_publishes_again(self):
        with patch.object(server_client, "ping", return_value=None):
            server_v3.started(8002, "me")
            os.remove(os.path.join(self.state, "server.json"))  # missing
            os.remove(self.conf)
            self.repair()
            self.assertTrue(self.pid_of() == os.getpid() and os.path.exists(self.conf))
            self.foreign()  # another project's server that does not answer
            self.repair()
            self.assertEqual(self.pid_of(), os.getpid())
            gone = subprocess.Popen([sys.executable, "-c", ""])
            gone.wait()
            server_client.write_record(self.state, {"pid": gone.pid, "port": 8001, "server_id": "old", "project": self.project})
            Path(self.conf).write_text("# pid %d\n" % gone.pid, encoding="ascii")
            self.repair()
            self.assertEqual(self.pid_of(), os.getpid())
            self.assertIn("# pid %d\n" % os.getpid(), Path(self.conf).read_text())
            self.assertIn('noproxy = "*"', Path(self.conf).read_text().splitlines())

    def test_the_running_server_checks_until_it_stops(self):
        stop = MagicMock()
        stop.wait.side_effect = [False, False, True]
        with patch.object(server_v3, "_STOP", stop), patch.object(server_v3, "republish", side_effect=[OSError("busy"), None]) as check:
            server_v3._keep_published()
        self.assertEqual(check.call_count, 2)

    def test_record_path_publishes(self):
        server_v3.started(8002, "me")
        os.remove(os.path.join(self.state, "server.json"))  # the loop waits 60 s: only the request may write
        handler = MagicMock(path="/api/v3/record", headers={server_client.KEY_HEADER: server_client.read_key(self.state)})
        server_v3.handle(handler, "POST")
        handler._send_json.assert_called_once_with(200, {"ok": True, "other": None})
        self.assertEqual(self.pid_of(), os.getpid())


    def owner(self, project):
        """Write the owner file of the state folder."""
        os.makedirs(self.state, exist_ok=True)
        Path(self.state, folders.OWNER_FILE).write_text(json.dumps({"path": project}), encoding="utf-8")
        self.assertEqual(folders.state_owner(self.state), project)

    def gone_pid(self):
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        return gone.pid

    def test_who_may_write_the_record(self):
        """Every owner of the folder, state of the record and project of the record's server."""
        owners = {"mine": self.project, "theirs": self.other, "nobody": None, "gone": os.path.join(self.other, "gone")}
        dead = self.gone_pid()
        for who, path in owners.items():
            for state in ("missing", "live", "dead", "silent"):
                for holder in ("mine", "theirs"):
                    with self.subTest(owner=who, record=state, holder=holder):
                        for name in (folders.OWNER_FILE, "server.json"):
                            with contextlib.suppress(FileNotFoundError):
                                os.remove(os.path.join(self.state, name))
                        if path:
                            self.owner(path)
                        if state != "missing":
                            server_client.write_record(self.state, {"pid": dead if state == "dead" else os.getppid(), "port": 8001,
                                                                    "server_id": "them", "project": {"mine": self.project, "theirs": self.other}[holder]})
                        with patch.object(server_client, "ping", return_value=None if state == "silent" else {"ok": True}):
                            server_v3.started(8002, "me")
                        if state == "live":
                            expected = who == "mine" and holder == "theirs"
                        else:
                            expected = who != "theirs"
                        self.assertEqual(self.pid_of() == os.getpid(), expected)

    def test_a_server_left_without_the_record_takes_it_later(self):
        """Nobody owns the folder: another project's server took the record while this one was down, then ended."""
        self.foreign()
        with patch.object(server_client, "ping", return_value={"ok": True}):
            server_v3.started(8002, "me")
            self.assertEqual(server_v3.republish()["project"], self.other)
        for record in ({"pid": self.gone_pid(), "port": 8001, "server_id": "them", "project": self.other}, None):
            if record:
                server_client.write_record(self.state, record)  # killed
            else:
                os.remove(os.path.join(self.state, "server.json"))  # stopped
            server_v3.republish()
            self.assertEqual(self.pid_of(), os.getpid())

    def test_two_projects_that_name_the_folder_do_not_take_turns(self):
        self.owner(self.other)
        server_v3.shared.M.CONFIG = {"state_dir": self.state}
        self.foreign()
        with patch.object(server_client, "ping", return_value={"ok": True}):
            server_v3.started(8002, "me")
            for _ in range(2):
                server_v3.republish()
        self.assertEqual(self.pid_of(), os.getppid())

    def test_the_record_of_a_stopped_owner_waits_for_it(self):
        self.owner(self.other)
        server_v3.started(8002, "me")
        self.assertIsNone(server_client.read_record(self.state))
        dead = {"pid": self.gone_pid(), "port": 8001, "server_id": "them", "project": self.other}
        server_client.write_record(self.state, dead)
        self.assertEqual(server_v3.republish()["project"], self.other)
        self.assertEqual(server_client.read_record(self.state), dead)
        self.assertFalse(os.path.exists(self.conf))

    def test_a_failed_repair_leaves_the_server_ready(self):
        server_v3.started(8002, "me")
        server_v3._READY.set()
        for name, expected in (("_write_record", False), ("publish", True)):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(self.state, "server.json"))
            self.taken.reset_mock()
            target = server_v3 if name == "_write_record" else hook_api
            with patch.object(target, name, side_effect=OSError("boom")), patch.object(server_v3, "drain_waiting") as drain:
                drain.side_effect = lambda *a: server_v3._READY.set()
                self.assertRaises(OSError, server_v3.republish)
                self.assertTrue(server_v3._READY.wait(25), name)
            self.assertEqual(drain.called, expected, name)

    def test_a_record_on_the_own_port_is_replaced(self):
        server_v3.started(8002, "me")
        server_client.write_record(self.state, {"pid": os.getppid(), "port": 8002, "server_id": "them", "project": self.other})
        with patch.object(server_client, "ping", return_value={"ok": True}):
            self.repair()
        self.assertEqual(self.pid_of(), os.getpid())

    def test_another_server_of_this_project_keeps_the_record(self):
        server_v3.started(8002, "me")
        server_client.write_record(self.state, {"pid": os.getppid(), "port": 8001, "server_id": "two", "project": self.project})
        with patch.object(server_client, "ping", return_value={"ok": True}):
            self.assertIsNone(server_v3.republish())
        self.assertEqual(self.pid_of(), os.getppid())

    def test_a_config_of_a_gone_server_is_written_again(self):
        server_v3.started(8002, "me")
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        Path(self.conf).write_text("# pid %d\n" % gone.pid, encoding="ascii")  # the record is still ours
        self.repair()
        self.assertIn("# pid %d\n" % os.getpid(), Path(self.conf).read_text())

    def test_nothing_is_written_after_the_stop(self):
        server_v3.started(8002, "me")
        server_v3._STOP.set()
        os.remove(os.path.join(self.state, "server.json"))
        server_v3.republish()
        self.assertIsNone(server_client.read_record(self.state))


class Intake(unittest.TestCase):
    """A repaired record takes in the waiting folder at once; no request runs twice."""

    setUp, foreign, repair, pid_of = Server.setUp, Server.foreign, Server.repair, Server.pid_of

    def test_queued_writes_run_once_after_a_repair(self):
        self.taken_real.start()
        self.addCleanup(self.taken_real.stop)
        folder = Path(server_client.waiting_dir(self.state))
        folder.mkdir(parents=True)
        write = json.dumps({"id": "a1" * 16, "argv": ["t-list"], "env": {}})
        hook = json.dumps({"id": "b2" * 16, "hook": "UserPromptSubmit"})  # marks notices: waits for a start
        ran = MagicMock(return_value=(0, "", ""))
        with patch.object(server_v3, "_run_child", ran), patch.object(server_v3, "_child_env", return_value={}), \
                patch.object(server_v3, "saved_in_ledger", return_value=False), \
                patch.object(server_client, "ping", return_value=None):
            server_v3.started(8002, "me")
            self.assertTrue(server_v3._READY.wait(25))
            os.remove(os.path.join(self.state, "server.json"))
            (folder / "1.json").write_text(write, encoding="utf-8")
            (folder / "2.json").write_text(hook, encoding="utf-8")
            self.repair()
            self.assertTrue((folder / "done" / "1.json").exists() and not (folder / "1.json").exists())
            (folder / "1.json").write_text(write, encoding="utf-8")  # left over: its result is there
            os.remove(os.path.join(self.state, "server.json"))  # a second repair
            self.repair()
            self.assertFalse((folder / "1.json").exists())
            server_v3.drain_waiting(True)
        self.assertEqual(ran.call_count, 1)
        self.assertTrue((folder / "2.json").exists())
        self.assertTrue(server_v3._READY.is_set())


class TakeIn(unittest.TestCase):
    """The guards of the waiting folder."""

    setUp, foreign, repair, pid_of = Server.setUp, Server.foreign, Server.repair, Server.pid_of

    def folder(self):
        folder = Path(server_client.waiting_dir(self.state))
        (folder / "done").mkdir(parents=True)
        return folder

    def test_only_one_loop_is_started(self):
        with patch.object(server_client, "ping", return_value={"ok": True}):
            self.foreign()
            server_v3.started(8002, "me")
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        with patch.object(server_v3, "drain_waiting") as drain:
            for _ in range(2):  # an own server that was killed left its record
                server_client.write_record(self.state, {"pid": gone.pid, "port": 8001, "server_id": "old", "project": self.project})
                server_v3.republish()
        self.assertEqual((self.taken.call_count, drain.call_count), (1, 1))

    def test_a_done_request_is_only_removed(self):
        folder = self.folder()
        (folder / "1.json").write_text("{}", encoding="utf-8")
        (folder / "done" / "1.json").write_text("kept", encoding="utf-8")
        server_v3._take_in(str(folder), ["1.json"])
        self.assertFalse((folder / "1.json").exists())
        self.assertEqual((folder / "done" / "1.json").read_text(), "kept")

    def test_a_missing_request_is_passed_over(self):
        folder = self.folder()
        with patch.object(server_v3, "_post_failures") as post:
            server_v3._take_in(str(folder), ["gone.json"])
        post.assert_not_called()
        self.assertEqual(list((folder / "done").iterdir()), [])

    def test_two_take_ins_run_a_hook_once(self):
        folder = self.folder()
        (folder / "1.json").write_text(json.dumps({"id": "c3" * 16, "hook": "agent-hook"}), encoding="utf-8")
        runs, inside, tried, errors = [], threading.Event(), threading.Event(), []
        lock_ex, seen = server_v3.platform_compat.lock_ex, []

        def lock(handle):
            if inside.is_set():
                tried.set()
            lock_ex(handle)

        def run(req):
            runs.append(1)
            if inside.is_set():  # the second take-in got in beside the first
                tried.set()
            else:
                inside.set()
                seen.append(tried.wait(25))  # stay inside until the second take-in has tried
            return 200, {"rc": 0, "out": "", "err": ""}

        def take():
            try:
                server_v3._take_in(str(folder), ["1.json"])
            except Exception as ex:
                errors.append(ex)

        with patch.object(hook_api, "run_waiting", run), patch.object(server_v3.platform_compat, "lock_ex", lock):
            first, second = threading.Thread(target=take), threading.Thread(target=take)
            first.start()
            self.assertTrue(inside.wait(25))
            second.start()
            first.join()
            second.join()
        self.assertEqual((len(runs), seen, errors), (1, [True], []))


class Commands(unittest.TestCase):
    """kit_cli `server` and `--stop`."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = temp.name
        self.out = io.StringIO()
        for p in (patch.object(cli, "installed_master", return_value=os.path.join(self.dir, "master.py")),
                  patch.object(cli, "_child_env", return_value={}), contextlib.redirect_stdout(self.out)):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)

    def test_server_running_publishes_again(self):
        report = json.dumps({"state": self.dir, "state_writable": True})
        with patch.object(cli.subprocess, "run", return_value=MagicMock(returncode=0, stdout=report, stderr="")), \
                patch.object(cli.ownership, "find", return_value=(8001, 5)), patch.object(server_client, "republish") as ask:
            self.assertEqual(cli.cmd_server(["--dir", self.dir, "--start"]), 0)
        ask.assert_called_once_with(self.dir, 8001)

    def stop(self, *args, recorded=8002, project=None, ports=(8001, 8002)):
        """The ports that `dashboard --stop ARGS` ends, with dashboards on 8001 and 8002."""
        found = [(port, cli.ownership.marker(self.dir, port)) for port in ports]
        server_client.write_record(self.dir, {"pid": 5, "port": recorded, "project": project or cli.project_dir(self.dir)})
        with patch.object(cli.ownership, "transition", side_effect=lambda kit: contextlib.nullcontext(self.dir)), \
                patch.object(cli.ownership, "records", return_value=found), patch.object(cli.ownership, "read", return_value={"pid": 5}), \
                patch.object(cli.ownership, "state_of", return_value="alive"), patch.object(cli, "_project_state", return_value=self.dir), \
                patch.object(cli, "_stop_dashboard", return_value=0) as end:
            self.code = cli.cmd_dashboard(["--dir", self.dir, "--stop", *args])
        return [c.args[0] for c in end.call_args_list]

    def test_stop_ends_the_recorded_one(self):
        self.assertEqual(self.stop(), [8002])
        self.assertIn("on port 8001 not stopped", self.out.getvalue())
        self.assertEqual(self.stop("--all"), [8001, 8002])
        self.assertEqual(self.stop(recorded=9999), [])
        self.assertEqual(self.code, 1)
        self.assertEqual(self.stop(project=os.path.join(self.dir, "other")), [])  # the record of another project
        self.assertEqual(self.stop(recorded=9999, ports=(8001,)), [8001])  # the only one needs no record


if __name__ == "__main__":
    unittest.main()

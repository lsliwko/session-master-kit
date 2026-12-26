"""Open Antigravity / agy chats are listed on demand and never elected; greetings pass the question reminder."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
import io
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
import master  # noqa: E402,F401  (sets up the kit's modules)
from smk.cli import agent_commands, status  # noqa: E402,F401
from smk.dashboard import api_panels  # noqa: E402
from smk.hooks import stop  # noqa: E402
from smk.session import chats, home, master_lock, processes, running  # noqa: E402

try:
    import fcntl
except ImportError:
    fcntl = None


class Greetings(unittest.TestCase):
    def test_greetings_and_open_offers_pass(self):
        for text in ("Hello! How can I help you today?\n\nIf you'd like me to take over as Session Master, just let me know.",
                     "Hi there, how can I assist you?", "What would you like me to work on next?", "**Is there anything else I can help with?**",
                     "Done. Anything else?", "Can I help you with anything else?", "How are you doing today? What can I do for you?"):
            self.assertFalse(stop.asks_unnumbered_question(text), text)

    def test_questions_with_a_decision_are_still_refused(self):
        for text in ("Should I install X?", "Hello! Should I install X?", "Do you approve the change?", "How can I help you: should I delete the folder?",
                     "Which one do you want, (a) or (b)?", "What would you like me to do with the old backups?",
                     "Should I delete the logs? How can I help you today?", "How can I help you delete the database today, shall I?",
                     "Anything else to remove before I push?",
                     "Shall I delete it, or is there anything else?"):
            self.assertTrue(stop.asks_unnumbered_question(text), text)

    def test_a_choice_before_the_offer_is_refused(self):
        for text in ("I can delete it or keep it.\nWhat would you like me to do?", "I can delete it or keep it. What do you want to do next?",
                     "Options:\n- delete the logs\n- keep them\n\nWhat would you like me to do?", "1. now\n2. later\nWhat would you like me to do next?",
                     "(a) yes\n(b) no\nWhat do you want me to do?"):
            self.assertTrue(stop.asks_unnumbered_question(text), text)
        for text in ("The change is in.\nWhat would you like me to work on next?", "Hello! What would you like me to do?\nTell me, or wait.",
                     "```\na or b\n```\nWhat would you like me to do?"):
            self.assertFalse(stop.asks_unnumbered_question(text), text)


class LiveChatsBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        env = patch.dict(os.environ, GEMINI_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.lock = MagicMock(return_value=None)
        for module in {master_lock, status.chats.master_lock}:  # the dashboard imports load a second copy of the modules
            lock = patch.object(module, "read_lock", self.lock)
            lock.start()
            self.addCleanup(lock.stop)

    def chat(self, sid, app="antigravity", held=True, uri=None, parent="", nested=0, state="CASCADE_RUN_STATUS_IDLE", when="2026-12-25 18:23:05.010165+00:00", busy=0, model="gemini-x"):
        base = self.home / app
        (base / "presence").mkdir(parents=True, exist_ok=True)
        f = open(base / "presence" / (sid + ".lock"), "a+b")
        self.addCleanup(f.close)
        if held:
            fcntl.flock(f, fcntl.LOCK_EX)
        logs = base / "brain" / sid / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        (logs / "transcript.jsonl").write_text(json.dumps({"type": "PLANNER_RESPONSE", "model": model}) + "\nbroken\n", encoding="utf-8")
        db = sqlite3.connect(base / "conversation_summaries.db")
        db.execute("CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id TEXT, title TEXT, preview TEXT, status TEXT, workspace_uris TEXT,"
                   " last_modified_time TEXT, parent_conversation_id TEXT, non_top_level INT, not_fully_idle INT, agent_name TEXT)")
        db.execute("INSERT INTO conversation_summaries VALUES (?, '', ?, ?, ?, ?, ?, ?, ?, 'research')",
                   (sid, "say hello\n" + sid, state, json.dumps([uri or Path(home.REPO).as_uri()]), when, parent, nested, busy))
        db.commit()
        db.close()

    def ids(self):
        return sorted(r["sid"] for r in chats.live_chats())


@unittest.skipIf(fcntl is None, "agy chats are found by flock")
class LiveChats(LiveChatsBase):
    def test_open_chats_of_both_hosts(self):
        self.chat("window")
        self.chat("term", app="antigravity-cli", state="CASCADE_RUN_STATUS_RUNNING")
        rows = {r["sid"]: r for r in chats.live_chats()}
        self.assertEqual(sorted(rows), ["term", "window"])
        row = rows["window"]
        self.assertEqual((row["name"], row["model"], row["working"], row["host"]), ("say hello window", "gemini-x", False, "Antigravity window"))
        self.assertTrue(rows["term"]["working"])

    def test_closed_foreign_and_sub_chats_are_left_out(self):
        self.chat("closed", held=False)
        self.chat("elsewhere", uri=Path(tempfile.gettempdir(), "not-this-project").as_uri())
        self.chat("child", parent="window")
        self.chat("oneshot", nested=1)
        self.assertEqual(self.ids(), [])

    def test_the_master_chat_is_left_out(self):
        self.chat("window")
        self.lock.return_value = {"session_id": "window"}
        self.assertEqual(self.ids(), [])

    def test_missing_broken_and_locked_databases(self):
        self.assertEqual(self.ids(), [])
        self.chat("window")
        self.chat("term", app="antigravity-cli")
        writer = sqlite3.connect(self.home / "antigravity" / "conversation_summaries.db")
        self.addCleanup(writer.close)
        writer.execute("BEGIN EXCLUSIVE")
        self.assertEqual(self.ids(), ["term"])
        writer.rollback()
        (self.home / "antigravity-cli" / "conversation_summaries.db").write_bytes(b"not a database" * 100)
        self.assertEqual(self.ids(), ["window"])

    def test_panel_rows_only_when_the_panel_is_asked(self):
        self.chat("window")
        with patch.object(chats, "live_chats", wraps=chats.live_chats) as looked:
            self.assertEqual(looked.call_count, 0)
            rows = api_panels._panel_processes({"procs": []}, None)["rows"]
        self.assertEqual(looked.call_count, 1)
        self.assertEqual([(r["kind"], r["state"]) for r in rows], [("chat", "WAITING")])

    def test_status_and_who_name_the_chat(self):
        self.chat("window")
        out = io.StringIO()
        with redirect_stdout(out):
            status.status()
        self.assertIn("chat: say hello window [Gemini / Antigravity, Antigravity window, gemini-x", out.getvalue())


BUSY, DONE, STALE = "b0b0b0b0-1111", "d0d0d0d0-1111", "5a5a5a5a-1111"


@unittest.skipIf(fcntl is None, "agy chats are found by flock")
class SubAgents(LiveChatsBase):
    def family(self, **first):
        now = time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime())
        self.chat("window")
        self.chat(BUSY, parent="window", nested=1, held=False, when=now, state="CASCADE_RUN_STATUS_RUNNING")
        self.chat(DONE, parent="window", nested=1, held=False, when=now)
        self.chat(STALE, parent="window", nested=1, held=False, when="2020-01-01 00:00:00+00:00")
        launch = [{"type": "PLANNER_RESPONSE", "model": "gemini-x", "tool_calls": [{"name": "invoke_subagent", "args": {"Role": '"Line Counter"'}}]},
                  {"type": "GENERIC", "content": 'Created the following subagent:\n{"conversationId": "d0d0d0d0-1111", "workspaceUris": []}'}]
        log = self.home / "antigravity" / "brain" / "window" / ".system_generated" / "logs" / "transcript.jsonl"
        log.write_text("".join(json.dumps(r) + "\n" for r in launch), encoding="utf-8")

    def test_sub_agents_of_the_open_chat(self):
        self.family()
        (row,) = chats.live_chats()
        self.assertEqual(sorted((a["name"], a["working"], a["model"]) for a in row["agents"]),
                         [("Line Counter", False, "gemini-x"), ("research", True, "gemini-x")])

    def test_panel_rows_replace_the_native_observation(self):
        self.family()
        native = {"source": "native", "native_id": DONE, "name": "x", "state": "UNKNOWN"}
        rows = api_panels._panel_processes({"procs": [native]}, None)["rows"]
        self.assertEqual([(r["kind"], r["state"]) for r in rows][0], ("chat", "WAITING"))
        self.assertEqual(sorted((r["name"], r["state"]) for r in rows[1:]), [("\u21b3 Line Counter", "DONE"), ("\u21b3 research", "RUNNING")])

    def test_a_registration_stays_instead(self):
        self.family()
        registered = {"source": "agent_run", "native_id": DONE, "name": "job", "state": "DONE"}
        names = [r["name"] for r in api_panels._panel_processes({"procs": [registered]}, None)["rows"]]
        self.assertIn("job", names)
        self.assertNotIn("\u21b3 Line Counter", names)

    def test_a_registration_without_a_native_id_hides_no_chat(self):
        self.family()
        rows = api_panels._panel_processes({"procs": [{"source": "process", "name": "server", "state": "RUNNING"}]}, None)["rows"]
        self.assertEqual(sorted(r["kind"] for r in rows if r["name"] != "server"), ["agent", "agent", "chat"])

    def test_model_text_is_cleaned(self):
        self.chat("window", model="m\x1b[2J")
        self.assertEqual(chats.live_chats()[0]["model"], "m [2J")

    def test_old_sub_agents_that_still_work(self):
        self.chat("window")
        old = "2020-01-01 00:00:00+00:00"
        self.chat("running", parent="window", nested=1, held=False, when=old, state="CASCADE_RUN_STATUS_RUNNING")
        self.chat("waiting", parent="window", nested=1, held=False, when=old, busy=1)
        (row,) = chats.live_chats()
        self.assertEqual(sorted((a["sid"], a["working"]) for a in row["agents"]), [("running", True), ("waiting", True)])

    def test_the_master_chat_keeps_its_sub_agents(self):
        self.family()
        self.lock.return_value = {"session_id": "window"}
        rows = api_panels._panel_processes({"procs": []}, None)["rows"]
        self.assertEqual({r["kind"] for r in rows}, {"agent"})
        out = io.StringIO()
        with redirect_stdout(out):
            status.print_chats()
        self.assertIn("(master)", out.getvalue())
        self.assertIn("  sub-agent: Line Counter [Gemini / Antigravity, gemini-x", out.getvalue())
        self.assertIn("] finished", out.getvalue())

    def test_status_all_lists_them(self):
        self.family()
        out = io.StringIO()
        with patch.object(agent_commands, "status_all"), redirect_stdout(out):
            agent_commands.cmd_status_all("status-all", [])
        self.assertIn("sub-agent: research", out.getvalue())


class Hub(unittest.TestCase):
    def elected(self, cmd):
        rows = [{"pid": os.getpid(), "ppid": 1, "cmd": cmd, "start": processes.proc_start_time(os.getpid()), "age": 0}]
        with patch.object(processes, "proc_rows", return_value=rows), patch.object(processes, "proc_cwd", return_value=home.REPO), \
                patch.object(processes, "is_agent_session_cmd", return_value=True), patch.object(running, "read_procs", return_value=[]), \
                patch.object(master_lock, "_agent_process", return_value=False):
            return [pid for _age, pid in master_lock.repo_sessions()]

    def test_the_window_server_is_no_session(self):
        self.assertEqual(self.elected("/h/.gemini/bin/agy --hub --hub-port=1 --app_data_dir=antigravity"), [])
        self.assertEqual(self.elected("/h/.gemini/bin/agy"), [os.getpid()])


if __name__ == "__main__":
    unittest.main()

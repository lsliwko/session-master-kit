#!/usr/bin/env python3
"""Offline checks for dashboard search and session metrics. Uses temporary indexes."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


def load(name):
    """Import the dashboard module NAME from the kit folder."""
    return tkit.load_path(name, KIT / (name + ".py"))


dashboard = load("dashboard")
api = load("dashboard_api_v2")
api.bind(vars(dashboard))
sessions = load("session-stats")


class DashboardFilters(unittest.TestCase):
    """Tests for the dashboard filters (cost windows, providers, ranges)."""
    def test_cost_windows(self):
        """Check: cost windows."""
        now = 1800000000
        def row(age, weight):
            """Build one usage row AGE seconds old with the given cost weight."""
            return {"start": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - age)), "model": "a",
                    "activities": {"read": {"cost_weight": weight}}}
        import time
        rows = [row(86400, 1), row(86401, 2), row(7*86400, 4), row(30*86400, 8), row(31*86400, 16),
                {"activities": {"test": {"cost_weight": 7}}},
                {"activities": {"read": {"cost_weight": 20}}, "activity_hours": {str(now): {"b": {"read": 20}}}}]
        values = dashboard._activity_ranges(rows, now)
        self.assertEqual(values["a"]["24h"], [("read", 1)])
        self.assertEqual(values["a"]["7d"], [("read", 7)])
        self.assertEqual(values["a"]["30d"], [("read", 15)])
        self.assertEqual(values["b"]["24h"], [("read", 20)])
        self.assertEqual(values[""]["all"], [("read", 51), ("test", 7)])
        self.assertEqual(values["?"], {"all": [("test", 7)]})
        self.assertEqual(dashboard._activity_ranges([]), {"": {}})

    def test_public_version_source(self):
        """Check: public version source."""
        url = dashboard._view.REPOSITORY_URL
        self.assertEqual(url, "https://github.com/lsliwko/session-master-kit")
        with patch("http.client.HTTPSConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = b"1.2.3\n"
            self.assertEqual(dashboard._fetch_kit_version(), "1.2.3")
            self.assertEqual(connect.call_args.args, ("raw.githubusercontent.com",))
            self.assertEqual(connect.call_args.kwargs["timeout"], 4)
            self.assertIsNotNone(connect.call_args.kwargs["context"])
            conn.request.assert_called_once_with("GET", "/" + url.split("/", 3)[3] + "/main/VERSION")
            response.read.assert_called_once_with(65)
            conn.close.assert_called_once()

    def test_version_compare_and_failures(self):
        """Check: version compare and failures."""
        d = dashboard
        from smk.dashboard import shared
        with patch.object(d.M, "kit_version", return_value="10.7.0"), patch.object(shared.ledger, "t_load", return_value=("", [], [])), \
             patch.object(d, "_fetch_kit_version") as fetch:
            for latest, avail in (("10.7.1", True), ("10.7.0", False), ("10.6.9", False), ("10.10.0", True), (None, False), ("junk", False)):
                d._KIT_VERSION_CACHE.clear()
                fetch.return_value = latest
                info = d._kit_update()
                self.assertEqual(info["available"], avail, latest)
            d._KIT_VERSION_CACHE.clear()
            d._KIT_FETCH_ERROR[0] = "SSLCertVerificationError: x"
            fetch.return_value = None
            self.assertIn("SSL", d._kit_update()["error"])
        with patch("http.client.HTTPSConnection", side_effect=OSError("offline")):
            self.assertIsNone(d._fetch_kit_version())
            self.assertIn("offline", d._KIT_FETCH_ERROR[0])

    def test_version_fetch_uses_platform_ssl_context(self):
        """Check: the version fetch takes its TLS context from platform_compat (no certifi, no own CA list)."""
        d = dashboard
        self.assertFalse(hasattr(d, "_kit_ssl_context"))
        with patch.object(d.PC, "ssl_context", return_value="ctx:pc") as sc, patch("http.client.HTTPSConnection") as conn:
            conn.return_value.getresponse.return_value.status = 404
            self.assertIsNone(d._fetch_kit_version())
        sc.assert_called_once()
        self.assertEqual(conn.call_args.kwargs["context"], "ctx:pc")

    def test_completed_model_is_agent_not_master(self):
        """Check: completed model is agent not master."""
        d = dashboard
        self.assertEqual(d._model_tier("haiku"), "light")
        self.assertEqual(d._model_tier("sonnet"), "mid")
        self.assertEqual(d._model_tier("opus"), "top")
        self.assertEqual(d._model_tier("fable"), "deep")
        evs = [{"kind": "t", "id": 7, "event": "add"},
               {"kind": "t", "id": 7, "event": "tokens", "tokens": 5000, "model": "haiku", "agent": "a1"},
               {"kind": "t", "id": 7, "event": "tokens", "tokens": 100, "model": "opus", "agent": "a2"},
               {"kind": "t", "id": 7, "event": "done", "model": "sonnet-master", "session": ""},
               {"kind": "t", "id": 8, "event": "tokens", "tokens": 0, "model": "haiku", "agent": "a3"},
               {"kind": "t", "id": 8, "event": "done", "model": "opus"},
               {"kind": "t", "id": 9, "event": "done", "model": "opus"}]
        from smk.dashboard import shared
        with patch.object(shared.ledger, "ledger_events", return_value=evs):
            usage = d._collect_task_usage_by_id(stats_rows=[])
        self.assertEqual(usage[7]["completed_model"], "opus")
        self.assertEqual(usage[7]["completed_tier"], "top")
        self.assertEqual(usage[7]["completed_by"], "agent")
        self.assertEqual(usage[8]["completed_model"], "haiku")
        self.assertEqual(usage[8]["completed_tier"], "light")
        self.assertEqual(usage[9]["completed_by"], "master")

    def test_completed_pill_flags_top_and_master(self):
        """Check: completed pill flags top and master."""
        base = dict(id=1, title="x", state="done", importance="medium", models=[{"model": "master-m"}])
        top = api._task_models(dict(base, completed_model="opus", completed_tier="top", completed_by="agent"))
        self.assertEqual([m["label"] for m in top], ["opus [top]"])
        self.assertTrue(top[0]["strong"])
        mst = api._task_models(dict(base, completed_model="sonnet", completed_tier="mid", completed_by="master"))
        self.assertIn("(master)", mst[0]["label"])
        self.assertFalse(mst[0]["strong"])

    def test_upgrade(self):
        """Check: upgrade."""
        d = dashboard
        from smk.dashboard import shared
        with patch.object(d.M, "kit_version", return_value="10.9.0"), patch.object(shared.ledger, "t_load", return_value=("", [], [])) as tasks, \
             patch.object(d, "_fetch_kit_version") as fetch, patch.object(d, "_add_task", return_value=(True, {"task_id": 6})) as add:
            for target in ("10.9.0", "10.7.4", None, "10.9.1 extra", "invalid"):
                d._KIT_VERSION_CACHE.clear()
                fetch.return_value = target
                self.assertFalse(d._queue_kit_upgrade()[0])
                add.assert_not_called()
            d._KIT_VERSION_CACHE.clear()
            fetch.reset_mock()
            fetch.return_value = "10.10.0"
            self.assertEqual(d._queue_kit_upgrade()[1]["task_id"], 6)
            tasks.return_value = ("", ["### T6 | " + d._UPGRADE_TITLE], [])
            self.assertEqual(d._queue_kit_upgrade()[1]["task_id"], 6)
            add.assert_called_once()
            fetch.assert_called_once()
        d._KIT_VERSION_CACHE.clear()

    def test_context_bindings(self):
        """Check: context bindings."""
        d = dashboard
        agents = {name: {"what": "agent_path=/root/" + name, "owner": "master"} for name in ("left", "right")}
        events = [{"type": "session_meta", "payload": {"id": "owner"}}] + [
            {"type": "event_msg", "payload": {"type": "sub_agent_activity", "kind": "started", "agent_path": "/root/" + name,
                                              "agent_thread_id": name + "-id", "model": "gpt-" + name, "reasoning_effort": "high"}}
            for name in agents]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-owner.jsonl"
            path.write_text("".join(json.dumps(e) + "\n" for e in events))
            fixture = [{"provider": "gpt", "sid": "rollout-owner", "files": [(str(path), "session")]}]
            with patch.object(d.P, "discover_sessions", return_value=fixture):
                rows = []
                d._collect_hourly_tokens_24h([], now=path.stat().st_mtime, agent_rows=rows)
        lock = {"thread_id": "owner", "name": "master"}
        matched = d._active_agent_stats(agents, rows, lock)
        self.assertEqual([matched[name]["model"] for name in agents], ["gpt-left", "gpt-right"])
        self.assertEqual(matched["left"]["effort"], "high")
        self.assertEqual(d._active_agent_stats(agents, rows, dict(lock, thread_id="other")), {})
        self.assertEqual(d._active_agent_stats(agents, rows, dict(lock, name="other")), {})
        posts = [{"to": "left"}, {}, {"to": "right"}, {"to": "left"}, {"to": "right"}, {"to": "other"}]
        self.assertEqual(d._unread_by_agent(agents, posts, 1), {"left": 1, "right": 2})


class TaskProjects(unittest.TestCase):
    """Tests for the task cards and their project labels."""
    def test_task_cards(self):
        """Check: task cards."""
        tasks = ["### T1 | Old\n- Task: Legacy", '### T2 | New\n- Project: Kit & "Tools"']
        from smk.dashboard import shared
        with patch.object(shared.ledger, "t_load", return_value=("", tasks, tasks)), \
             patch.object(dashboard, "_load_task_progress_db", return_value=({}, {})), \
             patch.object(dashboard, "_load_task_priority_overrides", return_value={}), \
             patch.object(dashboard, "_load_task_model_overrides", return_value={}), \
             patch.object(shared.ledger, "ledger_events", return_value=[]):
            _, rows = dashboard._collect_tasks_detail()
            done = dashboard._collect_recent_done_tasks()
        labels = [shared.ledger.PROJECT_UNDECIDED, 'Kit & "Tools"']
        self.assertEqual([row["project"] for row in rows], labels)
        self.assertEqual([row["project"] for row in done], labels[::-1])
        self.assertEqual([api._task_view(row)["parts"][0] for row in rows], labels)

    def test_dashboard_submission(self):
        """Check: dashboard submission."""
        for estimate in ("", "5m"):
            with self.subTest(estimate=estimate), patch.object(dashboard, "TP", object()), \
                 patch.object(dashboard, "_master_env", return_value=({}, {})), \
                 patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "added T1", "")) as run:
                ok, _ = dashboard._add_task("Title", project="Kit Tools", est=estimate)
                self.assertTrue(ok)
                command = run.call_args_list[0]
                self.assertIn("t-reg" if estimate else "t-add", command.args[0])
                self.assertEqual(command.kwargs["env"]["MASTER_TASK_PROJECT"], "Kit Tools")
                self.assertIn("project=Kit Tools", run.call_args.args[0][-1])
        for bad in (" ", "one\ntwo", "X" * 121, ["label"]):
            self.assertFalse(dashboard._add_task("Title", project=bad)[0])


class TaskControls(unittest.TestCase):
    """Tests for the task controls (pause, edit, status) on a temp project."""
    def setUp(self):
        """Create a temp project with a kit copy for the task-control cases."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.kit = self.root / "session-master-kit"
        tkit.copy_kit(self.kit, KIT, skip=(".state", "plugins", "briefs", "__pycache__", ))
        (self.kit / "plugins").mkdir()
        shutil.copy(KIT.parent / "examples/plugins/task_progress.py", self.kit / "plugins")
        self.state = self.root / "state"
        self.ledger = self.root / "docs/ledger.jsonl"
        env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.root), SESSION_MASTER_DIR=str(self.state),
                         SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
                         MASTER_LEDGER_FILE=str(self.ledger), MASTER_TASKS_FILE=str(self.root / "docs/open-tasks.md"),
                         MASTER_QUESTIONS_FILE=str(self.root / "docs/open-questions.md"), CLAUDE_RAG_DIR=str(self.root / "rag"))
        env.start()
        self.addCleanup(env.stop)
        with patch.dict(globals(), KIT=self.kit):
            self.d = load("dashboard")
        self.cli("t-add", "--title", "Before", "Initial text")

    def cli(self, *args):
        """Run master.py ARGS in the temp project and return the completed process."""
        return subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), *args], cwd=self.root,
                              check=True, capture_output=True, text=True, timeout=20)

    def test_edit_idle_only(self):
        """Check: edit idle only."""
        d = self.d
        task = d._lookup_open_task(1)[0]
        self.assertTrue(task["editable"])
        self.assertFalse(d._edit_task(1, " ", "test")[0])
        self.assertFalse(d._edit_task(999, "bad", "test")[0])
        before = self.ledger.read_bytes()
        ok, msg = d._edit_task(1, "Revised", "New text\n- Status: injected")
        self.assertTrue(ok, msg)
        self.assertTrue(self.ledger.read_bytes().startswith(before))
        task = d._lookup_open_task(1)[0]
        self.assertEqual((task["title"], task["task"]), ("Revised", "New text\n- Status: injected"))
        self.assertTrue(task["ledger_status"].startswith("open"))
        self.cli("t-status", "1", "doing: work")
        self.assertFalse(d._edit_task(1, "bad", "text")[0])
        self.cli("t-done", "1", "finished")
        self.assertFalse(d._edit_task(1, "bad", "text")[0])
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("t-set", "1", "--title", "bad")

    def test_prior_progress_blocks_edit(self):
        """Check: prior progress blocks edit."""
        self.cli("t-est", "1", "--state", "in_progress")
        self.cli("t-est", "1", "--state", "idle")
        self.assertFalse(self.d._edit_task(1, "bad", "text")[0])

    def test_pending_fields(self):
        """Check: pending fields."""
        d = self.d
        task = d._lookup_open_task(1)[0]
        before = self.ledger.read_bytes()
        for bad in ({"est": "wrong"}, {"est": "9" * 20}, {"importance": "x"}, {"category": "bad"}, {"provider": "x"}):
            self.assertFalse(d._edit_task(1, "Wrong", "Bad", bad)[0])
            self.assertEqual(before, self.ledger.read_bytes())
        desc = "First\n\n    nested\n## Done\n### T123 | nested heading"
        changes = {"importance": "high", "est": "30m", "category": "kit", "project": "Test", "version": task["edit_version"]}
        ok, msg = d._edit_task(1, "Edited", desc, changes)
        self.assertTrue(ok, msg)
        self.assertFalse(d._edit_task(1, "Wrong", "Stale", changes)[0])
        self.cli("t-set", "1", "--pref-provider", "ollama", "--pref-model", "existing")
        with patch.object(d.P, "probe_ollama_models", side_effect=AssertionError("unexpected probe")):
            self.assertTrue(d._edit_task(1, "Again", desc, {"provider": "ollama", "model": "existing"})[0])
        task = d._lookup_open_task(1)[0]
        self.assertTrue(task["editable"])
        self.assertEqual((task["state"], task["title"], task["task"]), ("idle", "Again", desc))
        self.assertEqual((task["project"], task["importance"], task["category"], task["est_seconds"]), ("Test", "high", "kit", 1800))
        self.assertEqual(task["override_model"], "existing")
        self.assertEqual(list(d.TP._load_ledger_titles(str(self.root), d.M)), [1])

    def test_multiline_edit(self):
        """Check: multiline edit."""
        self.cli("t-add", "--title", "Multiline", "First\nSecond")
        self.assertEqual(self.d._lookup_open_task(2)[0]["task"], "First\nSecond")
        self.assertTrue(self.d._edit_task(2, "New title", "First\n\nThird")[0])
        self.assertEqual(self.d._lookup_open_task(2)[0]["task"], "First\n\nThird")

    def test_reset_preserves_history(self):
        """Check: reset preserves history."""
        d = self.d
        self.assertFalse(d._reset_task(1)[0])
        self.assertFalse(d._reset_task("T0")[0])
        self.cli("t-status", "1", "doing: work")
        self.cli("t-est", "1", "--pct", "90", "--est", "2m")
        self.cli("t-done", "1", "Original result")
        before = self.ledger.read_bytes()
        done = d._collect_recent_done_tasks()
        self.assertEqual(done[0]["excerpt"], "Original result")
        ok, msg = d._reset_task("T1")
        self.assertTrue(ok, msg)
        self.assertTrue(self.ledger.read_bytes().startswith(before))
        self.assertEqual(json.loads(self.ledger.read_text().splitlines()[-1])["op"], "reopen")
        self.assertFalse(d._reset_task(1)[0])
        self.assertEqual(d._collect_recent_done_tasks(), [])
        task = d._lookup_open_task(1)[0]
        self.assertTrue(task["ledger_status"].startswith("open"))
        self.assertFalse(task["editable"])
        self.assertEqual((task["state"], task["elapsed_seconds"], task["progress_pct"]), ("idle", 0, 0))
        self.assertEqual(task["progress_source"], "idle")
        self.assertEqual(task["est_seconds"], 120)
        self.assertEqual([row["state"] for row in task["history"][:2]], ["idle", "done"])

    def test_task_excerpts(self):
        """Check: task excerpts."""
        d = self.d
        self.assertEqual(d._task_excerpt({"state": "in_progress", "log": "/private/log"}), "")
        self.assertEqual(d._task_excerpt({"state": "idle", "note": "queued"}), "")
        self.assertEqual(d._task_excerpt({}, "a" * 900), "a" * 600)
        for text in ("first", "second", "third", "last </script>"):
            self.cli("t-est", "1", "--state", "in_progress", "--note", text)
        task = d._lookup_open_task(1)[0]
        self.assertEqual(task["excerpt"], "second\nthird\nlast </script>")


class Metrics(unittest.TestCase):
    """Tests for the session metrics analysis."""
    def analyse(self, events):
        """Analyse the EVENTS as one session and return the result."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in events))
            return sessions.analyse(str(path), "session")

    def test_observed_effort(self):
        """Check: observed effort."""
        turn = {"type": "turn_context", "payload": {"model": "gpt-6-mini", "effort": "high"}}
        usage = {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 8}}}}
        events = [{"type": "session_meta"}, turn, usage]
        row = self.analyse(events)
        self.assertEqual((row["model"], row["effort"]), ("gpt-6-mini", "high"))
        self.assertNotIn("effort", self.analyse(events + [{"type": "turn_context", "payload": {}}, usage]))

    def test_codex_turns(self):
        """Check: codex turns."""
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
        """Check: estimated and missing timing."""
        events = [{"timestamp": "2026-12-12T" + stamp + ":00Z", "type": "assistant"}
                  for stamp in ("09:00", "09:05", "10:00", "10:01")]
        row = self.analyse(events)
        self.assertEqual(row["duration_s"], 3660)
        self.assertEqual(dashboard._active_time(row), "6m (est.)")
        for row in (self.analyse([]), self.analyse(events[:1]), self.analyse([{"timestamp": "bad"}]),
                    {"duration_s": 240}, {"duration_s": 30, "active_s": 400, "active_basis": "turns"}):
            self.assertEqual(dashboard._active_time(dashboard._recorded_session_timing(row)), "—")

    def test_index_checks(self):
        """Check: index checks."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / ".cache"
            env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), CLAUDE_MASTER_DIR=str(state),
                       CLAUDE_RAG_DIR=str(state / "rag"))
            env.pop("CODE_SEARCH_DB", None)

            def search(tool, *args):
                """Run the TOOL-search.py script with ARGS against the temp project."""
                r = subprocess.run([sys.executable, "-I", str(KIT / (tool + "-search.py")), *args],
                                   env=env, cwd=root, stdout=subprocess.DEVNULL)
                self.assertIn(r.returncode, (0, 1))  # 1 = nothing found

            for tool, filename, op in (("doc", "README.md", "q"), ("code", "PrivateName.java", "hier")):
                source = root / filename
                source.write_text("public class PrivateName {}")
                search(tool, "index")
                search(tool, "index")
                source.write_text("public class EditedName {}")
                updated = source.stat().st_mtime + 10
                os.utime(source, (updated, updated))
                search(tool, "index")
                search(tool, op, "EditedName")
                source.unlink()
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

    def test_rag_read_window(self):
        """Each tool and route gets its latest 1,024 successful reads after project filtering."""
        base = {"db": "code.sqlite", "tool": "code-search", "ms": 4, "result_count": 1}
        rows = [dict(base, ms=5000, result_count=8, ts=1, index={"reused": 2, "changed": 1, "removed": 0}),
                dict(base, via="mcp", ms=11), dict(base, via="http", ms=12),
                dict(base, tool="doc-search", db="docs.sqlite", ms=13)]
        rows.extend(dict(base, ms=2, result_count=0) for _ in range(512))
        rows.extend([base] * 512)
        rows.extend([dict(base, ok=False), dict(base, result_count="invalid"),
                     {"db": "code.sqlite", "tool": "code-search", "ms": 800, "index": {"reused": 1, "changed": 0, "removed": 0}},
                     dict(base, project_id="other", ms=1026)])
        with tempfile.TemporaryDirectory() as state, patch.object(dashboard.M, "STATE", state):
            Path(state, "sqlite-metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            stats = dashboard._collect_sqlite_stats(project_id="home")
            combined = dashboard._collect_sqlite_stats()
        self.assertEqual(stats["recorded_metric_rows"], len(rows) - 1)
        reads = stats["rag_reads"]
        row = reads["code-search"]
        self.assertEqual((row["read_count"], row["matched_reads"], row["empty_reads"], row["result_rows"]), (1024, 512, 512, 512))
        self.assertEqual((row["avg_command_ms"], row["p95_command_ms"], row["yield_pct"]), (3, 4, 50))
        self.assertEqual((row["checks"], row["reuse_pct"]), (2, 75))
        self.assertTrue(row["last_refresh"])
        self.assertEqual(reads["code-search via MCP"]["avg_command_ms"], 11)
        self.assertEqual(reads["code-search via REST API"]["avg_command_ms"], 12)
        self.assertEqual(reads["doc-search"]["avg_command_ms"], 13)
        self.assertEqual(combined["rag_reads"]["code-search"]["avg_command_ms"], 4)

    def test_sqlite_memory_badge(self):
        """Only a declared memory database or a SQLite memory target gets the badge."""
        import sqlite3
        from contextlib import closing
        rows = []
        with tempfile.TemporaryDirectory() as tmp:
            disk = str(Path(tmp) / "memory.sqlite")
            for target in (":memory:", "file::memory:?cache=shared", "file:search?cache=private&mode=memory", disk):
                with closing(sqlite3.connect(target, uri=True)) as conn:
                    path = conn.execute("PRAGMA database_list").fetchone()[2]
                    self.assertEqual(bool(path), target == disk)
                    journal = conn.execute("PRAGMA journal_mode=MEMORY").fetchone()[0]
                    rows.append(dict(name=target, path=target, journal_mode=journal))
        rows.extend([dict(name="scratch", in_memory=True), dict(name="temporary", path=""),
                     dict(name=":memory:", shm_bytes=1024), dict(name="cache", path="file:cache?mode=ro&cache=shared"),
                     dict(name="other", path="/tmp/file:db?mode=memory"), dict(name="unknown", in_memory="false")])
        panel = api._panel_sqlite({"sqlite": {"dbs": rows}}, [])
        self.assertEqual([db["in_memory"] for db in panel["dbs"]], [True] * 3 + [False, True] + [False] * 5)
        self.assertNotIn("in_memory", rows[0])
        self.assertIn('x-show="db.in_memory === true">Memory</span>', (KIT / "assets/v2/index.html").read_text(encoding="utf-8"))

    def test_sqlite_errors_match_listed_databases_and_count_failures(self):
        """Failed queries of an unlisted database are not in the totals; a table that cannot be counted marks its database as an error."""
        import sqlite3
        real_connect = sqlite3.connect

        class Flaky:
            """A connection whose row counts fail like a locked table."""
            def __init__(self, conn):
                """Wrap the SQLite connection for simulated count failures."""
                self.conn = conn

            def execute(self, sql, *args):
                """Raise a lock error for table counts and delegate other queries."""
                if sql.startswith('SELECT count(*) FROM "'):
                    raise sqlite3.OperationalError("database is locked")
                return self.conn.execute(sql, *args)

            def close(self):
                """Close the wrapped SQLite connection."""
                self.conn.close()

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / ".cache"
            state.mkdir()
            con = sqlite3.connect(str(state / "plain.sqlite"))
            con.execute("create table t(x)")
            con.execute("insert into t values (1)")
            con.commit()
            con.close()
            with (state / "sqlite-metrics.jsonl").open("w") as f:
                for db, ok in (("plain.sqlite", False), ("plain.sqlite", True), ("gone.sqlite", False)):
                    f.write(json.dumps({"ts": 1, "db": db, "tool": "code-search", "op": "q", "ms": 1, "ok": ok}) + "\n")
            with patch.object(dashboard.M, "STATE", str(state)):
                stats = dashboard._collect_sqlite_stats()
                self.assertEqual((stats["total_queries"], stats["total_errors"]), (2, 1))
                self.assertEqual(stats["dbs"][0]["error"], "")
                with patch.object(sqlite3, "connect", lambda *a, **k: Flaky(real_connect(*a, **k))):
                    dashboard._SQLITE_INSPECT_CACHE.clear()
                    broken = dashboard._collect_sqlite_stats()["dbs"][0]
                self.assertNotIn(str(state / "plain.sqlite"), dashboard._SQLITE_INSPECT_CACHE)
                recovered = dashboard._collect_sqlite_stats()["dbs"][0]	# same unchanged file, the lock is gone
        self.assertEqual(broken["status"], "error")
        self.assertIn('cannot count the rows of "t": database is locked', broken["error"])
        self.assertEqual([t["rows"] for t in broken["tables"]], [None])
        self.assertEqual((recovered["error"], recovered["total_rows"]), ("", 1))
        self.assertEqual([t["rows"] for t in recovered["tables"]], [1])


class AgentTimeAndShutdown(unittest.TestCase):
    """Active-time calculation for agents, the dashboard's HTTP guards, graceful shutdown and task-add argument handling."""

    def test_active_vs_elapsed_union(self):
        """Check: active vs elapsed union."""
        L = dashboard.M
        iv = L.merge_intervals([[0, 5000], [4000, 9000], [20000, 20100]])
        self.assertEqual(iv, [[0, 9000], [20000, 20100]])
        # activity every 5 min up to 1000s, then silent until the end: the idle tail is not active
        self.assertEqual(L.active_seconds([0, 9000], [300, 600, 900, 1000]), 1000)
        self.assertIsNone(L.active_seconds([0, 9000], []))

    def test_client_disconnect_is_one_line(self):
        """Check: client disconnect is one line."""
        import io, contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise BrokenPipeError(32, "Broken pipe")
            except BrokenPipeError:
                dashboard._handle_server_error(None, None, ("127.0.0.1", 1))
        self.assertEqual(err.getvalue().count("\n"), 1)
        self.assertNotIn("Traceback", err.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise ValueError("boom")
            except ValueError:
                dashboard._handle_server_error(None, None, ("127.0.0.1", 1))
        self.assertIn("Traceback", err.getvalue())

    def test_t_add_dash_separator(self):
        """`t-add` takes a description starting with a dash only after `--` and stores it unchanged."""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CLAUDE_RAG_DIR=tmp, CLAUDE_MASTER_DIR=tmp, MASTER_LEDGER_FILE=os.path.join(tmp, "l.jsonl"),
                       MASTER_TASKS_FILE=os.path.join(tmp, "t.md"), MASTER_QUESTIONS_FILE=os.path.join(tmp, "q.md"))
            run = lambda *a: subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), "t-add", *a], env=env, cwd=tmp,
                                            capture_output=True, text=True, timeout=30)
            self.assertNotEqual(run("--title", "x", "-fix it").returncode, 0)
            r = run("--title", "x", "--", "-fix it")
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(os.path.join(tmp, "l.jsonl"), encoding="utf-8") as f:
                self.assertIn("-fix it", f.read())

    def test_rel_repo_other_drive(self):
        """A ledger path on another drive than the repository is returned as an absolute path instead of raising."""
        # Windows: os.path.relpath raises ValueError when the ledger and the repo are on different drives (C: temp dir, D: checkout).
        L = dashboard.M._submod("ledger")
        with patch.object(L.os.path, "relpath", side_effect=ValueError("path is on mount 'C:', start on mount 'D:'")):
            self.assertEqual(L.rel_repo(os.path.join("x", "l.jsonl")), os.path.abspath(os.path.join("x", "l.jsonl")))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Offline checks for dashboard search and session metrics. Uses temporary indexes."""
import html
import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

KIT = Path(__file__).resolve().parents[1] / "session-master-kit"


def load(name):
    """Import the dashboard module NAME from the kit folder."""
    spec = importlib.util.spec_from_file_location(name, KIT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dashboard = load("dashboard")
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
        snap = dict(project="Demo", generated_at="", kit_version="1.0.0", procs=[], by_activity=[],
                    open_tasks=[], open_questions=[], by_provider={}, master=dict(name="", alive=False),
                    general_settings={"providers_catalog": []},
                    context=dict(provider="", model="", last_tokens=0, soft=1, hard=2),
                    totals=dict(est_usd=0, cache_hit_pct=0, cache_read=0, total_in=0, fresh=0, rereads=0, transcripts=0))
        url = dashboard._view.REPOSITORY_URL
        self.assertIn('href="' + url + '"', dashboard.render_html(snap, auto_refresh=False))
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
        with patch.object(d.M, "kit_version", return_value="10.7.0"), patch.object(d.M, "t_load", return_value=("", [], [])), \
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

    def test_ca_bundle_fallback(self):
        """Check: ca bundle fallback."""
        import ssl
        d = dashboard
        empty = MagicMock()
        empty.cert_store_stats.return_value = {"x509_ca": 0}
        calls = []
        def create(cafile=None):
            """Fake ssl.create_default_context: record CAFILE and return a marker."""
            calls.append(cafile)
            return empty if cafile is None else "ctx:" + cafile
        with patch.object(ssl, "create_default_context", side_effect=create), \
             patch.object(d.os.path, "isfile", side_effect=lambda p: p == d._CA_BUNDLES[1]):
            self.assertEqual(d._kit_ssl_context(), "ctx:" + d._CA_BUNDLES[1])
        self.assertEqual(calls, [None, d._CA_BUNDLES[1]])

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
        fake = MagicMock()
        fake.ledger_events.return_value = evs
        with patch.object(d.M, "_submod", return_value=fake):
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
        top = dashboard._view._render_task_cards([dict(base, completed_model="opus", completed_tier="top", completed_by="agent")], [], html.escape)
        self.assertNotIn("master-m", top)
        self.assertIn("opus [top]", top)
        self.assertIn("#d29922", top)
        mst = dashboard._view._render_task_cards([dict(base, completed_model="sonnet", completed_tier="mid", completed_by="master")], [], html.escape)
        self.assertIn("(master)", mst)
        self.assertNotIn("#d29922", mst)

    def test_upgrade(self):
        """Check: upgrade."""
        d = dashboard
        with patch.object(d.M, "kit_version", return_value="10.9.0"), patch.object(d.M, "t_load", return_value=("", [], [])) as tasks, \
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
        with patch.object(dashboard.M, "t_load", return_value=("", tasks, tasks)), \
             patch.object(dashboard, "_load_task_progress_db", return_value=({}, {})), \
             patch.object(dashboard, "_load_task_priority_overrides", return_value={}), \
             patch.object(dashboard, "_load_task_model_overrides", return_value={}), \
             patch.object(dashboard.M._submod("ledger"), "ledger_events", return_value=[]):
            _, rows = dashboard._collect_tasks_detail()
            done = dashboard._collect_recent_done_tasks()
        self.assertEqual([row["project"] for row in rows], ["", 'Kit & "Tools"'])
        self.assertEqual(done[0]["project"], rows[1]["project"])
        cards = dashboard._render_task_cards(rows, [], html.escape)
        self.assertIn("Unassigned", cards)
        self.assertIn("data-project='Kit &amp; &quot;Tools&quot;'", cards)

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
        shutil.copytree(KIT, self.kit, ignore=shutil.ignore_patterns(".state", "plugins", "briefs", "__pycache__"))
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
        self.assertIn("data-edit-task='1'", d._render_task_cards([task], [], html.escape, closable=True))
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
        d._save_task_model_override(1, "ollama", "existing")
        with patch.object(d.P, "probe_ollama_models", side_effect=AssertionError("unexpected probe")):
            self.assertTrue(d._edit_task(1, "Again", desc, {"provider": "ollama", "model": "existing"})[0])
        task = d._lookup_open_task(1)[0]
        self.assertTrue(task["editable"])
        self.assertEqual((task["state"], task["title"], task["task"]), ("idle", "Again", desc))
        self.assertEqual((task["project"], task["importance"], task["category"], task["est_seconds"]), ("Test", "high", "kit", 1800))
        self.assertEqual(task["override_model"], "existing")
        self.assertEqual(list(d.TP._load_ledger_titles(str(self.root))), [1])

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
        self.assertIn("data-reset-task='1'", d._render_task_cards(done, [], html.escape, resettable=True))
        self.assertNotIn("data-reset-task", d._render_task_cards(done, [], html.escape))
        ok, msg = d._reset_task("T1")
        self.assertTrue(ok, msg)
        self.assertTrue(self.ledger.read_bytes().startswith(before))
        self.assertEqual(json.loads(self.ledger.read_text().splitlines()[-1])["event"], "reopen")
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
        self.assertNotIn("</script>", d._safe_json_for_script(task))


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

    def test_shutdown_endpoint(self):
        """POST /api/shutdown stops the server only for a same-origin request with the right server id, and GET never does."""
        import socket, threading, time, urllib.request, urllib.error
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CLAUDE_RAG_DIR=tmp, CLAUDE_MASTER_DIR=tmp, SESSION_MASTER_DIR=tmp, MASTER_NO_STATS="1",
                       AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1")
            proc = subprocess.Popen([sys.executable, "-I", str(KIT / "dashboard.py"), "--port", str(port)], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=tmp)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    try:
                        sid = json.load(urllib.request.urlopen(base + "/api/server-id", timeout=5))["server_id"]
                        break
                    except Exception:
                        time.sleep(0.2)
                else:
                    self.fail("dashboard did not start")
                def post(origin):
                    """POST a shutdown request with the given Origin header and return the status code."""
                    h = {"Content-Type": "application/json"}
                    if origin:
                        h["Origin"] = origin
                    req = urllib.request.Request(base + "/api/shutdown", json.dumps({"server_id": sid}).encode(), h)
                    try:
                        return urllib.request.urlopen(req, timeout=10).status
                    except urllib.error.HTTPError as err:
                        return err.code
                self.assertEqual(post("http://evil.example"), 403)
                self.assertEqual(post(None), 403)
                try:	# a GET must not shut the server down; a slow reply (timeout) is not a failure of this check
                    urllib.request.urlopen(base + "/api/shutdown", timeout=15)
                except Exception:
                    pass
                self.assertIsNone(proc.poll())
                self.assertEqual(post(base), 202)
                self.assertEqual(proc.wait(timeout=15), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()

    def test_origin_host_and_dash_description(self):
        """Requests with a foreign Host header and POSTs from a foreign Origin are refused with 403."""
        import socket, time, http.client, urllib.request
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CLAUDE_RAG_DIR=tmp, CLAUDE_MASTER_DIR=tmp, SESSION_MASTER_DIR=tmp, MASTER_NO_STATS="1",
                       AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1")
            proc = subprocess.Popen([sys.executable, "-I", str(KIT / "dashboard.py"), "--port", str(port)], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=tmp)
            try:
                for _ in range(100):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=5)
                        break
                    except Exception:
                        time.sleep(0.2)
                def req(method, path, headers, body=None):
                    """Send a raw HTTP request with the given headers and return (status, body)."""
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    c.putrequest(method, path, skip_host=True)
                    for k, v in headers.items():
                        c.putheader(k, v)
                    c.putheader("Content-Length", str(len(body or b"")))
                    c.endheaders(body or None)
                    return c.getresponse().status
                good = {"Host": f"127.0.0.1:{port}"}
                self.assertEqual(req("GET", "/api/server-id", good), 200)
                self.assertEqual(req("GET", "/api/snapshot", {"Host": "evil.example"}), 403)  # F2
                body = b'{"x": 1}'
                for origin in ("http://localhost.evil.com", "http://127.0.0.1:1", "http://127.0.0.1.evil.com"):  # F1
                    self.assertEqual(req("POST", "/api/t-close", dict(good, Origin=origin), body), 403)
            finally:
                proc.terminate()
                proc.wait(timeout=10)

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
            run = lambda *a: subprocess.run([sys.executable, "-I", str(KIT / "master.py"), "t-add", *a], env=env, cwd=tmp,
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

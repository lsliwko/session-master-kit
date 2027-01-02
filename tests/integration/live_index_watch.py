#!/usr/bin/env python3
"""index-watch.py and the rag_index example plugin: start/status/stop, a round indexes code and docs, no query-metric rows from
background rounds, pid takeover, failing rounds are reported, the plugin starts the watcher from a session hook.

Each test uses a temp project with its own state/index folders; the watcher runs for real (--every 1) and is stopped in tearDown.
Usage: test-kit-index-watch.py [KIT_ROOT] (default: the repository root above this file).
"""
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), ".."))
KIT = os.path.join(ROOT, "session-master-kit")
pid_alive = tkit.load("platform_compat").pid_alive
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SMK_SEARCH_NO_METRICS", "MASTER_NO_PLUGINS")


class Watch(unittest.TestCase):
    """The watcher against a temp project holding one doc and one Python file."""

    def setUp(self):
        """Create the project, state and rag folders and the environment."""
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitindexwatch-"))
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, "docs"))
        os.makedirs(os.path.join(self.proj, ".claude"))
        self.script = tkit.kit_path("index-watch", root=self.tmp)
        tkit.copy_kit(os.path.dirname(self.script), KIT)
        self.write("docs/a.md", "# Alpha\n\nalpha original text\n")
        self.write("src.py", "def first_function():\n    return 1\n")
        self.state = os.path.join(self.tmp, "state")
        self.rag = os.path.join(self.tmp, "rag")
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.rag, MASTER_NO_STATS="1")
        self.pids = set()	# every watcher pid this test started

    def tearDown(self):
        """Stop the watcher (and kill a leftover process) and remove the temp project."""
        self.watch("stop")
        end = time.time() + 100
        while time.time() < end and any(pid_alive(p) for p in self.pids):
            time.sleep(0.2)
        left = [p for p in self.pids if pid_alive(p)]
        for pid in left:
            tkit.signal_fixture(pid, getattr(signal, "SIGKILL", signal.SIGTERM), self.script)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(left, [], "watcher still alive after stop")

    def write(self, rel, text):
        """Write TEXT to REL under the project."""
        p = os.path.join(self.proj, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)

    def watch(self, *args):
        """Run index-watch.py ARGS and return its stdout."""
        r = subprocess.run([sys.executable, "-I", self.script] + list(args), cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
        self.pids.update(int(x) for x in re.findall(r"started pid (\d+)", r.stdout))
        return r.stdout + r.stderr

    def state_path(self):
        """Path of the watcher state file."""
        return os.path.join(self.state, "rag-index-watch.json")

    def state_rec(self):
        """The watcher state record, or {}."""
        try:
            with open(self.state_path(), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def wait(self, cond, what, secs=60):
        """Poll COND every 0.2 s for SECS seconds; fail with WHAT when it never holds."""
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return
            time.sleep(0.2)
        self.fail("timeout: " + what)

    def count(self, db, sql):
        """Run SQL on the index database DB (file name in the rag folder); -1 while it does not exist or is not ready."""
        try:
            c = sqlite3.connect(os.path.join(self.rag, db))
            try:
                return c.execute(sql).fetchone()[0]
            finally:
                c.close()
        except sqlite3.Error:
            return -1

    def started(self, every=1):
        """Start the watcher and return its pid."""
        out = self.watch("start", "--every", str(every))
        self.assertIn("started pid", out)
        self.wait(lambda: self.state_rec().get("last_round"), "first round")
        return self.state_rec()["pid"]

    def test_start_status_stop(self):
        """status before start, start, status while running, stop, process gone, status after."""
        self.assertIn("not running", self.watch("status"))
        pid = self.started()
        self.assertTrue(pid_alive(pid))
        out = self.watch("status")
        self.assertIn("running pid %d" % pid, out)
        self.assertIn("every 1.00 s", out)
        self.assertIn("stopped pid %d" % pid, self.watch("stop"))
        self.wait(lambda: not pid_alive(pid), "process exit")
        self.assertIn("not running", self.watch("status"))
        self.assertIn("not running", self.watch("stop"))

    def test_start_twice_is_noop(self):
        """A second start reports the running pid and starts no second process."""
        pid = self.started()
        out = self.watch("start")
        self.assertIn("running pid %d" % pid, out)
        self.assertEqual(self.state_rec()["pid"], pid)

    def test_round_indexes_code_and_docs(self):
        """A round builds both indexes; later edits (a new function, a new doc text) show up without any manual index."""
        self.started()
        self.wait(lambda: self.count("code.sqlite", "select count(*) from sym where name='first_function'") == 1, "code index")
        self.wait(lambda: self.count("docs.sqlite", "select count(*) from chunks") >= 1, "doc index")
        self.write("src.py", "def first_function():\n    return 1\n\ndef zebra_function():\n    return 2\n")
        self.write("docs/a.md", "# Alpha\n\nzebrafish brand new text\n")
        os.utime(os.path.join(self.proj, "src.py"), (2000000000, 2000000000))
        os.utime(os.path.join(self.proj, "docs", "a.md"), (2000000000, 2000000000))
        self.wait(lambda: self.count("code.sqlite", "select count(*) from sym where name='zebra_function'") == 1, "code re-index")
        self.wait(lambda: self.count("docs.sqlite", "select count(*) from chunks where text like '%zebrafish%'") >= 1, "doc re-index")

    def test_no_metrics_rows(self):
        """Background rounds write no sqlite-metrics.jsonl rows; a manual query afterwards does."""
        first = self.started() and self.state_rec()["last_round"]
        self.wait(lambda: self.state_rec().get("last_round") != first, "second round")
        mp = os.path.join(self.state, "sqlite-metrics.jsonl")
        self.assertFalse(os.path.exists(mp), "rounds must not record metrics")
        self.watch("stop")
        r = subprocess.run([sys.executable, "-I", tkit.kit_path("code-search", folder=KIT), "def", "first_function"], cwd=self.proj, env=self.env,
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(mp))
        with open(mp, encoding="utf-8") as f:
            rows = [json.loads(l) for l in f]
        self.assertEqual([x["op"] for x in rows], ["def"])

    def test_takeover(self):
        """A state file naming another pid stops the old watcher; a new start then runs one new watcher."""
        old = self.started()
        rec = self.state_rec()
        gone = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
        gone.wait()
        rec["pid"] = gone.pid
        with open(self.state_path(), "w", encoding="utf-8") as f:
            json.dump(rec, f)
        self.wait(lambda: not pid_alive(old), "old watcher exits")
        self.assertIn("not running", self.watch("status"))
        self.assertIn("started pid", self.watch("start", "--every", "1"))
        self.wait(lambda: self.state_rec().get("pid") not in (gone.pid, None), "new watcher registers")
        new = self.state_rec()["pid"]
        self.assertNotEqual(new, old)
        self.assertTrue(pid_alive(new))
        self.assertFalse(pid_alive(old))

    def test_sigterm_clears_pid(self):
        """SIGTERM ends the loop and clears the pid in the state file."""
        # Own the child directly so the signal guard can verify its live Popen handle.
        with subprocess.Popen([sys.executable, "-I", self.script, "run", "--every", "1"], cwd=self.proj, env=self.env) as child:
            try:
                self.wait(lambda: self.state_rec().get("last_round"), "first round")
                self.assertEqual(self.state_rec()["pid"], child.pid)
                self.assertTrue(tkit.signal_fixture(child.pid, signal.SIGTERM, self.script))
                self.assertEqual(child.wait(timeout=300), 0)
                self.assertIsNone(self.state_rec()["pid"])
            finally:
                if child.poll() is None:
                    child.kill()

    def test_failing_round_reported(self):
        """A failing index script is reported in status and in the log; the loop keeps running."""
        self.started()
        self.wait(lambda: self.count("code.sqlite", "select count(*) from sym") >= 1, "code index")
        c = sqlite3.connect(os.path.join(self.rag, "code.sqlite"))
        c.execute("insert or replace into meta values('root', '/nonexistent/other/project')")
        c.commit()
        c.close()
        self.wait(lambda: "code-search.py exit" in (self.state_rec().get("last_error") or ""), "error recorded")
        pid = self.state_rec()["pid"]
        self.assertTrue(pid_alive(pid))
        self.assertIn("last error", self.watch("status"))
        with open(os.path.join(self.state, "rag-index-watch.log"), encoding="utf-8") as f:
            self.assertIn("code-search.py exit", f.read())

    @unittest.skipUnless(shutil.which("ps"), "the nice value is read with `ps`, which this system lacks")
    def test_runs_at_low_priority(self):
        """The watcher process runs with nice 19 (or 20 when started from a niced run)."""
        pid = self.started()
        r = subprocess.run(["ps", "-o", "ni=", "-p", str(pid)], capture_output=True, text=True)
        self.assertGreaterEqual(int(r.stdout.strip()), 19)	# 20 when the suite itself runs niced


class Plugin(unittest.TestCase):
    """The rag_index example plugin started by the session hook of a kit installed in a temp project."""

    def setUp(self):
        """Install a copy of the kit with the plugin into a temp project."""
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitindexwatch-"))
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, "docs"))
        os.makedirs(os.path.join(self.proj, ".claude"))
        os.makedirs(os.path.join(self.proj, ".git"))
        tkit.copy_kit(os.path.join(self.proj, "session-master-kit"), KIT, skip=("__pycache__", ".state", ))
        os.makedirs(os.path.join(self.proj, "session-master-kit", "plugins"), exist_ok=True)
        shutil.copy(os.path.join(ROOT, "examples", "plugins", "rag_index.py"), os.path.join(self.proj, "session-master-kit", "plugins", "rag_index.py"))
        with open(os.path.join(self.proj, "docs", "a.md"), "w", encoding="utf-8") as f:
            f.write("# Alpha\n\nalpha text\n")
        self.state = os.path.join(self.tmp, "state")
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=os.path.join(self.tmp, "rag"),
                        CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")

    def tearDown(self):
        """Stop the watcher and remove the temp project."""
        subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", "index-watch.py"), "stop"],
                       cwd=self.proj, env=self.env, capture_output=True, timeout=300)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def config(self, plugin_cfg):
        """Write the project configuration with the rag_index plugin settings."""
        with open(os.path.join(self.proj, ".claude", "session-master-config.json"), "w", encoding="utf-8") as f:
            json.dump({"plugins": {"rag_index": plugin_cfg}}, f)

    def hook(self, name, payload):
        """Run `master.py NAME` with the JSON PAYLOAD on stdin."""
        return subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", "master.py"), name], input=json.dumps(payload),
                              cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)

    def pid(self):
        """The watcher pid from the state file, or None."""
        try:
            with open(os.path.join(self.state, "rag-index-watch.json"), encoding="utf-8") as f:
                return json.load(f).get("pid")
        except (OSError, ValueError):
            return None

    def wait_pid(self, want):
        """Wait up to 20 s until a live watcher exists (WANT True) or none does (WANT False)."""
        end = time.time() + 100
        while time.time() < end:
            p = self.pid()
            if bool(p and pid_alive(p)) == want:
                return p
            time.sleep(0.2)
        self.fail("watcher state did not become " + str(want))

    def test_session_hook_starts_watcher(self):
        """session-hook and prompt-hook start the watcher with the configured interval; a second hook keeps the same pid."""
        self.config({"enabled": True, "every": 7})
        r = self.hook("session-hook", {"source": "startup", "session_id": "s1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        pid = self.wait_pid(True)
        with open(os.path.join(self.state, "rag-index-watch.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["every"], 7)
        self.assertEqual(self.hook("prompt-hook", {"prompt": "hello", "session_id": "s1"}).returncode, 0)
        self.assertEqual(self.pid(), pid)

    def test_prompt_hook_restarts_stopped_watcher(self):
        """After a stop for restart the next prompt hook starts the watcher again."""
        self.config({"every": 3})
        self.hook("prompt-hook", {"prompt": "hello", "session_id": "s1"})
        pid = self.wait_pid(True)
        subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", "index-watch.py"), "stop", "--restart"], cwd=self.proj, env=self.env,
                       capture_output=True, timeout=300)
        end = time.time() + 60
        while pid_alive(pid) and time.time() < end:
            time.sleep(0.2)
        self.hook("prompt-hook", {"prompt": "again", "session_id": "s1"})
        new = self.wait_pid(True)
        self.assertNotEqual(new, pid)

    def test_disabled_plugin_starts_nothing(self):
        """"enabled": false keeps the watcher off."""
        self.config({"enabled": False})
        self.hook("session-hook", {"source": "startup", "session_id": "s1"})
        self.hook("prompt-hook", {"prompt": "hello", "session_id": "s1"})
        time.sleep(1.5)
        self.assertIsNone(self.pid())


if __name__ == "__main__":
    sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Offline usage, hint, project registration and read-only search tests."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import sqlite_fixture  # noqa: E402
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"


def _kit_loader():
    """Load the kit's source loader for direct unit tests."""
    path = Path(tkit.kit_path("kit_loader", folder=KIT))
    return tkit.kit_loader(path)


class IndexUse(unittest.TestCase):
    """One installed project with isolated state, transcripts and home."""

    def setUp(self):
        """Copy only the installed kit into a temporary project."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / "project"
        self.state = self.base / "state"
        self.logs = self.base / "logs"
        self.rag = self.project / ".smk" / "db"
        self.state.mkdir(parents=True, exist_ok=True)
        self.rag.mkdir(parents=True)
        self.kit = self.project / KIT.name
        tkit.copy_kit(self.kit, KIT, skip=(".state", "__pycache__", "plugins", "session-master*.json", ))
        self.home = self.base / "home"
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "MASTER_", "CLAUDE_", "GEMINI_", "CODEX_", "CODE_SEARCH_"))}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), SESSION_MASTER_DIR=str(self.state),
                        SESSION_MASTER_PROJECT_DIR=str(self.project), MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1",
                        SESSION_MASTER_HELPER_LLM="0", CLAUDE_TRANSCRIPTS_DIR=str(self.logs),
                        CODEX_TRANSCRIPTS_DIR=str(self.logs / "codex"), GEMINI_CLI_TRANSCRIPTS_DIR=str(self.logs / "gemini"),
                        ANTIGRAVITY_BRAIN_DIR=str(self.logs / "brain"))
        (self.project / "docs").mkdir()
        (self.project / "src").mkdir()

    def call(self, *args, script="master.py", payload=None, code=0):
        """Run a kit CLI and check its exit status."""
        r = subprocess.run([sys.executable, "-I", str(self.kit / script), *args], cwd=self.project, env=self.env,
                           input=json.dumps(payload) if payload else "", capture_output=True, text=True, timeout=45)
        self.assertEqual(r.returncode, code, r.stderr + r.stdout)
        return r.stdout

    def transcript(self, rel, *records):
        """Write a test transcript without relying on host tools."""
        path = self.logs / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def test_agents(self):
        """Count normalized events once per invocation, resolve agent IDs, and keep unavailable logs unknown."""
        calls = [("Bash", {"command": "python3 -I tools/code-search.py def Widget && grep -n x f | sed -n '3p'"}),
                 ("Bash", {"command": "rg term src\ncat file"}), ("Bash", {"command": "echo 'grep src'"}),
                 ("Bash", {"command": "python3 doc-search.py index"}), ("Grep", {}),
                 ("Read", {"file_path": "a"}), ("Read", {"offset": 2}), ("mcp__session-master-search__search_docs", {})]
        self.transcript("main.jsonl", {})
        self.transcript("main/subagents/agent-abc.jsonl", {"type": "assistant", "message": {"model": "test-model",
                        "usage": {"input_tokens": 5}, "content": [{"type": "tool_use", "name": n, "input": a} for n, a in calls]}})
        self.transcript("main/subagents/agent-bad.jsonl", {})
        agents = [dict(kind="agent", agent="job", agent_id="abc"), dict(kind="agent", agent="missing", provider="opencode")]
        (self.state / "procs.json").write_text(json.dumps(agents))
        rows = {r["job"]: r for r in json.loads(self.call("index-use", "--json"))}
        self.assertEqual(rows["job"], dict(job="job", model="test-model", provider="claude", cli=1, mcp=1,
                                          index_searches=2, greps=4, whole_reads=2))
        self.assertEqual(rows["bad"]["cli"], "unknown")
        self.assertEqual(rows["missing"]["greps"], "unknown")
        self.assertEqual(len(rows), 3)
        self.assertIn("index searches 2", self.call("index-use", "abc"))
        self.assertNotIn("WARNING", self.call("index-use", "job"))
        self.assertIn("whole-file reads unknown", self.call("index-use", "absent"))

    def test_shell_and_unknown(self):
        """An array shell, a provider alias, an incomplete command and an empty log stay distinct."""
        usage = _kit_loader().load("unit_index", str(self.kit / "index_use.py"))
        cmds = ["bash", "-lc", "python3 -X utf8 code-search.py callers method; cat a; sed -ne '1p' a"]
        self.assertEqual([key for key, _, _ in usage.shell_calls(cmds)], ["cli", "whole_reads", "greps"])
        self.assertEqual(list(usage.shell_calls("echo 'unfinished")), [])
        self.assertEqual(list(usage.shell_calls("python -I")), [])
        self.transcript("main.jsonl", {})
        self.transcript("main/subagents/agent-zero.jsonl", {"type": "assistant", "message": {
            "id": "a", "usage": {"input_tokens": 1}, "content": []}})
        self.assertIn("index searches 0", self.call("index-use", "zero"))
        self.transcript("other.jsonl", {})
        self.transcript("other/subagents/agent-zero.jsonl", {})
        self.assertIn("index searches unknown", self.call("index-use", "zero"))

    def test_done(self):
        """Completion adds one line, with a warning for repeated scans and no search."""
        self.transcript("main.jsonl", {})
        self.transcript("main/subagents/agent-scan.jsonl", {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "grep x f"}}] * 10}})
        out = self.call("agent-done", "scan", "--tokens", "1")
        self.assertEqual(out.count("index searches"), 1)
        self.assertIn("greps 10, whole-file reads 0 WARNING", out)

    def test_other_formats(self):
        """Codex launch links, Gemini CLI JSON and Antigravity agent logs use the statistics parsers."""
        cwd = str(self.project)
        self.transcript("codex/rollout-time-parent.jsonl", {"type": "session_meta", "payload": {"cwd": cwd}},
                        {"type": "response_item", "payload": {"type": "function_call", "name": "spawn_agent",
                         "call_id": "1", "arguments": json.dumps({"message": "docs/agent-status/task.md"})}},
                        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "1",
                         "output": json.dumps({"agent_id": "child"})}})
        self.transcript("codex/rollout-time-child.jsonl", {"type": "session_meta", "payload": {"cwd": cwd}},
                        {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
                         "arguments": json.dumps({"cmd": "python3 -I doc-search.py q hello"})}})
        self.transcript("gemini/hash/chats/session-xyz.json", {"cwd": cwd, "messages": [{"type": "gemini", "toolCalls": [
            {"name": "search_code"}, {"name": "run_shell_command", "args": {"command": "rg a src"}}]}]})
        self.transcript("brain/parent/.system_generated/logs/transcript.jsonl", {"cwd": cwd, "conversationId": "abcd1234"})
        self.transcript("brain/abcd1234/.system_generated/logs/transcript.jsonl", {"type": "PLANNER_RESPONSE", "cwd": cwd,
                        "tool_calls": [{"name": "run_command", "args": {"CommandLine": "cat a"}},
                                       {"name": "read_file", "args": {"StartLine": 1, "EndLine": 3}}]})
        self.assertIn("index searches 1 (CLI 1", self.call("index-use", "task"))
        self.assertIn("MCP 1), greps 1", self.call("index-use", "xyz"))
        self.assertIn("whole-file reads 1", self.call("index-use", "abcd1234"))
        self.assertEqual({r["job"] for r in json.loads(self.call("index-use", "--json"))}, {"task", "abcd1234"})

    def test_hook(self):
        """Hints preserve default permissions, consider indexed directories only, and can be disabled."""
        def hook(command, sid="one"):
            """Return a shell hook's complete response."""
            return self.call("hook", payload={"session_id": sid, "tool_name": "Bash", "tool_input": {"command": command}})
        self.assertFalse(hook("rg term docs"))
        for name in ("code", "docs"):
            (self.rag / (name + ".sqlite")).write_bytes(b"no database access")
        (self.project / "src/a.py").touch()
        for cmd in ("grep -n term src/a.py", "rg term src/a.py", "echo 'rg term docs'", "grep -R x tmp"):
            self.assertFalse(hook(cmd))
        first = hook("grep -rn term src")
        self.assertIn("code-search.py q", first)
        self.assertNotIn("permissionDecision", first)
        self.assertFalse(hook("rg term src"))
        self.assertIn("doc-search.py q", hook("rg term docs"))
        self.assertEqual(hook("rg term .", "two").count("-search.py"), 2)
        (self.kit / "session-master-config.json").write_text('{"antigravity_shell_default": "ask"}')
        result = json.loads(self.call("hook", payload={"conversationId": "host",
                            "toolCall": {"name": "run_command", "args": {"CommandLine": "rg term src"}}}))
        self.assertEqual(result["decision"], "ask")
        self.assertIn("code-search.py", result["reason"])
        result = json.loads(self.call("hook", payload={"hook_event_name": "beforeShellExecution",
                            "conversation_id": "cursor", "command": "rg term docs"}))
        self.assertIn("doc-search.py", result["agentMessage"])
        (self.kit / "session-master-config.json").write_text('{"index_hints": false}')
        self.assertFalse(hook("rg term docs", "three"))

    def test_installer_offer(self):
        """The installer forwards the report command from the project and offers no search server."""
        target = self.base / "new"
        target.mkdir()
        self.assertNotIn("--mcp", self.call("--help", script="installer.py"))
        self.assertNotIn("--mcp", self.call("install", str(target), "--dry-run", script="installer.py"))
        self.assertEqual(json.loads(self.call("index-use", "--json", script="installer.py")), [])

    def test_setup(self):
        """Merge hooks for several hosts once, keeping custom entries and leaving MCP settings alone."""
        args = ["setup", "--yes", "--provider", "claude", "--provider", "gemini-cli"]
        gemini = self.project / ".gemini/settings.json"
        gemini.parent.mkdir()
        gemini.write_text('{"mcpServers":{"other":{}}}')
        for _ in range(2):
            self.call(*args, script="installer.py")
        self.assertIn("hooks", json.loads(gemini.read_text()))
        self.assertEqual(json.loads(gemini.read_text())["mcpServers"], {"other": {}})
        self.assertEqual(sorted(p.name for p in gemini.parent.iterdir()), ["settings.json"])
        self.assertEqual(len(tkit.kept(gemini, "old", self.env)), 1)
        self.assertFalse((self.project / ".mcp.json").exists())

    def test_detection(self):
        """Detect a configured host without an explicit provider."""
        (self.home / ".claude").mkdir()
        self.assertIn("Hook hosts: claude", self.call("setup", "--dry-run", script="installer.py"))

    def test_read_only(self):
        """Force a writable open failure on real indexes, including a path requiring URI escaping."""
        self.env["SESSION_MASTER_RAG_DIR"] = str(self.rag / "a # b")
        (self.project / "docs/file.md").write_text("# Needle\n\nNeedle text\n")
        (self.project / "src/file.py").write_text("def needle():\n    return 1\n")
        loader = _kit_loader()
        for script in ("code-search", "doc-search"):
            self.call("index", script=script + ".py")
            with mock.patch.dict(os.environ, self.env, clear=True):
                mod = loader.load("test_search", str(self.kit / (script + ".py")))
                real = sqlite3.connect
                opened = []
                def restricted(path, **kwargs):
                    """Reject any writable connection, including a writable SQLite URI."""
                    if not kwargs.get("uri") or "mode=ro" not in path:
                        raise sqlite3.OperationalError("unable to open database file")
                    conn = real(path, **kwargs)
                    opened.append(conn)
                    self.addCleanup(conn.close)
                    return conn
                with mock.patch.object(sqlite3, "connect", restricted), mock.patch.object(sys, "argv", [script, "q", "needle"]), \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                    mod.main()
                self.assertIn("needle", output.getvalue().lower())
                self.assertEqual(output.getvalue().count("may be stale"), 1)
                self.assertTrue(opened)
                for conn in opened:
                    with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
                        conn.execute("SELECT 1")


class ReadOnlyOpen(unittest.TestCase):
    """query_connection on a database that must not be written."""

    def setUp(self):
        """One database file, reported as not writable."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name).resolve() / "index.sqlite"
        sqlite3.connect(self.db).close()
        patcher = mock.patch.object(sys, "path", [str(KIT)] + sys.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        modules = mock.patch.dict(sys.modules)  # other tests leave the smk package of a temporary copy loaded
        modules.start()
        self.addCleanup(modules.stop)
        for name in [n for n in sys.modules if n.split(".")[0] == "smk"]:
            del sys.modules[name]
        from smk.search import index_use
        self.module = index_use

    def query(self):
        """Open through the read-only path."""
        with mock.patch.object(os, "access", lambda *a: False), contextlib.redirect_stdout(io.StringIO()):
            return self.module.query_connection(self.db, None, None, None)

    def test_failed_open_closes_its_connection(self):
        """A damaged file or Ctrl-C leaves no open handle and comes out unchanged."""
        for error in (sqlite3.DatabaseError("planted"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__), sqlite_fixture.recorded(0, error) as (opened, _):
                with self.assertRaises(type(error)) as raised:
                    self.query()
                self.assertIs(raised.exception, error)
                self.assertEqual([sqlite_fixture.is_open(c) for c in opened], [False])

    def test_failed_connect(self):
        """An error of connect itself comes out unchanged."""
        error = KeyboardInterrupt()
        with mock.patch.object(sqlite3, "connect", side_effect=error), self.assertRaises(KeyboardInterrupt) as raised:
            self.query()
        self.assertIs(raised.exception, error)

    def test_immutable_fallback(self):
        """OperationalError closes the first connection and opens an immutable one; with a filled WAL it comes out."""
        error = sqlite3.OperationalError("planted")
        with sqlite_fixture.recorded(0, error) as (opened, _):
            con = self.query()
        self.assertEqual([sqlite_fixture.is_open(c) for c in opened], [False, True])
        con.close()
        Path(str(self.db) + "-wal").write_bytes(b"x")
        with sqlite_fixture.recorded(0, error) as (opened, _):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                self.query()
        self.assertIs(raised.exception, error)
        self.assertEqual([sqlite_fixture.is_open(c) for c in opened], [False])


if __name__ == "__main__":
    unittest.main()

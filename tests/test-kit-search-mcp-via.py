#!/usr/bin/env python3
"""MCP search metrics (`via`), dashboard CLI/MCP split, `smk setup --mcp` merge and reread-guard `search_dir`."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[1]).resolve()
KIT = ROOT / "session-master-kit"
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA")


class McpVia(unittest.TestCase):
    """Searches through the MCP server and the CLI in a temporary project."""

    def setUp(self):
        """Create a project with a copy of the kit, one document and isolated state/index folders."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.proj = self.tmp / "proj"
        (self.proj / "docs").mkdir(parents=True)
        (self.proj / ".claude").mkdir()
        (self.proj / "docs/a.md").write_text("# Alpha\n\nalpha searchable text\n")
        self.kit = self.proj / "session-master-kit"
        self.kit.mkdir()
        for source in [*KIT.glob("*.py"), KIT / "VERSION"]:
            shutil.copy(source, self.kit)
        shutil.copytree(KIT / "assets", self.kit / "assets")
        shutil.copytree(KIT / "templates", self.kit / "templates")
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.env.update(CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_MASTER_DIR=str(self.tmp / "state"),
                        CLAUDE_RAG_DIR=str(self.tmp / "rag"), MASTER_NO_STATS="1")
        self.metrics = self.tmp / "state/sqlite-metrics.jsonl"

    def rows(self):
        """Return the recorded metric rows."""
        if not self.metrics.exists():
            return []
        return [json.loads(line) for line in self.metrics.read_text().splitlines() if line.strip()]

    def test_via_recorded(self):
        """An MCP call writes rows with via=mcp; a CLI call writes rows without via."""
        subprocess.run([sys.executable, "-I", str(self.kit / "doc-search.py"), "q", "--", "alpha"], cwd=self.proj, env=self.env,
                       capture_output=True, timeout=60)  # exit 1 = nothing found; the metrics row is written either way
        cli_rows = [r for r in self.rows() if r.get("tool") == "doc-search"]
        self.assertTrue(cli_rows)
        self.assertTrue(all("via" not in r for r in cli_rows))
        before = len(self.rows())
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "search_docs", "arguments": {"query": "alpha"}}}
        out = subprocess.run([sys.executable, "-I", str(self.kit / "search-mcp.py")], cwd=self.proj, env=self.env,
                             input=json.dumps(request) + "\n", capture_output=True, text=True, timeout=60, check=True).stdout
        self.assertNotIn("error", json.loads(out))
        mcp_rows = self.rows()[before:]
        self.assertTrue(mcp_rows)
        self.assertTrue(all(r.get("via") == "mcp" for r in mcp_rows))

    def test_dashboard_split(self):
        """The dashboard reports MCP reads under a separate key and renders four RAG rows."""
        self.metrics.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        rows = [{"ts": now, "db": "rag/docs.sqlite", "tool": "doc-search", "op": "q", "ms": 5, "ok": True, "result_count": 2},
                {"ts": now, "db": "rag/docs.sqlite", "tool": "doc-search", "op": "q", "ms": 7, "ok": True, "result_count": 0, "via": "mcp"}]
        self.metrics.write_text("".join(json.dumps(r) + "\n" for r in rows))
        out = subprocess.run([sys.executable, "-I", str(self.kit / "dashboard.py"), "--json"], cwd=self.proj, env=self.env,
                             capture_output=True, text=True, timeout=60, check=True).stdout
        reads = json.loads(out)["sqlite"]["rag_reads"]
        self.assertEqual(reads["doc-search"]["read_count"], 1)
        self.assertEqual(reads["doc-search via MCP"]["read_count"], 1)
        self.assertEqual(reads["doc-search via MCP"]["empty_reads"], 1)
        page = subprocess.run([sys.executable, "-I", str(self.kit / "dashboard.py"), "--once"], cwd=self.proj, env=self.env,
                              capture_output=True, text=True, timeout=60, check=True).stdout
        for label in ("Docs RAG (CLI)", "Docs RAG (MCP)", "Code RAG (CLI)", "Code RAG (MCP)"):
            self.assertIn(label, page)

    def test_setup_mcp_merge(self):
        """`smk setup --mcp` adds the server, keeps other servers, and is idempotent."""
        target = self.tmp / "target"
        target.mkdir()
        (target / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
        cmd = [sys.executable, "-I", str(KIT / "installer.py"), "setup", str(target), "--mcp", "--yes", "--provider", "claude"]
        env = dict(self.env, HOME=str(self.tmp))
        for _ in range(2):
            subprocess.run(cmd, cwd=self.tmp, env=env, capture_output=True, text=True, timeout=120, check=True)
        servers = json.loads((target / ".mcp.json").read_text())["mcpServers"]
        self.assertEqual(servers["other"], {"command": "x"})
        self.assertEqual(servers["session-master-search"]["args"], ["-I", "session-master-kit/search-mcp.py"])
        self.assertEqual(len(list(target.glob(".mcp.json.bak*"))), 1)

    def test_reread_search_dir(self):
        """`reread_guard.search_dir` replaces the folder named in the reread and large-file nudges."""
        (self.kit / "session-master-config.json").write_text(json.dumps({"reread_guard": {"search_dir": "tools/kit/"}}))
        env = dict(self.env, REREAD_GUARD_THRESHOLD="2")
        big = self.proj / "big.py"
        big.write_text("x = 1\n" * 500)
        doc = self.proj / "docs/a.md"
        out = ""
        for path in (big, doc, doc, doc):
            event = {"session_id": "s", "tool_name": "Read", "tool_input": {"file_path": str(path)}, "tool_use_id": "c",
                     "tool_response": {"file": {"content": path.read_text()}}}
            out += subprocess.run([sys.executable, "-I", str(self.kit / "reread-guard-hook.py")], cwd=self.proj, env=env,
                                  input=json.dumps(event), capture_output=True, text=True, timeout=30, check=True).stdout
        self.assertIn("python3 -I tools/kit/code-search.py outline", out)
        self.assertIn("python3 -I tools/kit/doc-search.py", out)
        self.assertNotIn("session-master-kit/", out)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])

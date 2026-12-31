#!/usr/bin/env python3
"""Trimming the search metrics keeps rows of every route and project."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]).resolve()
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SESSION_MASTER_RAG_DIR", "SMK_SEARCH_NO_METRICS")


class SearchWays(unittest.TestCase):
	"""One sample project with its own search metrics."""

	def setUp(self):
		"""Create a project with a copy of the kit, a code file, a document and isolated state and index folders."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(tmp.name).resolve()
		self.proj, self.state = self.tmp / "proj", self.tmp / "state"
		(self.proj / "docs").mkdir(parents=True)
		(self.proj / ".claude").mkdir()
		(self.proj / "docs/a.md").write_text("# Alpha\n\nalpha searchable text\n", encoding="utf-8")
		(self.proj / "Sample.java").write_text("class Sample {\n void run() { ping(); }\n void ping() {}\n}\n", encoding="utf-8")
		self.kit = self.proj / "session-master-kit"
		self.kit.mkdir()
		tkit.copy_kit(str(self.kit), str(tkit.kit_dir(root=ROOT)), skip=(".state", "__pycache__", "plugins"))
		self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
		self.env.update(CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_MASTER_DIR=str(self.state),
		                CLAUDE_RAG_DIR=str(self.tmp / "rag"), MASTER_NO_STATS="1")
		self.metrics = self.state / "sqlite-metrics.jsonl"
		for script in ("code-search.py", "doc-search.py"):
			subprocess.run([sys.executable, "-I", str(self.kit / script), "index"], cwd=self.proj, env=self.env,
			               capture_output=True, timeout=300, check=True)

	def rows(self, tool, via):
		"""Return the recorded rows of one tool and route."""
		if not self.metrics.exists():
			return []
		rows = [json.loads(line) for line in self.metrics.read_text(encoding="utf-8").splitlines() if line.strip()]
		return [r for r in rows if r.get("tool") == tool and r.get("via") == via]

	def test_trim_keeps_rare_rows(self):
		"""Trimming a busy CLI stream retains five calls per tool on each other route and a separate project."""
		self.state.mkdir(parents=True, exist_ok=True)
		now, lines = time.time(), []
		for i in range(5000):
			lines.append({"ts": now, "db": "rag/code.sqlite", "tool": "code-search", "op": "def", "ms": 1, "ok": True, "result_count": 1, "n": i})
			if i % 1000 == 0:
				for tool in ("code-search", "doc-search"):
					for via in ("mcp", "http"):
						lines.append({"ts": now, "db": "rag/x.sqlite", "tool": tool, "op": "q", "ms": 1, "ok": True, "via": via, "n": i})
		lines.extend([dict(lines[-1], ok=False), dict(lines[-1], project_id="other")])
		self.metrics.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
		self.assertGreater(self.metrics.stat().st_size, 262144)
		subprocess.run([sys.executable, "-I", str(self.kit / "code-search.py"), "def", "Sample"], cwd=self.proj, env=self.env,
		               capture_output=True, timeout=300, check=True)
		for tool in ("code-search", "doc-search"):
			for via in ("mcp", "http"):
				self.assertEqual(len(self.rows(tool, via)), 5 if via else 0, (tool, via))
		cli = [r for r in self.rows("code-search", None)]
		self.assertEqual(len(cli), 1024 + 2)
		self.assertEqual(cli[0]["n"], 5000 - 1023)
		self.assertFalse(cli[-3]["ok"])
		self.assertEqual(cli[-2]["project_id"], "other")

load_tests = tkit.load_shard


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])

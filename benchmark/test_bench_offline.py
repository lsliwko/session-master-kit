#!/usr/bin/env python3
"""Unit test for benchmark/offline.py on a tiny synthetic transcript (no network, a few seconds)."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import offline  # noqa: E402


def assistant(mid, calls, usage):
    """Build an assistant transcript record with message id `mid`, tool_use blocks from `calls` and the given usage."""
    content = [{"type": "tool_use", "id": cid, "name": name, "input": inp} for cid, name, inp in calls]
    return {"type": "assistant", "message": {"id": mid, "model": "test-model", "role": "assistant", "content": content,
                                             "usage": usage}}


def result(cid, text):
    """Build a user transcript record carrying the tool_result `text` for the tool call `cid`."""
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": cid, "content": text}]}}


class OfflineTest(unittest.TestCase):
    """Usage totals, hook replay, search estimate, start-up load and CLI output of benchmark/offline.py on a synthetic transcript."""

    def setUp(self):
        """Create a small project and a transcript with rereads, an edit, a large Bash output and a code-search call."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.project = os.path.join(self.root, "proj")
        os.makedirs(os.path.join(self.project, "docs"))
        with open(os.path.join(self.project, "CLAUDE.md"), "w") as f:
            f.write("@docs/handover.md\n" + "a" * 100)
        with open(os.path.join(self.project, "docs", "handover.md"), "w") as f:
            f.write("h" * 400)
        with open(os.path.join(self.project, "big.py"), "w") as f:
            f.write("x = 1\n" * 4000)  # 24000 bytes
        self.tdir = os.path.join(self.root, "transcripts")
        os.makedirs(self.tdir)
        big = "line\n" * 500  # 2500 chars, 500 lines
        u = lambda i, cc, cr, o: {"input_tokens": i, "cache_creation_input_tokens": cc, "cache_read_input_tokens": cr, "output_tokens": o}
        rec = [
            {"type": "api-request", "params": "x" * 50},
            assistant("m1", [("c1", "Read", {"file_path": os.path.join(self.project, "big.py")})], u(2, 1000, 0, 5)),
            result("c1", big),
            assistant("m1", [], u(2, 1000, 0, 7)),  # duplicate id, higher output: counted once with max
            assistant("m2", [("c2", "Read", {"file_path": os.path.join(self.project, "big.py")})], u(1, 0, 1000, 3)),
            result("c2", "y" * 400),
            assistant("m3", [("c3", "Read", {"file_path": os.path.join(self.project, "big.py")})], u(1, 0, 1000, 3)),
            result("c3", "y" * 400),  # third read of the same file = reread-guard event (400 chars = 100 tokens)
            assistant("m4", [("c4", "Edit", {"file_path": os.path.join(self.project, "big.py")})], u(1, 0, 1000, 3)),
            result("c4", "ok"),
            assistant("m5", [("c5", "Read", {"file_path": os.path.join(self.project, "big.py")})], u(1, 0, 1000, 3)),
            result("c5", "y" * 400),  # count restarted by the edit: no event
            assistant("m6", [("c6", "Bash", {"command": "ls -R"})], u(1, 0, 1000, 3)),
            result("c6", "z" * 20000),  # large output: 5000 tokens
            assistant("m7", [("c7", "Bash", {"command": "python3 -I session-master-kit/code-search.py outline big.py"})], u(1, 0, 1000, 3)),
            result("c7", "o" * 400),  # 100 tokens instead of 6000
        ]
        self.tfile = os.path.join(self.tdir, "sess.jsonl")
        with open(self.tfile, "w") as f:
            for r in rec:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")

    def run_bench(self):
        """Load the fixture transcript without the cache and return its analysis."""
        facts = offline.load_facts(offline.transcript_files(self.tdir), self.project, None, 1, use_cache=False)
        return offline.analyse(facts, self.project, threshold=3, compliance=0.5, reduction=0.5)

    def test_usage_measured(self):
        """Token usage is summed per message id (a repeated id counts once, with its highest output)."""
        a = self.run_bench()["usage_measured"]
        self.assertEqual(a["assistant_messages"], 7)  # duplicate m1 counted once
        self.assertEqual(a["input"], 8)
        self.assertEqual(a["cache_creation"], 1000)
        self.assertEqual(a["cache_read"], 6000)
        self.assertEqual(a["output"], 7 + 3 * 6)  # m1 max(5, 7)
        self.assertEqual(a["models"]["test-model"]["messages"], 7)

    def test_first_request(self):
        """The size of the first request of a main session is reported."""
        a = self.run_bench()["first_request_tokens_measured"]
        self.assertEqual(a["main_sessions"]["median"], 1002)

    def test_hook_replay(self):
        """Large-file, reread and large-output events are counted, and an edit restarts the reread count."""
        h = self.run_bench()["hook_replay_estimated"]
        self.assertEqual(h["large_file"]["events"], 1)  # first full read of a 500-line .py
        self.assertEqual(h["large_file"]["exposure_tokens"], 625)
        self.assertEqual(h["reread"]["events"], 1)
        self.assertEqual(h["reread"]["exposure_tokens"], 100)
        self.assertEqual(h["large_output"]["events"], 1)
        self.assertEqual(h["large_output"]["exposure_tokens"], 5000)
        self.assertEqual(h["large_output"]["saved_tokens_estimated"], int(5000 * 0.5 * 0.5))

    def test_search_counterfactual(self):
        """A code-search call is compared with reading the whole file and the saved tokens are the difference."""
        s = self.run_bench()["search_tools"]
        self.assertEqual((s["calls"], s["resolved_calls"]), (1, 1))
        self.assertEqual(s["actual_tokens"], 100)
        self.assertEqual(s["whole_file_tokens"], 6000)
        self.assertEqual(s["saved_tokens"], 5900)

    def test_start_load_and_encoding(self):
        """The start-up load follows `@` imports, and project paths are encoded to transcript directory names."""
        sl = offline.start_load(self.project, memory_index=os.path.join(self.root, "none.md"))
        self.assertEqual(sl["files"], 2)  # CLAUDE.md + handover via @import
        self.assertEqual(sl["tokens_est"], offline.est_tokens(len("@docs/handover.md\n") + 100 + 400))
        self.assertEqual(offline.encode_project_dir("/a/b-c.d"), "-a-b-c-d")

    def test_cli_writes_results_without_text(self):
        """The command line writes a JSON and a Markdown result that contain no transcript text."""
        out = os.path.join(self.root, "out")
        rc = offline.main(["--project", self.project, "--transcripts", self.tdir, "--out", out, "--no-cache", "--jobs", "1", "--quiet"])
        self.assertEqual(rc, 0)
        names = sorted(os.listdir(out))
        self.assertEqual(len(names), 2)
        md = [n for n in names if n.endswith(".md")][0]
        with open(os.path.join(out, md)) as f:
            text = f.read()
        self.assertIn("measured", text)
        self.assertIn("estimated", text)
        self.assertNotIn("zzzz", text)


if __name__ == "__main__":
    unittest.main()

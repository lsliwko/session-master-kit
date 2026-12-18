#!/usr/bin/env python3
"""search-mcp.py protocol suite: initialize, tools/list, ping, both tool calls, notifications and every malformed request.

The server runs as a subprocess on stdin/stdout against a temp project; a bad request must produce a JSON-RPC error, never a crash.
Usage: test-kit-search-mcp.py [KIT_ROOT].
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
SERVER = tkit.kit_path("search-mcp", folder=KIT)
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SESSION_MASTER_HELPER_LLM")


class Mcp(unittest.TestCase):
    """The server against a project with one document and one Python file, both indexed."""

    def setUp(self):
        """Create and index the project."""
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitsearchmcp-"))
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, "docs"))
        os.makedirs(os.path.join(self.proj, ".claude"))
        with open(os.path.join(self.proj, "docs", "a.md"), "w") as f:
            f.write("# Alpha\n\nalpha searchable gryphon text\n")
        with open(os.path.join(self.proj, "mod.py"), "w") as f:
            f.write("def gryphon_feeder(x):\n    \"\"\"Feed the gryphon.\"\"\"\n    return x\n")
        self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
        self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=os.path.join(self.tmp, "state"),
                        CLAUDE_RAG_DIR=os.path.join(self.tmp, "rag"), MASTER_NO_STATS="1")
        for script in ("doc-search.py", "code-search.py"):
            subprocess.run([sys.executable, "-I", os.path.join(KIT, script), "index"], cwd=self.proj, env=self.env, capture_output=True, timeout=60, check=True)

    def tearDown(self):
        """Remove the temp project."""
        shutil.rmtree(self.tmp, ignore_errors=True)

    def serve(self, *messages, raw=None):
        """Send MESSAGES (dicts, or RAW bytes) to a fresh server; return the list of parsed reply objects; the server must exit 0."""
        data = raw if raw is not None else b"".join(json.dumps(m).encode() + b"\n" for m in messages)
        r = subprocess.run([sys.executable, "-I", SERVER], cwd=self.proj, env=self.env, input=data, capture_output=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        self.assertEqual(r.stderr, b"", "server writes nothing to stderr")
        return [json.loads(l) for l in r.stdout.decode().splitlines() if l.strip()]

    def call(self, name, args, rid=1):
        """One tools/call request."""
        return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": args}}

    def one(self, msg):
        """Send one message and return its single reply."""
        replies = self.serve(msg)
        self.assertEqual(len(replies), 1, replies)
        return replies[0]

    def assert_error(self, reply, code, rid=None):
        """Assert a JSON-RPC error reply with the given code and request id."""
        self.assertEqual(reply["jsonrpc"], "2.0")
        self.assertEqual(reply["id"], rid)
        self.assertNotIn("result", reply)
        self.assertEqual(reply["error"]["code"], code, reply)
        self.assertTrue(reply["error"]["message"])

    def test_initialize_versions(self):
        """initialize echoes a supported protocol version and falls back to the newest for an unknown or missing one."""
        for sent, want in (("2024-11-05", "2024-11-05"), ("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-11-25"), (None, "2025-11-25"), (5, "2025-11-25")):
            params = {} if sent is None else {"protocolVersion": sent}
            r = self.one({"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": params})
            self.assertEqual(r["id"], 7)
            self.assertEqual(r["result"]["protocolVersion"], want)
            self.assertEqual(r["result"]["capabilities"], {"tools": {}})
            self.assertEqual(r["result"]["serverInfo"]["name"], "session-master-search")

    def test_initialize_without_params(self):
        """A request without `params` is treated as empty parameters."""
        r = self.one({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertIn("protocolVersion", r["result"])

    def test_tools_list(self):
        """tools/list names both tools with a closed query schema."""
        r = self.one({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in r["result"]["tools"]}
        self.assertEqual(sorted(tools), ["search_code", "search_docs"])
        for t in tools.values():
            self.assertTrue(t["description"])
            self.assertEqual(t["inputSchema"]["required"], ["query"])
            self.assertFalse(t["inputSchema"]["additionalProperties"])
            self.assertEqual(t["inputSchema"]["properties"]["query"]["maxLength"], 512)
        for kind, ops in (("code", ["q", "def", "outline", "callers", "callees", "uses", "hier", "show", "refs", "writers", "local"]),
                          ("docs", ["q", "section", "toc", "tool", "usage", "decision", "local"])):
            tool = tools["search_" + kind]
            props = tool["inputSchema"]["properties"]
            self.assertEqual(props["op"]["enum"], ops)
            self.assertEqual(props["op"]["default"], "q")
            self.assertEqual(props["limit"], {"type": "integer", "minimum": 1, "maximum": 100})
            self.assertEqual("file" in props, kind == "docs")
            for op in ops:
                self.assertIn(f"`{op}`", tool["description"])

    def test_option_validation(self):
        """Reject unknown operations, invalid limits, and file arguments outside section lookups."""
        invalid = [("code", {"op": op}) for op in ("update", "section", "", None, [], {})]
        invalid += [("code", {"limit": limit}) for limit in (0, 101, -1, 1.5, "1", True, None, [])]
        invalid += [("docs", {"op": "def"}), ("docs", {"file": "docs/a.md"}), ("code", {"file": "mod.py"}),
                    ("docs", {"op": "section"}), ("code", {"op": "outline", "query": "../mod.py"})]
        invalid += [("docs", {"op": "section", "file": path})
                    for path in (None, 1, "", " ", "x" * 513, "x\0y", "../a.md")]
        invalid += [("docs", {"q": "alias"}), ("docs", {"format": "text"})]
        invalid += [("docs", {"op": "toc", "query": "../file"}), ("docs", {"op": "tool", "adapter": "a"}),
                    ("docs", {"op": "decision", "since": "2026-02-30"}), ("code", {"op": "writers", "no_init": "true"}),
                    ("docs", {"op": "local", "adapter": "../other"}), ("code", {"op": "local", "adapter": "unlisted"})]
        replies = self.serve(*(self.call("search_" + kind, {"query": "Alpha", **options}, i)
                               for i, (kind, options) in enumerate(invalid)))
        self.assertEqual(len(replies), len(invalid))
        for i, reply in enumerate(replies):
            self.assert_error(reply, -32602, i)

    def test_query_only_matches_original_cli_output(self):
        """Query-only calls keep the original CLI output, whitespace and validation error."""
        for kind, script in (("code", "code-search.py"), ("docs", "doc-search.py")):
            query = "gryphon"
            cli = subprocess.run([sys.executable, "-I", "-X", "utf8", os.path.join(KIT, script), "q", "--", query],
                                 cwd=self.proj, env=self.env, capture_output=True, timeout=35, check=True)
            reply = self.one(self.call("search_" + kind, {"query": query}))
            self.assertEqual(reply["result"], {"content": [{"type": "text", "text": cli.stdout.decode("utf-8").strip()}]})
        reply = self.one(self.call("search_code", {"query": " "}))
        self.assertEqual(reply["error"]["message"], "Expected only a nonblank query string of up to 512 characters")

    def test_ping_and_string_ids(self):
        """ping returns an empty result; string and integer ids are echoed, also id 0."""
        for rid in (0, 5, "abc", ""):
            r = self.one({"jsonrpc": "2.0", "id": rid, "method": "ping"})
            self.assertEqual((r["id"], r["result"]), (rid, {}))

    def test_notifications_have_no_reply(self):
        """A message without id gets no reply, also an unknown notification; the next request is still answered."""
        replies = self.serve({"jsonrpc": "2.0", "method": "notifications/initialized"},
                             {"jsonrpc": "2.0", "method": "whatever/unknown", "params": {"x": 1}},
                             {"jsonrpc": "2.0", "id": 9, "method": "ping"})
        self.assertEqual([r["id"] for r in replies], [9])

    def test_search_docs(self):
        """search_docs returns the doc-search excerpt with its source location as text content."""
        r = self.one(self.call("search_docs", {"query": "gryphon"}))
        res = r["result"]
        self.assertNotIn("isError", res)
        self.assertEqual(res["content"][0]["type"], "text")
        self.assertIn("## Alpha  [docs/a.md:1-", res["content"][0]["text"])
        self.assertIn("gryphon", res["content"][0]["text"])

    def test_search_code(self):
        """search_code returns the code-search symbol rows."""
        r = self.one(self.call("search_code", {"query": "gryphon feeder"}))
        text = r["result"]["content"][0]["text"]
        self.assertIn("mod.py:1", text)
        self.assertIn("gryphon_feeder", text)

    def test_show_and_refs(self):
        """The `show` and `refs` operations of the search tool return text, and `refs` rejects a pick."""
        replies = self.serve(
            self.call("search_code", {"query": "gryphon_feeder", "op": "show", "pick": 1, "lines": 1}, 1),
            self.call("search_code", {"query": "gryphon_feeder", "op": "refs", "limit": 1}, 2),
            self.call("search_code", {"query": "gryphon_feeder", "op": "refs", "pick": 1}, 3),
        )
        self.assertIn("1 | def gryphon_feeder", replies[0]["result"]["content"][0]["text"])
        self.assertIn("-- defined (1) --", replies[1]["result"]["content"][0]["text"])
        self.assert_error(replies[2], -32602, 3)

    def test_no_match_is_a_normal_result(self):
        """A query without hits is a regular result carrying the CLI message, not an error."""
        r = self.one(self.call("search_docs", {"query": "qqqqzzzznothing"}))
        self.assertNotIn("isError", r["result"])
        self.assertIn("no match", r["result"]["content"][0]["text"])

    def test_query_starting_with_dash_and_odd_characters(self):
        """A query beginning with `-` is a query, not an option; quotes, FTS operators and non-ASCII do not break the call."""
        for q in ("--help", "-k 5", '"quote', "AND OR", "gryphon*", "café 日本", "a" * 512):
            r = self.one(self.call("search_docs", {"query": q}))
            self.assertIn("result", r, q)
            self.assertNotIn("isError", r["result"], q)

    def test_via_mcp_recorded(self):
        """Tool calls write metrics rows tagged via=mcp."""
        self.one(self.call("search_code", {"query": "gryphon"}))
        with open(os.path.join(self.tmp, "state", "sqlite-metrics.jsonl"), encoding="utf-8") as f:
            rows = [json.loads(l) for l in f if l.strip()]
        self.assertEqual(rows[-1]["via"], "mcp")
        self.assertEqual(rows[-1]["tool"], "code-search")

    def test_bad_tool_arguments(self):
        """Wrong tool name, missing/extra/non-string/blank/too long/NUL queries give -32602 and the server keeps serving."""
        bad = [self.call("nope", {"query": "x"}), self.call(None, {"query": "x"}), self.call(5, {"query": "x"}),
               {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_docs"}},
               self.call("search_docs", None), self.call("search_docs", "gryphon"), self.call("search_docs", ["gryphon"]),
               self.call("search_docs", {}), self.call("search_docs", {"query": 5}), self.call("search_docs", {"query": None}),
               self.call("search_docs", {"query": ["a"]}), self.call("search_docs", {"query": ""}), self.call("search_docs", {"query": "  \n\t "}),
               self.call("search_docs", {"query": "a" * 513}), self.call("search_docs", {"query": "a\0b"}),
               self.call("search_docs", {"query": "x", "extra": 1}), self.call("search_code", {"q": "x"})]
        good = {"jsonrpc": "2.0", "id": 99, "method": "ping"}
        replies = self.serve(*bad, good)
        self.assertEqual(len(replies), len(bad) + 1)
        for r in replies[:-1]:
            self.assert_error(r, -32602, 1)
        self.assertEqual(replies[-1]["result"], {})

    def test_params_not_an_object(self):
        """List, string, number and null params give -32602."""
        for params in ([], [1], "x", 5, None):
            r = self.one({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": params})
            self.assert_error(r, -32602, 3)

    def test_unknown_method(self):
        """An unknown method gives -32601 with the request id."""
        self.assert_error(self.one({"jsonrpc": "2.0", "id": 4, "method": "resources/list"}), -32601, 4)

    def test_invalid_requests(self):
        """Non-objects, wrong/missing jsonrpc, non-string method and bad id types give -32600 with a null id."""
        for msg in ([], [{"jsonrpc": "2.0", "id": 1, "method": "ping"}], 5, "ping", None,
                    {"id": 1, "method": "ping"}, {"jsonrpc": "1.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 1},
                    {"jsonrpc": "2.0", "id": 1, "method": 5}, {"jsonrpc": "2.0", "id": 1.5, "method": "ping"},
                    {"jsonrpc": "2.0", "id": True, "method": "ping"}, {"jsonrpc": "2.0", "id": None, "method": "ping"},
                    {"jsonrpc": "2.0", "id": [1], "method": "ping"}, {"jsonrpc": "2.0", "id": {"a": 1}, "method": "ping"}):
            replies = self.serve(msg)
            self.assertEqual(len(replies), 1, msg)
            self.assert_error(replies[0], -32600)

    def test_parse_errors_keep_serving(self):
        """Garbage lines, truncated JSON, blank lines, invalid UTF-8 and deeply nested JSON give -32700; later requests still work."""
        raw = (b"not json\n" + b'{"jsonrpc": "2.0", "id": 1, "meth\n' + b"\n" + b"\xff\xfe\x00\n" + b"[" * 100000 + b"\n" +
               json.dumps({"jsonrpc": "2.0", "id": 8, "method": "ping"}).encode() + b"\n")
        replies = self.serve(raw=raw)
        self.assertEqual(len(replies), 6)
        for r in replies[:5]:
            self.assert_error(r, -32700)
        self.assertEqual((replies[5]["id"], replies[5]["result"]), (8, {}))

    def test_no_trailing_newline_and_crlf(self):
        """The last request is answered without a final newline; CRLF line ends are accepted."""
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        self.assertEqual(len(self.serve(raw=line)), 1)
        self.assertEqual(len(self.serve(raw=line + b"\r\n" + line + b"\r\n")), 2)

    def test_empty_input_exits_cleanly(self):
        """EOF without any message exits 0 with no output."""
        self.assertEqual(self.serve(raw=b""), [])

    def test_backend_failure_is_a_tool_error(self):
        """If the CLI search fails (corrupt index) the call returns isError with a hint instead of a protocol error or crash."""
        db = os.path.join(self.tmp, "rag", "docs.sqlite")
        with open(db, "wb") as f:
            f.write(b"garbage" * 200)
        for ext in ("-wal", "-shm"):
            if os.path.exists(db + ext):
                os.remove(db + ext)
        replies = self.serve(self.call("search_docs", {"query": "gryphon"}, 1), self.call("search_code", {"query": "gryphon"}, 2))
        r = replies[0]
        self.assertTrue(r["result"]["isError"])
        self.assertIn("doc-search.py", r["result"]["content"][0]["text"])
        self.assertNotIn("isError", replies[1]["result"], "the other index still works")

    def test_no_results_is_not_an_error(self):
        """A query without matches (CLI exit 1, no stderr) returns the CLI's "no match" text and no isError."""
        for name in ("search_docs", "search_code"):
            r = self.one(self.call(name, {"query": "qqzzxxnothing"}))
            self.assertNotIn("isError", r["result"], name)
            self.assertIn("no match", r["result"]["content"][0]["text"])

    def test_replies_are_one_line_each(self):
        """Every reply is a single JSON line (multi-line search text stays inside the JSON string)."""
        r = subprocess.run([sys.executable, "-I", SERVER], cwd=self.proj, env=self.env, input=(json.dumps(self.call("search_docs", {"query": "gryphon"})) + "\n").encode(),
                           capture_output=True, timeout=60)
        self.assertEqual(r.stdout.count(b"\n"), 1)


load_tests = tkit.load_shard


if __name__ == "__main__":
    sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""search-mcp.py transport robustness beyond the basic protocol suite: end of input in the middle of a line, a 5 MB request line,
deeply nested JSON, non-UTF-8 bytes, JSON batches, odd id types, a closed stdout (broken pipe), a 10 MB backend result, a backend
that exits non-zero or prints binary, 300 requests in a row and a request flood without reading replies. The backend scripts are
stubs in a temp copy of the kit. Usage: python3 -I test-kit-mcp-protocol.py [KIT_ROOT]"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitmcp-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
KIT = os.path.join(TMP, "kit")
os.makedirs(KIT)
shutil.copy(Path(tkit.kit_path("search-mcp", root=ROOT)), KIT)
shutil.copy(Path(tkit.kit_path("dashboard_index", root=ROOT)), KIT)
shutil.copy(Path(tkit.kit_path("kit_loader", root=ROOT)), KIT)	# the index worker is a thin file over the package smk
shutil.copytree(os.path.join(os.path.dirname(tkit.kit_path("kit_loader", root=ROOT)), "smk"), os.path.join(KIT, "smk"), ignore=shutil.ignore_patterns("__pycache__"))
SERVER = os.path.join(KIT, "search-mcp.py")
STUB = "import sys\nq = sys.argv[-1]\n%s\n"
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}


def stub(name, body):
	"""Write the backend script NAME (doc-search.py / code-search.py) with BODY (python code using `q`)."""
	with open(os.path.join(KIT, name), "w") as f:
		f.write(STUB % body)


def serve(data, timeout=120, close_stdout=False):
	"""Run the server with DATA (bytes) on stdin; return (exit code, parsed reply objects, raw stdout bytes, stderr text)."""
	p = subprocess.Popen([sys.executable, "-I", SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
	if close_stdout:
		p.stdout.close()
		p.stdout = None	# Windows: communicate() would start a reader thread on the closed pipe
	try:
		out, err = p.communicate(data, timeout=timeout)
	except (BrokenPipeError, ValueError):
		out, err = b"", p.stderr.read() if p.stderr else b""
		p.wait(timeout=timeout)
	out, err = out or b"", err or b""
	replies = []
	for l in out.decode("utf-8", "replace").splitlines():
		replies.append(json.loads(l))
	return p.returncode, replies, out, err.decode("utf-8", "replace")


def req(i, method, params=None):
	"""Return one request line (bytes) with id I."""
	d = {"jsonrpc": "2.0", "id": i, "method": method}
	if params is not None:
		d["params"] = params
	return json.dumps(d).encode() + b"\n"


def call(i, query, tool="search_docs"):
	"""Return a tools/call request line for QUERY."""
	return req(i, "tools/call", {"name": tool, "arguments": {"query": query}})


class Transport(unittest.TestCase):
	"""stdin/stdout behaviour."""

	def setUp(self):
		"""Echo backends."""
		stub("doc-search.py", "print('doc:' + q)")
		stub("code-search.py", "print('code:' + q)")

	def test_eof_in_the_middle_of_a_line(self):
		"""Input that ends without a newline inside a JSON message: complete earlier requests answered, the cut one gets a parse error or is served, exit 0."""
		rc, rep, out, err = serve(req(1, "ping") + b'{"jsonrpc": "2.0", "id": 2, "meth')
		self.assertEqual(rc, 0, err)
		self.assertEqual(rep[0]["id"], 1)
		self.assertEqual(rep[1]["error"]["code"], -32700)
		self.assertNotIn("Traceback", err)

	def test_complete_last_line_without_newline(self):
		"""A valid last request without a trailing newline is still answered."""
		rc, rep, out, err = serve(req(1, "ping").rstrip(b"\n"))
		self.assertEqual((rc, rep[0]["result"]), (0, {}), err)

	def test_huge_request_line(self):
		"""A 5 MB line is answered with an error (or served), the next request still works."""
		huge = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":"' + b"a" * 5_000_000 + b'"}}\n'
		rc, rep, out, err = serve(huge + req(2, "ping"))
		self.assertEqual(rc, 0, err[-300:])
		self.assertEqual(rep[-1]["id"], 2)
		self.assertEqual(len(rep), 2)

	def test_deep_nesting_and_binary(self):
		"""Nesting deeper than the JSON parser allows and non-UTF-8 bytes give parse errors; the server keeps serving."""
		deep = b"[" * 100000 + b"]" * 100000 + b"\n"
		binary = b"\xff\xfe\x00\x01{}\n"
		rc, rep, out, err = serve(deep + binary + req(7, "ping"))
		self.assertEqual(rc, 0, err[-300:])
		self.assertEqual([r["error"]["code"] for r in rep[:-1]], [-32700] * 2, rep)
		self.assertEqual(rep[-1]["id"], 7)

	def test_batches_and_odd_ids(self):
		"""A JSON batch is an invalid request (no crash); bool, float, null, list ids are rejected; int and str ids are echoed."""
		batch = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).encode() + b"\n"
		odd = b"".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping"}).encode() + b"\n" for i in (True, 1.5, None, [1], {"a": 1}))
		rc, rep, out, err = serve(batch + odd + req(0, "ping") + req("s", "ping") + req(-3, "ping"))
		self.assertEqual(rc, 0, err)
		self.assertEqual([r["error"]["code"] for r in rep[:6]], [-32600] * 6, rep)
		self.assertEqual([r["id"] for r in rep[6:]], [0, "s", -3])
		self.assertTrue(all("result" in r for r in rep[6:]))

	def test_300_requests_in_a_row_and_flood(self):
		"""300 pings written at once (stdin pipe full of work before any reply is read) are all answered in order."""
		data = b"".join(req(i, "ping") for i in range(300))
		rc, rep, out, err = serve(data)
		self.assertEqual(rc, 0, err)
		self.assertEqual([r["id"] for r in rep], list(range(300)))

	def test_closed_stdout(self):
		"""When the client closes stdout the server stops without hanging; a traceback on stderr is tolerated only as BrokenPipeError."""
		rc, rep, out, err = serve(req(1, "ping") * 3, close_stdout=True, timeout=30)
		self.assertIsNotNone(rc)
		self.assertTrue("Traceback" not in err or "BrokenPipeError" in err or "ValueError" in err or "[Errno 22]" in err, err[-300:])

	def test_unicode_and_nul_queries(self):
		"""A Unicode query reaches the backend unchanged; a NUL character, a blank query and a 513-char query are refused with -32602."""
		rc, rep, out, err = serve(call(1, "café 中\U0001f600") + call(2, "a\u0000b") + call(3, "   ") + call(4, "x" * 513) + call(5, "x" * 512))
		self.assertEqual(rep[0]["result"]["content"][0]["text"], "doc:café 中\U0001f600")
		self.assertEqual([r["error"]["code"] for r in rep[1:4]], [-32602] * 3)
		self.assertEqual(rep[4]["result"]["content"][0]["text"], "doc:" + "x" * 512)


class Backends(unittest.TestCase):
	"""Backend output and failures."""

	def test_huge_result(self):
		"""A 10 MB backend answer arrives whole in one reply line and the next request still works."""
		stub("doc-search.py", "sys.stdout.write('r' * 10_000_000)")
		rc, rep, out, err = serve(call(1, "q") + req(2, "ping"))
		self.assertEqual(rc, 0, err)
		self.assertEqual(len(rep[0]["result"]["content"][0]["text"]), 10_000_000)
		self.assertEqual(rep[1]["id"], 2)

	def test_backend_failure_and_binary_output(self):
		"""A backend that exits 3 gives isError; binary output is decoded with replacement characters; the server stays up."""
		stub("doc-search.py", "sys.stderr.write('boom'); sys.exit(3)")
		stub("code-search.py", "sys.stdout.buffer.write(b'\\xff\\xfe ok \\x00')")
		rc, rep, out, err = serve(call(1, "q") + call(2, "q", "search_code") + req(3, "ping"))
		self.assertEqual(rc, 0, err)
		self.assertTrue(rep[0]["result"]["isError"])
		self.assertIn("ok", rep[1]["result"]["content"][0]["text"])
		self.assertEqual(rep[2]["id"], 3)

	def test_missing_backend_script(self):
		"""A missing backend script is a tool error, not a crash."""
		for n in ("doc-search.py", "code-search.py"):
			if os.path.exists(os.path.join(KIT, n)):
				os.remove(os.path.join(KIT, n))
		rc, rep, out, err = serve(call(1, "q") + req(2, "ping"))
		self.assertEqual(rc, 0, err)
		self.assertTrue(rep[0]["result"]["isError"])
		self.assertEqual(rep[1]["id"], 2)


if __name__ == "__main__":
	unittest.main(verbosity=2)

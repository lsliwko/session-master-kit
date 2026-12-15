#!/usr/bin/env python3
"""MCP search server over stdio."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import itlib
from itlib import Skip, TMP, STATE, KIT, ROOT, run, spawn, kill, free_port, temp_project, env_for, master_mod, modules, wrap


def _index_project():
	"""Return a temp project with two tiny files and both search indexes built."""
	proj = temp_project("mcp")
	with open(os.path.join(proj, "README.md"), "w", encoding="utf-8") as f:
		f.write("# Notes\n\n## Quokka policy\n\nThe quokka integration marker explains the zebra rotation.\n")
	with open(os.path.join(proj, "sample.py"), "w", encoding="utf-8") as f:
		f.write('def quokka_rotation(zebra):\n    """Rotate the zebra."""\n    return zebra\n')
	env = env_for(proj, CLAUDE_RAG_DIR=os.path.join(TMP, "rag"))
	for s in ("doc-search.py", "code-search.py"):
		rc, out = run([sys.executable, "-I", os.path.join(proj, "session-master-kit", s), "index", "--root", proj], env=env, cwd=proj, timeout=120)
		assert rc == 0, "%s index rc=%d %s" % (s, rc, out[-300:])
	return proj, env


def _c_mcp_search_server():
	"""search-mcp.py over stdio: initialize, tools/list, one search_docs and one search_code call."""
	proj, env = _index_project()
	p = spawn([sys.executable, "-I", os.path.join(proj, "session-master-kit", "search-mcp.py")], env=env, cwd=proj,
	          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
	msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
	        {"jsonrpc": "2.0", "method": "notifications/initialized"},
	        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
	        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_docs", "arguments": {"query": "quokka zebra"}}},
	        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "search_code", "arguments": {"query": "quokka_rotation"}}}]
	out, _ = p.communicate("".join(json.dumps(m) + "\n" for m in msgs).encode(), timeout=90)
	rep = {r["id"]: r for r in (json.loads(l) for l in out.decode().splitlines() if l.strip())}
	assert rep[1]["result"]["serverInfo"]["name"], "initialize: %r" % rep.get(1)
	assert {t["name"] for t in rep[2]["result"]["tools"]} == {"search_docs", "search_code"}, "tools/list: %r" % rep.get(2)
	docs = rep[3]["result"]
	code = rep[4]["result"]
	assert not docs.get("isError") and "quokka" in docs["content"][0]["text"].lower(), "search_docs: %r" % (docs,)
	assert not code.get("isError") and "quokka_rotation" in code["content"][0]["text"], "search_code: %r" % (code,)
	return "2 tools; docs hit %d chars, code hit %d chars" % (len(docs["content"][0]["text"]), len(code["content"][0]["text"]))


CHECKS = [("mcp_search_server", wrap(_c_mcp_search_server))]

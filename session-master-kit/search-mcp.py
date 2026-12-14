#!/usr/bin/env python3
"""Local, line-delimited MCP transport for the kit's two shared-index queries."""
import json
import os
from pathlib import Path
import subprocess
import sys


KIT = Path(__file__).resolve().parent
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TOOLS = {
    "search_docs": ("doc-search.py", "Find project documentation excerpts with source locations."),
    "search_code": ("code-search.py", "Find indexed code symbols and signatures with source locations."),
}
SCHEMA = {"type": "object", "required": ["query"], "additionalProperties": False,
          "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 512}}}


def search(script, query):
    """Run the CLI search `q` of SCRIPT (code-search.py or doc-search.py) and wrap its output as an MCP tool result."""
    try:
        # Reuse the CLI's project resolution, result limits, cache refresh and metrics.
        result = subprocess.run([sys.executable, "-I", "-X", "utf8", str(KIT / script), "q", "--", query],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                env=dict(os.environ, SESSION_MASTER_SEARCH_VIA="mcp"), timeout=35)
        text = result.stdout.decode("utf-8", "replace").strip()
        if result.returncode != 0 and not (result.returncode == 1 and not result.stderr.strip()):  # exit 1 without stderr = no results; a crash also exits 1 but writes a traceback
            raise subprocess.SubprocessError("exit %d" % result.returncode)
        return {"content": [{"type": "text", "text": text}]}
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"isError": True, "content": [{"type": "text",
                "text": f"Search failed. Check the index with python3 -I session-master-kit/{script} index."}]}


def error(code, message):
    """JSON-RPC error response with the given code and message."""
    return {"error": {"code": code, "message": message}}


def dispatch(method, params):
    """Handle one JSON-RPC method (initialize, ping, tools/list, tools/call); returns the response members."""
    if not isinstance(params, dict):
        return error(-32602, "Expected object parameters")
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"result": {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                           "capabilities": {"tools": {}},
                           "serverInfo": {"name": "session-master-search", "version": "1.0.0"}}}
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        return {"result": {"tools": [{"name": name, "description": desc, "inputSchema": SCHEMA}
                                     for name, (_, desc) in TOOLS.items()]}}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments")
        if not isinstance(name, str) or name not in TOOLS:
            return error(-32602, "Unknown tool")
        query = args.get("query") if isinstance(args, dict) else None
        if (not isinstance(query, str) or not query.strip() or len(query) > 512
                or "\0" in query or len(args) != 1):
            return error(-32602, "Expected only a nonblank query string of up to 512 characters")
        return {"result": search(TOOLS[name][0], query)}
    return error(-32601, "Method not found")


def main():
    """Serve MCP requests from stdin, one JSON message per line, writing replies to stdout."""
    for line in sys.stdin.buffer:
        request_id = None
        try:
            request = json.loads(line)
        except (ValueError, RecursionError):
            reply = error(-32700, "Parse error")
        else:
            if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
                    or not isinstance(request.get("method"), str)):
                reply = error(-32600, "Invalid request")
            elif "id" not in request:
                continue  # notifications have no reply
            elif type(request["id"]) not in (int, str):
                reply = error(-32600, "Invalid request id")
            else:
                request_id = request["id"]
                reply = dispatch(request["method"], request.get("params", {}))
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, **reply}), flush=True)


if __name__ == "__main__":
    main()

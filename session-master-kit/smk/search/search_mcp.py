#!/usr/bin/env python3
"""Local, line-delimited MCP transport for the kit's two shared-index queries."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys


KIT = Path(__file__).resolve().parents[2]
INDEX_WORKER = KIT / "dashboard_index.py"
INDEX = runpy.run_path(str(INDEX_WORKER))
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TOOLS = {
    "search_docs": ("docs", "Use `q` for ranked excerpts, `section` for a heading in a project-relative file, "
                    "`toc` for a file's headings, `tool` for tools, `usage` for examples by path, "
                    "`decision` for decisions or `local` for a configured adapter. "
                    "To compare the top three hybrid and keyword results, use q with limit 6. "
                    "Optionally run the printed command with the number of a useful result (1-based)."),
    "search_code": ("code", "Use `q` for ranked symbol search, `def` to locate definitions, `outline` to list a class or file, "
                    "`callers` to find calls to a name, `callees` to find calls from a symbol, `uses` to find type references, "
                    "`hier` to inspect inheritance and interfaces, `show` for source at a definition (with `pick` and `lines`), "
                    "`refs` for grouped references, `writers` for Java assignments or `local` for a configured adapter."),
}


def schema(kind):
    """Advertise the options of the selected index search tool."""
    string = {"type": "string", "minLength": 1, "maxLength": INDEX["MAX_QUERY_LENGTH"]}
    fields = {"query": string, "project": string, "op": {"type": "string", "enum": INDEX["QUERY_OPS"][kind], "default": "q"},
              "limit": {"type": "integer", "minimum": 1, "maximum": INDEX["MAX_LIMIT"]}}
    fields["adapter"] = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,31}$", "description": "Required for local only."}
    if kind == "docs":
        fields["hybrid"] = {"type": "boolean", "description": "For q only. BM25 always runs. Enabled local semantic matches are added automatically. Set false for BM25 only."}
        fields["since"] = {"type": "string", "format": "date", "description": "Inclusive lower date bound for decision."}
        fields["file"] = {**string, "description": "Project-relative path with forward slashes, required for section only."}
    else:
        fields["no_init"] = {"type": "boolean", "description": "Exclude declaration initializers from writers."}
        fields["pick"] = {"type": "integer", "minimum": 1, "maximum": INDEX["MAX_PICK"], "description": "Select a numbered show match."}
        fields["lines"] = {"type": "integer", "minimum": 1, "maximum": INDEX["MAX_SOURCE_LINES"], "description": "Maximum source lines for show."}
    return {"type": "object", "required": ["query"], "additionalProperties": False, "properties": fields}


def search(kind, op, options, query_only):
    """Run a CLI query or a shared snapshot query and wrap its output as an MCP result."""
    script = INDEX["SCRIPTS"][kind]
    command = [sys.executable, "-I", "-X", "utf8"]
    env = dict(os.environ, SESSION_MASTER_SEARCH_VIA="mcp")
    flags = {}
    try:
        if query_only:
            result = subprocess.run(command + [str(KIT / script), "q", "--", options["q"]], stdin=subprocess.DEVNULL,
                                    capture_output=True, env=env, timeout=35)
            text = result.stdout.decode("utf-8", "replace").strip()
            if result.returncode != 0 and not (result.returncode == 1 and not result.stderr.strip()):  # exit 1 without stderr = no results; a crash also exits 1 but writes a traceback
                raise subprocess.SubprocessError("exit %d" % result.returncode)
        else:
            result = subprocess.run(command + [str(INDEX_WORKER), kind, op, "--resolve-project"],
                                    input=json.dumps(options).encode(), capture_output=True, env=env, timeout=35, check=True)
            data = json.loads(result.stdout)
            if "error" in data:
                status, _, text = data["error"]
                if status == 400:
                    return error(-32602, text)
                flags["isError"] = True
            else:
                text = data["text"]
    except (OSError, subprocess.SubprocessError, ValueError):
        flags["isError"] = True
        text = f"Search failed. Check the index with python3 -I session-master-kit/{script} index."
    return {"result": {**flags, "content": [{"type": "text", "text": text}]}}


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
        return {"result": {"tools": [{"name": name, "description": desc, "inputSchema": schema(kind)}
                                     for name, (kind, desc) in TOOLS.items()]}}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments")
        if not isinstance(name, str) or name not in TOOLS:
            return error(-32602, "Unknown tool")
        if not isinstance(args, dict):
            return error(-32602, "Expected object arguments")
        kind = TOOLS[name][0]
        query_only = args.keys() == {"query"}
        try:
            args = dict(args)
            project = args.pop("project", None)
            op, options = INDEX["query_options"](kind, args)
            if project is not None:
                options["project"] = project
        except ValueError as ex:
            if query_only:
                return error(-32602, f"Expected only a nonblank query string of up to {INDEX['MAX_QUERY_LENGTH']} characters")
            return error(-32602, str(ex))
        return search(kind, op, options, query_only)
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

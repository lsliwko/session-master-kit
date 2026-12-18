"""Search usage from provider transcripts, advisory hints and project search setup."""
import json
import ntpath
import os
import re
import sys

if "M" not in globals():
    from smk.base.flat import MASTER as M

WARNING_AT = 10
SEARCHES = {"doc-search.py": {"q", "section", "toc", "tool", "usage", "decision", "local"},
            "code-search.py": {"q", "def", "outline", "callers", "callees", "uses", "hier", "str", "writers", "local"}}
RANGES = ("offset", "limit", "StartLine", "EndLine", "start_line", "end_line", "pages", "range")


def commands(raw, powershell=False):
    """Yield simple commands, respecting quoted arguments and shell separators without executing any input."""
    import shlex
    if isinstance(raw, list):
        yield raw
        return
    if not isinstance(raw, str):
        return
    lexer = shlex.shlex(raw, posix=True, punctuation_chars=";&|\n")
    if powershell:
        lexer.escape = ""
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    words = []
    try:
        for word in lexer:
            if re.fullmatch(r"[;&|\n]+", word):
                if words:
                    yield words
                    words = []
            elif words or not (re.match(r"\w+=", word) or word in ("env", "command")):
                words.append(word)
    except ValueError:
        return
    if words:
        yield words


def shell_calls(raw, nested=False, powershell=False):
    """Classify commands by executable and subcommand, including literal shell commands."""
    for words in commands(raw, powershell):
        if not words:
            continue
        exe = ntpath.basename(words[0])
        if exe.lower().endswith(".exe"):
            exe = exe[:-4].lower()
        args = words[1:]
        if exe in ("sh", "bash", "zsh") and not nested and len(args) > 1 and args[0].endswith("c"):
            yield from shell_calls(args[1], True)
        elif exe.lower() in ("powershell", "pwsh") and not nested:
            for i, arg in enumerate(args[:-1]):
                if arg.lower() in ("-command", "-c"):
                    yield from shell_calls(" ".join(args[i + 1:]), nested=True, powershell=True)
                    break
        elif exe.lower() in ("grep", "rg", "egrep", "fgrep", "select-string", "findstr") or (exe == "sed" and any(re.fullmatch("-[a-zA-Z]*n[a-zA-Z]*", a) for a in args)):
            yield "greps", exe, args
        elif exe == "cat" and any(not a.startswith(("-", ">", "<")) for a in args) and ">" not in args:
            yield "whole_reads", exe, args
        else:
            if re.fullmatch(r"python[0-9.]*|py", exe):
                while args and args[0].startswith("-"):
                    args = args[2 if args[0] in ("-X", "-W") else 1:]
                if not args:
                    continue
                exe, args = ntpath.basename(args[0]), args[1:]
            if args and args[0] in SEARCHES.get(exe, ()):
                yield "cli", exe, args


def count_call(counts, tool, args):
    """Count one normalized invocation. Tool results and range reads do not contribute."""
    if re.search(r"(?:^|__|[./:]|session-master-search_)search_(docs|code)$", tool or ""):
        counts["mcp"] += 1
    elif tool == "Grep":
        counts["greps"] += 1
    elif isinstance(args, dict):
        if tool == "Read" and not any(args.get(k) is not None for k in RANGES):
            counts["whole_reads"] += 1
        elif tool == "Bash":
            for key, _, _ in shell_calls(args.get("command") or args.get("cmd")):
                counts[key] += 1


def measure(job, provider, path):
    """Read a transcript with the statistics parser. Only recognized requests or calls establish a known count."""
    row = dict(job=job, provider=provider, model="unknown")
    counts = dict(cli=0, mcp=0, greps=0, whole_reads=0)
    known = False
    if path:
        try:
            fmt = M.P.detect_transcript_format(path)
            for event in M.P.parse_transcript(fmt, path, include_agents=True):
                if event.get("model") and event["kind"] in ("request", "turn_context", "session_meta"):
                    row["model"] = event["model"]
                if event["kind"] == "request":
                    known = True
                    for tool, args in event.get("tool_uses") or ():
                        count_call(counts, tool, args)
                elif event["kind"] == "tool_use_only":
                    known = True
                    count_call(counts, event["tool"], event["args"])
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            known = False
    counts["index_searches"] = counts["cli"] + counts["mcp"]
    row.update(counts if known else dict.fromkeys(counts, "unknown"))
    return row


def transcripts():
    """Yield provider, session or child ID, file and agent label for this project's statistics logs."""
    for session in M.P.discover_sessions(M.PROJECT):
        for path, kind in session["files"]:
            sid = session["sid"]
            if kind != "session":
                sid = M.P.transcript_agent_id(path) or os.path.splitext(os.path.basename(path))[0]
                if os.path.basename(path) == "transcript.jsonl":
                    sid = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))
            yield session["provider"], sid, path, kind


def launches(logs):
    """Link separately logged child sessions to job names from normalized agent launches."""
    children = {}
    for provider, sid, path, _ in logs:
        if not M.P.has_session_prefix(sid):
            continue
        try:
            fmt = M.P.detect_transcript_format(path)
            for event in M.P.parse_transcript(fmt, path, include_agents=True):
                child = event.get("agent_id")
                if not child:
                    continue
                args = event.get("args") or {}
                match = re.search(r"(?:briefs|agent-status)/([\w.-]+)\.md\b", str(args.get("message") or args.get("prompt")))
                children[provider, child] = (match.group(1) if match else args.get("task_name")) or children.get((provider, child), child)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return children


def matches(key, sid):
    """Match exact IDs and provider-prefixed session IDs."""
    return M.P.is_session_key(sid, key) or (sid.startswith("session-") and sid.endswith("-" + key))


def report(job=None, registry=None):
    """Resolve registered job names to unique transcripts, also listing unregistered child logs."""
    agents = [r for r in (M.read_procs() if registry is None else registry) if r.get("kind") == "agent"]
    if job:
        agents = [r for r in agents if job in (r.get("agent"), r.get("agent_id"))] or [{"agent": job}]
    logs = list(transcripts())
    direct = job and (agents[0].get("agent_id") or any(matches(job, sid) for _, sid, _, _ in logs))
    children = {} if direct else launches(logs)
    if not job:
        for (provider, child), name in children.items():
            if not any(child == r.get("agent_id") or name == r.get("agent") for r in agents):
                agents.append({"agent": name, "agent_id": child, "provider": provider})
    used = set()
    for agent in agents:
        name = agent["agent"]
        key = agent.get("agent_id") or name
        found = [(p, path) for p, sid, path, _ in logs if matches(key, sid) and agent.get("provider", p) == p]
        if not found and not agent.get("agent_id"):
            ids = [(p, child) for (p, child), label in children.items() if label == name]
            found = [(p, path) for p, sid, path, _ in logs if any(p == host and matches(child, sid) for host, child in ids)]
        if not found and not agent.get("agent_id"):
            found = [(p, path) for p, _, path, kind in logs if kind.startswith("agent:") and
                     re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", kind, re.I)]
        provider, path = found[0] if len(found) == 1 else (agent.get("provider", "unknown"), None)
        used.add(path)
        yield measure(name, provider, path)
    if not job:
        for provider, sid, path, kind in logs:
            if path not in used and kind != "session":
                yield measure(sid, provider, path)


def summary(row):
    """Format the counters and flag repeated scans with no search calls."""
    warning = " WARNING: many greps without an index search" if row["index_searches"] == 0 and row["greps"] >= WARNING_AT else ""
    return ("index searches {index_searches} (CLI {cli}, MCP {mcp}), greps {greps}, whole-file reads {whole_reads}".format(**row)
            + warning)


def done(name, registry):
    """Print one best-effort measurement without making agent completion depend on telemetry."""
    try:
        line = summary(next(report(name, registry)))
    except Exception:
        line = summary(measure(name, "unknown", None))
    print(line)


def cli(args):
    """Run master.py index-use [JOB] [--json]."""
    import argparse
    parser = argparse.ArgumentParser(prog="master.py index-use")
    parser.add_argument("job", nargs="?")
    parser.add_argument("--json", action="store_true")
    opts = parser.parse_args(args)
    rows = list(report(opts.job))
    if opts.json:
        print(json.dumps(rows))
    else:
        for row in rows:
            print("{job} [{provider}/{model}] ".format(**row) + summary(row))
        if not rows:
            print("No agents found")


def scan_kinds(command, cwd):
    """Identify recursive searches over source and documentation directories, excluding single files."""
    code = M.CONFIG.get("code_search", {})
    docs = M.CONFIG.get("doc_search", {})
    sources = {"src", "source", "lib", "session-master-kit", *code.get("roots", [])} - {"."}
    folders = {"docs", "doc", *(g.split("/")[0] for g in docs.get("globs", []) if "/" in g)}
    for _, exe, args in shell_calls(command):
        if exe != "rg" and not (exe in ("grep", "egrep", "fgrep") and any(
                a in ("--recursive", "--dereference-recursive") or re.fullmatch("-[a-zA-Z]*[rR][a-zA-Z]*", a) for a in args)):
            continue
        if any(a in ("--files", "--help", "--version") for a in args):
            continue
        paths = [a for a in args if not a.startswith("-")]
        if not any(a.startswith("--regexp=") for a in args):
            paths = paths[1:]
        for arg in paths or ["."]:
            path = os.path.relpath(os.path.join(cwd, arg), M.PROJECT).replace(os.sep, "/")
            if path.startswith("../") or os.path.isfile(os.path.join(M.PROJECT, path)):
                continue
            if path == ".":
                yield "code"
                yield "doc"
            elif any(part in folders for part in path.split("/")):
                yield "doc"
            elif any(part in sources for part in path.split("/")) or any(path.startswith(d + "/") or path == d for d in sources):
                yield "code"


def hint(data):
    """Claim each indexed kind once per session with an exclusive marker. Never open SQLite in the hook."""
    import hashlib
    sid = data.get("session_id") or data.get("codex_session_id") or data.get("transcript_path")
    if not sid:
        return ""
    rag = M.P.env_rag_dir() or os.path.join(M.STATE, "rag")
    db = os.environ.get("CODE_SEARCH_DB") or M.CONFIG.get("code_search", {}).get("db")
    files = {"doc": os.path.join(rag, "docs.sqlite"),
             "code": os.path.join(M.PROJECT, db) if db else os.path.join(rag, "code.sqlite")}
    folder = os.path.join(M.STATE, "index-hints")
    search_dir = (M.CONFIG.get("reread_guard") or {}).get("search_dir") or M.KIT_REL
    hints = []
    for kind in dict.fromkeys(scan_kinds(data["tool_input"]["command"], data.get("cwd") or M.PROJECT)):
        if not os.path.isfile(files[kind]):
            continue
        try:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, hashlib.sha256(sid.encode()).hexdigest() + "-" + kind), "x"):
                hints.append("python3 -I %s/%s-search.py q QUERY" % (search_dir.rstrip("/"), kind))
        except OSError:
            continue
    return "HINT: try " + " or ".join(hints) if hints else ""


def emit_hint(proto, text, allow, default):
    """Extend the host's normal response without changing its permission decision."""
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()) as buf:
        rc = M.P.emit_pre_tool_result(proto, allow_reason=("plugin " + "; ".join(allow)) if allow else None,
                                      default_decision=default)
    result = json.loads(buf.getvalue() or "{}")
    if proto == "cursor":
        result["agentMessage"] = text
    elif proto in ("antigravity", "gemini-cli"):
        result["reason"] = (result.get("reason", "") + " " + text).strip()
    else:
        with contextlib.redirect_stdout(io.StringIO()) as context:
            M.P.emit_context_injection(proto, "PreToolUse", text)
        for key, value in json.loads(context.getvalue()).items():
            if key in result and isinstance(value, dict):
                result[key].update(value)
            else:
                result[key] = value
    print(json.dumps(result))
    return rc


def query_connection(path, connect, refresh, args):
    """Use the normal index when writable. A sandbox may deny writes at open, schema setup or refresh."""
    import sqlite3
    from pathlib import Path
    db = Path(path).absolute()
    if not db.exists() or (os.access(db, os.W_OK) and os.access(db.parent, os.W_OK)):
        conn = None
        try:
            conn = connect()
            if not getattr(args, "no_index", False) and getattr(args, "cmd", None) != "stats":
                refresh(args, conn)
            return conn
        except (sqlite3.Error, OSError, ValueError) as exc:
            if conn is not None:
                conn.close()
            if not db.is_file() or not (isinstance(exc, PermissionError) or re.search("readonly|read-only|unable to open", str(exc), re.I)):
                if conn is None:
                    raise
                print(f"(auto index skipped: {exc})", file=sys.stderr)
                return connect()
    uri = db.as_uri() + "?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("select count(*) from sqlite_master")
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
        # A checkpointed WAL database may require a writable directory for missing sidecars.
        if os.path.exists(str(db) + "-wal") and os.path.getsize(str(db) + "-wal"):
            raise
        conn = sqlite3.connect(uri + "&immutable=1", uri=True)
    print("Read-only index, results may be stale.")
    return conn


SERVER = "session-master-search"
PROJECT_CONFIG = {"claude": ".mcp.json", "codex": ".codex/config.toml", "gemini-cli": ".gemini/settings.json",
                  "cursor": ".cursor/mcp.json", "opencode": "opencode.json", "kiro": ".kiro/settings/mcp.json",
                  "roo": ".roo/mcp.json"}
MANUAL_CONFIG = {"copilot": "~/.copilot/mcp-config.json", "windsurf": "~/.codeium/windsurf/mcp_config.json",
                 "antigravity": "~/.gemini/antigravity/mcp_config.json", "cline": "~/.cline/data/settings/cline_mcp_settings.json"}


def merge_toml(original):
    """Append a single Codex table without serializing existing TOML or replacing a custom entry."""
    text = (original or b"").decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    block = newline.join(("[mcp_servers." + SERVER + "]", 'command = "python3"',
                          'args = ["-I", "session-master-kit/search-mcp.py"]', ""))
    updated = text + (newline if text else "") + block
    try:
        import tomllib
    except ImportError:  # Python 3.8-3.10
        if SERVER in text:
            return original
        if re.search(r"(?m)^\s*mcp_servers\s*=", text):
            raise ValueError("cannot extend inline mcp_servers")
    else:
        servers = tomllib.loads(text).get("mcp_servers", {})
        if not isinstance(servers, dict):
            raise ValueError("invalid mcp_servers")
        if SERVER in servers:
            return original
        tomllib.loads(updated)
    return updated.encode()


def plan_mcp(root, hosts, changes, unique_object, merge_entry, load_jsonc):
    """Stage project-only entries alongside hook edits, sharing the setup preview, backup and approval."""
    from pathlib import Path
    if root == Path.home().resolve():
        raise ValueError("refusing MCP setup in the user home directory")
    for host in hosts:
        if host in MANUAL_CONFIG:
            entry = {"command": "python3", "args": ["-I", str(root / "session-master-kit/search-mcp.py")]}
            if host == "copilot":
                entry["tools"] = ["*"]
            print(host, "manual only, add to", MANUAL_CONFIG[host], json.dumps({"mcpServers": {SERVER: entry}}))
            continue
        if host not in PROJECT_CONFIG:
            continue
        path = root / PROJECT_CONFIG[host]
        if host == "opencode":
            path = next((root / rel for rel in ("opencode.jsonc", "opencode.json", ".opencode/opencode.json")
                         if (root / rel).exists()), path)
        if path.resolve() != path:
            raise ValueError("refusing linked settings: " + str(path))
        if path in changes:
            original, current = changes[path]
        else:
            original = current = path.read_bytes() if path.exists() else None
        try:
            if host == "codex":
                updated = merge_toml(current)
            else:
                if path.suffix == ".jsonc":
                    settings = load_jsonc(current.decode("utf-8-sig"))
                else:
                    settings = json.loads(current, object_pairs_hook=unique_object) if current is not None else {}
                if not isinstance(settings, dict):
                    raise ValueError("settings must be an object")
                before = json.dumps(settings)
                merge_entry(settings, host)
                updated = current if before == json.dumps(settings) else (
                    json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
        except ValueError as exc:
            raise ValueError(f"cannot merge {path}: {exc}") from exc
        if updated != current:
            changes[path] = original, updated
            print("merge and back up" if original is not None else "create", path, "for", host, "MCP")
        else:
            print("unchanged", path)

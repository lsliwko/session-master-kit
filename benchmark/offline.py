#!/usr/bin/env python3
"""Offline token benchmark for a project and its recorded Claude Code transcripts (no network, deterministic).

Reads ~/.claude/projects/<encoded project path>/*.jsonl (and <session>/subagents/*.jsonl) read-only and reports

  1. MEASURED   real `usage` numbers of the transcripts (input / cache creation / cache read / output) per model,
                tokens of the first request of each transcript (= what a session start really costs),
                hook nudges that were actually emitted while the kit was active.
  2. ESTIMATED  start-load tokens: the files auto-loaded at session start (same file set as `master.py start-load`).
  3. ESTIMATED  counterfactual savings of the kit's hooks replayed over the recorded tool calls:
                reread-guard (session-master-kit/reread-guard-hook.py), large-file tip, large-output warning
                (smk/hooks/after_tool.py) and code-search / doc-search calls versus the whole-file Read they replace.

Every row says whether it is `measured` (taken from transcripts as recorded) or `estimated` (needs an assumption).
Text sizes use ONE estimator: tokens = ceil(chars / 4) (the kit's own, providers.record_guard_event).
Only counts and sizes are written to the result files; transcript text is never copied.
Needs Python 3.8+, standard library only.
"""
import argparse
import datetime
import glob
import hashlib
import json
import multiprocessing
import os
import re
import shlex
import statistics
import sys
import time

PARSER_VERSION = 3
SEARCH_TOOLS = ("code-search.py", "doc-search.py")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
DOC_SUFFIXES = (".md", ".txt", ".rst", ".adoc", ".html", ".htm")
NUDGE_MARKERS = ("REREAD GUARD", "LARGE FILE TIP", "LARGE OUTPUT", "TOKEN TIP", "CONTEXT CAP")
WANTED_TYPES = ("assistant", "user", "system", "attachment")


def default_bench_dir():
    """Return the per-user folder for benchmark caches and results, outside the kit checkout.

    $SESSION_MASTER_BENCH_DIR, else $XDG_CACHE_HOME/session-master-kit/bench, else ~/.cache/session-master-kit/bench.
    The parsed fact sheets name files of the measured project, so they never belong in a repository.
    """
    env = os.environ.get("SESSION_MASTER_BENCH_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "session-master-kit", "bench")


def est_tokens(chars):
    """The single text-size estimator of this benchmark (and of the kit): ceil(chars / 4)."""
    return (int(chars) + 3) // 4


def encode_project_dir(path):
    """Claude Code stores transcripts under ~/.claude/projects/<path with every non-alphanumeric char as '-'>."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(path))


def transcript_files(tdir):
    """Return the sorted session transcripts of `tdir` followed by the sorted subagent transcripts below it."""
    files = sorted(glob.glob(os.path.join(tdir, "*.jsonl")))
    files += sorted(glob.glob(os.path.join(tdir, "*", "subagents", "*.jsonl")))
    return files


def result_stats(content):
    """(chars, newline count) of a tool_result content (string or list of blocks); images count as 0 chars."""
    if isinstance(content, str):
        return len(content), content.count("\n")
    chars = lines = 0
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and isinstance(b.get("text"), str):
                chars += len(b["text"])
                lines += b["text"].count("\n")
    return chars, lines


def _rel(path, project):
    """Return `path` relative to `project` when it lies inside it; keep other paths (and non-strings as "") unchanged."""
    if not isinstance(path, str):
        return ""
    if os.path.isabs(path):
        try:
            rel = os.path.relpath(path, project)
        except ValueError:
            return path
        return path if rel.startswith("..") else rel
    return path


def _search_info(command, project):
    """For a Bash command that runs code-search.py / doc-search.py: [tool, subcommand, first existing project file size or -1]."""
    tool = next((t for t in SEARCH_TOOLS if t in command), None)
    if tool is None:
        return None
    try:
        toks = shlex.split(command, posix=True)
    except ValueError:
        toks = command.split()
    sub = ""
    size = -1
    after = False
    for t in toks:
        if after and not sub and not t.startswith("-"):
            sub = t[:20]
            continue
        if t.endswith(tool):
            after = True
            continue
        if after and size < 0:
            cand = t if os.path.isabs(t) else os.path.join(project, t)
            if os.path.isfile(cand):
                try:
                    size = os.path.getsize(cand)
                except OSError:
                    size = -1
    return [tool, sub, size]


def extract_file(args):
    """Parse one transcript into a small JSON-able fact sheet (no transcript text)."""
    path, project = args
    usage = {}
    order = []
    calls = []
    results = {}
    nudges = {}
    first_total = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith('{"type":"') and line[9:line.find('"', 9)] not in WANTED_TYPES:
                continue  # cheap skip of the bulky api-request / data-flow records
            try:
                o = json.loads(line)
            except ValueError:
                continue
            t = o.get("type")
            if t == "assistant":
                m = o.get("message") or {}
                u = m.get("usage")
                mid = m.get("id") or o.get("requestId") or o.get("uuid")
                model = m.get("model") or ""
                if isinstance(u, dict) and model != "<synthetic>":
                    cur = [int(u.get("input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0),
                           int(u.get("cache_read_input_tokens") or 0), int(u.get("output_tokens") or 0)]
                    if mid not in usage:
                        usage[mid] = [model] + cur
                        order.append(mid)
                        if first_total is None:
                            first_total = sum(cur[:3])
                    else:
                        prev = usage[mid]
                        usage[mid] = [prev[0] or model] + [max(a, b) for a, b in zip(prev[1:], cur)]
                content = m.get("content")
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            name = b.get("name") or ""
                            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                            info = None
                            if name == "Read":
                                info = [_rel(inp.get("file_path") or inp.get("path") or "", project),
                                        inp.get("offset"), inp.get("limit")]
                            elif name in EDIT_TOOLS:
                                info = [_rel(inp.get("file_path") or inp.get("notebook_path") or "", project)]
                            elif name == "Bash" and isinstance(inp.get("command"), str):
                                info = _search_info(inp["command"], project)
                            calls.append([b.get("id") or "", name, info])
            elif t == "user":
                m = o.get("message") or {}
                content = m.get("content")
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            chars, lines = result_stats(b.get("content"))
                            results[b.get("tool_use_id") or ""] = [chars, lines, 1 if b.get("is_error") else 0]
            elif t in ("system", "attachment"):
                blob = json.dumps(o.get("hookAdditionalContext") if t == "system" else o.get("attachment"))
                if "GUARD" in blob or "TIP" in blob or "LARGE OUTPUT" in blob or "CONTEXT CAP" in blob:
                    for mk in NUDGE_MARKERS:
                        if mk in blob:
                            nudges[mk] = nudges.get(mk, 0) + blob.count(mk)
    return {"usage": [usage[i] for i in order], "calls": calls, "results": results, "nudges": nudges,
            "first_total": first_total}


def load_facts(files, project, cache_dir, jobs, use_cache=True):
    """Fact sheet per transcript, cached by (path, size, mtime) so that repeated runs are fast."""
    out = {}
    todo = []
    for f in files:
        st = os.stat(f)
        key = hashlib.sha1(("%d|%s|%s|%d|%d" % (PARSER_VERSION, f, project, st.st_size, int(st.st_mtime))).encode()).hexdigest()
        cp = os.path.join(cache_dir, key + ".json") if cache_dir else None
        if use_cache and cp and os.path.isfile(cp):
            try:
                with open(cp, encoding="utf-8") as fh:
                    out[f] = json.load(fh)
                continue
            except (OSError, ValueError):
                pass
        todo.append((f, cp))
    if todo:
        args = [(f, project) for f, _ in todo]
        if jobs > 1 and len(todo) > 1:
            with multiprocessing.Pool(jobs) as pool:
                res = pool.map(extract_file, args, chunksize=1)
        else:
            res = [extract_file(a) for a in args]
        for (f, cp), r in zip(todo, res):
            out[f] = r
            if use_cache and cp:
                try:
                    os.makedirs(cache_dir, exist_ok=True)
                    with open(cp, "w", encoding="utf-8") as fh:
                        json.dump(r, fh)
                except OSError:
                    pass
    return out


# ---------------------------------------------------------------- start-load (same file set as master.py start-load)
def _imports(path, seen, out):
    """Collect `path` and, recursively, every file it pulls in with an `@relative/path` line into `out`; `seen` stops cycles."""
    path = os.path.normpath(path)
    if path in seen or not os.path.isfile(path):
        return
    seen.add(path)
    out.append(path)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for ln in lines:
        m = re.match(r"^@(\S+)\s*$", ln.strip())
        if m:
            _imports(os.path.join(os.path.dirname(path), os.path.expanduser(m.group(1))), seen, out)


def _kit_config(project):
    """Return the merged kit settings of `project` (the .claude copy overrides the installed one); unreadable files are skipped."""
    cfg = {}
    for d in (os.path.join(project, "session-master-kit"), os.path.join(project, ".claude")):
        # same file names and order as providers.CONFIG_NAMES (new name first, older names as fallback)
        for name in ("session-master-config.json", "session-master.json"):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as fh:
                        cfg.update(json.load(fh))
                except (OSError, ValueError):
                    pass
                break
    return cfg


def start_load(project, memory_index=None):
    """Files auto-loaded at session start: CLAUDE.md/GEMINI.md/AGENTS.md chains (with @imports), handover, hard rules,
    skills, memory index. Mirrors smk.session.handover.start_load; tokens = ceil(chars / 4) (estimated)."""
    cfg = _kit_config(project)
    scfg = cfg.get("start_load") if isinstance(cfg.get("start_load"), dict) else {}
    handover = "docs/handover.md"
    prot = cfg.get("protected_files")
    if isinstance(prot, list) and prot:
        handover = prot[0]
    paths, seen = [], set()
    for f in ("CLAUDE.md", "GEMINI.md", "AGENTS.md"):
        _imports(os.path.join(project, f), seen, paths)
    for f in [handover, cfg.get("hard_rules_file", "docs/hard-rules.md")] + list(scfg.get("files", [])):
        _imports(os.path.join(project, f), seen, paths)
    for root in (".claude", ".agents", ".gemini", ".codex"):
        for f in sorted(glob.glob(os.path.join(project, root, "skills", "*", "SKILL.md"))):
            _imports(f, seen, paths)
    mem = memory_index or scfg.get("memory_index") or os.path.join(
        os.path.expanduser("~"), ".claude", "projects", encode_project_dir(project), "memory", "MEMORY.md")
    _imports(os.path.expanduser(mem), seen, paths)
    rows = []
    for p in paths:
        with open(p, encoding="utf-8", errors="replace") as fh:
            c = len(fh.read())
        name = os.path.relpath(p, project) if p.startswith(project) else "~/" + os.path.relpath(p, os.path.expanduser("~"))
        rows.append({"file": name, "chars": c, "tokens_est": est_tokens(c)})
    rows.sort(key=lambda r: -r["chars"])
    total = sum(r["chars"] for r in rows)
    return {"files": len(rows), "chars": total, "tokens_est": est_tokens(total), "top": rows[:8]}


# ---------------------------------------------------------------- aggregation
def _stats(vals):
    """Return count, mean, median, min and max of `vals` (only {"n": 0} for an empty list)."""
    vals = sorted(vals)
    if not vals:
        return {"n": 0}
    return {"n": len(vals), "mean": round(statistics.mean(vals)), "median": round(statistics.median(vals)),
            "min": vals[0], "max": vals[-1]}


def analyse(facts, project, threshold=3, large_lines=400, large_bytes=16384, compliance=0.5, reduction=0.7):
    """Aggregate per-transcript facts into measured token usage and a replay of the kit's read and search hooks.

    Replays every Read/Bash call against the reread threshold and the large-file/large-output limits; the estimated saving
    scales the exposed tokens by `compliance` (share of nudges acted on) and `reduction` (share of a result avoided).
    """
    tot = {"input": 0, "cache_creation": 0, "cache_read": 0, "output": 0, "assistant_messages": 0}
    models = {}
    main_first, sub_first = [], []
    nudges = {}
    ntools = {}
    cat = {k: {"events": 0, "exposure_tokens": 0} for k in ("reread", "large_file", "large_output")}
    search = {"calls": 0, "resolved_calls": 0, "actual_tokens": 0, "whole_file_tokens": 0, "saved_tokens": 0, "by_tool": {}}
    for f, fa in facts.items():
        is_sub = os.sep + "subagents" + os.sep in f
        for model, i, cc, cr, out in fa["usage"]:
            tot["input"] += i
            tot["cache_creation"] += cc
            tot["cache_read"] += cr
            tot["output"] += out
            tot["assistant_messages"] += 1
            mm = models.setdefault(model or "unknown", {"messages": 0, "input": 0, "cache_creation": 0, "cache_read": 0, "output": 0})
            mm["messages"] += 1
            mm["input"] += i
            mm["cache_creation"] += cc
            mm["cache_read"] += cr
            mm["output"] += out
        if fa.get("first_total"):
            (sub_first if is_sub else main_first).append(fa["first_total"])
        for k, v in fa["nudges"].items():
            nudges[k] = nudges.get(k, 0) + v
        seen_reads = {}
        for cid, name, info in fa["calls"]:
            ntools[name] = ntools.get(name, 0) + 1
            res = fa["results"].get(cid)
            chars, lines, err = res if res else (0, 0, 0)
            if name in EDIT_TOOLS and info and info[0]:
                for k in [k for k in seen_reads if k[0] == info[0]]:
                    del seen_reads[k]
                continue
            if name == "Read" and info and info[0] and not err:
                rng = "" if info[1] is None and info[2] is None else ":%s-%s" % (info[1] or "", info[2] or "")
                key = (info[0], rng)
                seen_reads[key] = seen_reads.get(key, 0) + 1
                is_doc = info[0].lower().endswith(DOC_SUFFIXES)
                if seen_reads[key] >= threshold:
                    c = "reread"
                elif seen_reads[key] == 1 and not rng and not is_doc and lines > large_lines:
                    c = "large_file"
                elif chars >= large_bytes:
                    c = "large_output"
                else:
                    continue
                cat[c]["events"] += 1
                cat[c]["exposure_tokens"] += est_tokens(chars)
            elif name == "Bash" and not err:
                if info:
                    search["calls"] += 1
                    tl = search["by_tool"].setdefault(info[0], {"calls": 0, "resolved_calls": 0, "saved_tokens": 0})
                    tl["calls"] += 1
                    if info[2] >= 0:
                        a, w = est_tokens(chars), est_tokens(info[2])
                        search["resolved_calls"] += 1
                        search["actual_tokens"] += a
                        search["whole_file_tokens"] += w
                        search["saved_tokens"] += max(0, w - a)
                        tl["resolved_calls"] += 1
                        tl["saved_tokens"] += max(0, w - a)
                elif chars >= large_bytes:
                    cat["large_output"]["events"] += 1
                    cat["large_output"]["exposure_tokens"] += est_tokens(chars)
    for c in cat.values():
        c["saved_tokens_estimated"] = int(c["exposure_tokens"] * compliance * reduction)
        c["saved_tokens_upper_bound"] = int(c["exposure_tokens"] * reduction)
    all_tokens = tot["input"] + tot["cache_creation"] + tot["cache_read"] + tot["output"]
    return {
        "usage_measured": dict(tot, total=all_tokens, models=models),
        "first_request_tokens_measured": {"main_sessions": _stats(main_first), "subagents": _stats(sub_first)},
        "nudges_observed_measured": nudges,
        "tool_calls_measured": ntools,
        "hook_replay_estimated": dict(cat),
        "search_tools": search,
        "assumptions": {"threshold": threshold, "large_file_lines": large_lines, "large_output_bytes": large_bytes,
                        "compliance": compliance, "reduction": reduction},
    }


def fmt(n):
    """Format an integer with thousands separators."""
    return "{:,}".format(int(n))


def render(report):
    """Return the Markdown text of a report built by build_report."""
    p = report["project"]
    u = report["analysis"]["usage_measured"]
    a = report["analysis"]
    sl = report["start_load"]
    L = []
    L.append("# Offline kit benchmark: %s" % p["name"])
    L.append("")
    L.append("Generated %s. Transcripts: %d files (%d sessions, %d subagents). Kit installed in project: %s."
             % (report["generated"], p["transcript_files"], p["sessions"], p["subagent_files"], "yes" if p["kit_installed"] else "no"))
    L.append("Estimator for text sizes: tokens = ceil(chars / 4). `measured` = from transcript `usage` / recorded results; `estimated` = needs an assumption.")
    L.append("")
    L.append("## Tokens used in the recorded transcripts (measured)")
    L.append("")
    L.append("| Kind | Tokens |")
    L.append("|---|---:|")
    for k, lab in (("input", "input (uncached)"), ("cache_creation", "cache creation"), ("cache_read", "cache read"),
                   ("output", "output"), ("total", "total")):
        L.append("| %s | %s |" % (lab, fmt(u[k])))
    L.append("")
    L.append("| Model | Messages | Input | Cache creation | Cache read | Output |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for m, v in sorted(u["models"].items(), key=lambda kv: -kv[1]["messages"]):
        L.append("| %s | %s | %s | %s | %s | %s |" % (m, fmt(v["messages"]), fmt(v["input"]), fmt(v["cache_creation"]),
                                                    fmt(v["cache_read"]), fmt(v["output"])))
    L.append("")
    L.append("## Session start (start-load files estimated, first request measured)")
    L.append("")
    L.append("| Quantity | Value | Basis |")
    L.append("|---|---:|---|")
    L.append("| start-load files | %d files, %s chars, ~%s tokens | estimated (chars/4) |" % (sl["files"], fmt(sl["chars"]), fmt(sl["tokens_est"])))
    fr = a["first_request_tokens_measured"]
    for k, lab in (("main_sessions", "first request, main sessions"), ("subagents", "first request, subagents")):
        s = fr[k]
        if s["n"]:
            L.append("| %s | median %s (min %s, max %s, n=%d) | measured (input+cache, incl. system prompt and tools) |"
                     % (lab, fmt(s["median"]), fmt(s["min"]), fmt(s["max"]), s["n"]))
    L.append("")
    L.append("Largest start-load files: " + ", ".join("%s (~%s)" % (r["file"], fmt(r["tokens_est"])) for r in sl["top"][:5]))
    L.append("")
    L.append("## Hook counterfactual replayed over recorded tool calls")
    L.append("")
    asm = a["assumptions"]
    L.append("Assumptions (flags): reread threshold %d, large file > %d lines, large output >= %s chars, compliance %.2f "
             "(share of nudged events where the model acts on the hint), reduction %.2f (share of the result avoided when it does)."
             % (asm["threshold"], asm["large_file_lines"], fmt(asm["large_output_bytes"]), asm["compliance"], asm["reduction"]))
    L.append("")
    L.append("| Hook | Events | Exposure tokens (measured sizes) | Upper bound saved | Estimated saved |")
    L.append("|---|---:|---:|---:|---:|")
    names = {"reread": "reread-guard (same file re-read)", "large_file": "large-file tip (full read of long file)",
             "large_output": "large-output warning (Bash/Read >= limit)"}
    est_total = 0
    ub_total = 0
    for k in ("reread", "large_file", "large_output"):
        c = a["hook_replay_estimated"][k]
        est_total += c["saved_tokens_estimated"]
        ub_total += c["saved_tokens_upper_bound"]
        L.append("| %s | %s | %s | %s | %s |" % (names[k], fmt(c["events"]), fmt(c["exposure_tokens"]),
                                                  fmt(c["saved_tokens_upper_bound"]), fmt(c["saved_tokens_estimated"])))
    L.append("| total (each call counted once) | | | %s | %s |" % (fmt(ub_total), fmt(est_total)))
    L.append("")
    s = a["search_tools"]
    L.append("## code-search / doc-search versus whole-file Read (estimated counterfactual)")
    L.append("")
    L.append("| Calls | With resolvable file | Result tokens (measured) | Whole-file tokens (estimated, current file size) | Saved (estimated) |")
    L.append("|---:|---:|---:|---:|---:|")
    L.append("| %s | %s | %s | %s | %s |" % (fmt(s["calls"]), fmt(s["resolved_calls"]), fmt(s["actual_tokens"]),
                                             fmt(s["whole_file_tokens"]), fmt(s["saved_tokens"])))
    L.append("")
    obs = a["nudges_observed_measured"]
    L.append("## Nudges actually emitted while recorded (measured)")
    L.append("")
    L.append(", ".join("%s: %s" % (k, fmt(v)) for k, v in sorted(obs.items())) if obs else "none recorded (kit hooks were not active or left no trace)")
    L.append("")
    share = (est_total + s["saved_tokens"]) * 100.0 / max(1, u["total"])
    L.append("Estimated saving (hooks + search tools) = %s tokens = %.3f %% of all recorded tokens. "
             "Caveat: a result that stays in context is re-read from cache on every later turn, so a token not read early saves more than one token of cache reads; "
             "this table counts it once." % (fmt(est_total + s["saved_tokens"]), share))
    L.append("")
    return "\n".join(L)


def build_report(project, tdir, args):
    """Parse the transcripts of `tdir` (optionally only the newest ones), analyse them and return the report dictionary."""
    files = transcript_files(tdir)
    if args.max_files:
        files = files[-args.max_files:]
    t0 = time.time()
    cache = None if args.no_cache else (getattr(args, "cache_dir", None) or os.path.join(default_bench_dir(), "cache"))
    facts = load_facts(files, project, cache, args.jobs, use_cache=not args.no_cache)
    analysis = analyse(facts, project, args.threshold, args.large_lines, args.large_bytes, args.compliance, args.reduction)
    subs = sum(1 for f in files if os.sep + "subagents" + os.sep in f)
    kit = os.path.isdir(os.path.join(project, "session-master-kit"))
    return {
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "project": {"name": os.path.basename(project.rstrip(os.sep)), "transcript_files": len(files),
                    "sessions": len(files) - subs, "subagent_files": subs, "kit_installed": kit},
        "start_load": start_load(project),
        "analysis": analysis,
        "runtime_seconds": round(time.time() - t0, 1),
        "labels": {"measured": "taken from transcripts as recorded", "estimated": "needs an assumption or the chars/4 estimator"},
    }


def main(argv=None):
    """Command-line entry point: analyse the recorded transcripts of a project and write the JSON and Markdown results."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", default=os.getcwd(), help="project directory (default: current)")
    ap.add_argument("--transcripts", help="transcript directory (default: ~/.claude/projects/<encoded project path>)")
    ap.add_argument("--out", default=os.path.join(default_bench_dir(), "results"),
                    help="result directory (default: <bench dir>/results, see SESSION_MASTER_BENCH_DIR)")
    ap.add_argument("--cache-dir", default=os.path.join(default_bench_dir(), "cache"),
                    help="fact-sheet cache directory (default: <bench dir>/cache)")
    ap.add_argument("--threshold", type=int, default=3, help="reread-guard threshold (kit default 3)")
    ap.add_argument("--large-lines", type=int, default=400, help="large-file tip limit in lines (kit default 400)")
    ap.add_argument("--large-bytes", type=int, default=16384, help="large-output limit (kit default 16384)")
    ap.add_argument("--compliance", type=float, default=0.5, help="assumed share of nudges the model acts on")
    ap.add_argument("--reduction", type=float, default=0.7, help="assumed share of a result avoided when acting on a nudge")
    ap.add_argument("--max-files", type=int, default=0, help="only the newest N transcript files (0 = all)")
    ap.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), help="parallel parse workers")
    ap.add_argument("--no-cache", action="store_true", help="ignore and do not write the fact-sheet cache")
    ap.add_argument("--quiet", action="store_true", help="do not print the markdown")
    args = ap.parse_args(argv)
    project = os.path.abspath(args.project)
    tdir = args.transcripts or os.path.join(os.path.expanduser("~"), ".claude", "projects", encode_project_dir(project))
    if not os.path.isdir(tdir):
        print("note: no transcript directory %s; reporting start-load only" % tdir, file=sys.stderr)
    report = build_report(project, tdir, args)
    os.makedirs(args.out, exist_ok=True)
    stem = "offline-%s-%s" % (re.sub(r"[^A-Za-z0-9._-]", "_", report["project"]["name"]), datetime.date.today().isoformat())
    with open(os.path.join(args.out, stem + ".json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True)
    md = render(report)
    with open(os.path.join(args.out, stem + ".md"), "w", encoding="utf-8") as fh:
        fh.write(md + "\n")
    if not args.quiet:
        print(md)
    print("wrote %s.{md,json} in %s (%.1f s)" % (stem, args.out, report["runtime_seconds"]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

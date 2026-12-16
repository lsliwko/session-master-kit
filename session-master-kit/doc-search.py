#!/usr/bin/env python3
"""doc-search: section retrieval over markdown docs (SQLite FTS5, BM25, stdlib only, no server).

Replaces whole-doc Reads: returns only the top matching sections.
Root: --root, else $SESSION_MASTER_PROJECT_DIR or a provider alias, else the nearest directory with .git or a project-local provider folder, else the current directory.
Indexing the home directory or one of its ancestors requires --force-root.

  doc-search.py index [--root DIR] [--glob PAT ...]      incremental by mtime (default root: the project; --default-globs: back to the configured globs)
  doc-search.py q "question" [-k 3] [--cap 1500] [--helper|--no-helper]   top sections (heading path, file:lines, text)
  doc-search.py section FILE "Heading" [--cap N]          one section (heading substring, case-insensitive)
  doc-search.py toc FILE                                  headings with line numbers and sizes
  doc-search.py stats                                     db path, size, chunk count

q/section/toc first run a quiet incremental index when the last index is older than 15 s (~0.3 s; same root and globs as the
last explicit `index`); `--no-index` skips it. A db that was never built is not built automatically: run `index` once.

Default indexed files: AGENTS.md, CLAUDE.md, README.md, docs/**/*.md except docs/agent-status/ and the questions/tasks files.
Configure in <project>/session-master-kit/session-master-config.json (or .claude/session-master-config.json): "doc_search": {"globs": ["docs/**/*.md", "AGENTS.md"], "exclude": ["docs/agent-status/"]}
(--glob on the command line overrides the globs). The root is also searched when `q`/`section` run from a sub folder.
Optional helper LLM ("helper_llm" in the configuration, off by default; helper_llm.py): `q` reranks its best keyword matches with
it and falls back to the keyword order when it is off, unreachable, busy or slower than helper_llm.search_timeout.
DB: <state dir>/rag/docs.sqlite; state dir = $SESSION_MASTER_DIR / $CLAUDE_MASTER_DIR / $GEMINI_MASTER_DIR / $CODEX_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder
name> (the kit's state dir).
Run with `python3 -I`.
"""
import argparse, glob, json, os, re, sqlite3, sys, time


def _kit_loader():
    """Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
    mod = sys.modules.get("smk_kit_loader")
    if mod is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
        mod = type(sys)("smk_kit_loader")
        mod.__file__ = path
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), mod.__dict__)
        sys.modules["smk_kit_loader"] = mod
    return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

CHUNK = 1500  # soft split size for long sections (bytes)
FRESH_SECONDS = 15  # q/section/toc run a quiet incremental index first when the last index is older than this (--no-index skips)
STOP = set("a an and are as at be by do does for from how i in is it of on or the to what when where which who why with my we our you your can should this that there into use using need".split())


_PROVIDERS_MODULE = []


def _registry():
    """Return the providers registry (providers/__init__.py next to this script), executed once per process and reused."""
    import importlib.util
    if not _PROVIDERS_MODULE:
        prev = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec = _KL.spec("session_master_providers", os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers", "__init__.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PROVIDERS_MODULE.append(mod)
        finally:
            sys.dont_write_bytecode = prev
    return _PROVIDERS_MODULE[0]


PROJECTS = _registry().project_registry(os.path.dirname(os.path.abspath(__file__)))
if PROJECTS and __name__ == "__main__":
    PROJECTS.search_cli(__file__, sys.argv)


def find_project():
    """Return the project root using the shared provider registry."""
    return PROJECTS.folder(PROJECTS.current()) if PROJECTS else _registry().find_project()


def main_repo(root):
    """9.4.0: a git worktree (`.git` file "gitdir: <main>/.git/worktrees/<name>") maps to its main checkout (shared index)."""
    if PROJECTS:
        return root
    try:
        with open(os.path.join(root, ".git"), encoding="utf-8") as f:
            g = f.read().strip()
        if g.startswith("gitdir:"):
            gd = os.path.normpath(os.path.join(root, g[7:].strip()))
            parts = PC.posix_path(gd).split("/.git/worktrees/")
            if len(parts) == 2:
                return os.path.normpath(parts[0])
    except OSError:
        pass
    return root


PROJECT = main_repo(find_project())	# 9.4.0: worktree agents index and search the main checkout's shared index


def _load_kit_config(project, kit_dir):
    """Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py next to this script.

    The providers module is executed once per process and reused."""
    try:
        return _registry().load_config(project, kit_dir)
    except Exception:
        return {}

_CONF = PROJECTS.search_config(PROJECTS.current()) if PROJECTS else _load_kit_config(PROJECT, os.path.join(PROJECT, "session-master-kit"))	# the kit folder's file wins over the older .claude/ location
STATE = PROJECTS.state if PROJECTS else _registry().state_dir(PROJECT, _CONF)
RAG_DIR = PROJECTS.index(PROJECTS.current()) if PROJECTS else _registry().env_rag_dir() or os.path.join(STATE, "rag")	# 9.4.0: ONE index shared by the master and every agent
CFG = _CONF.get("doc_search", {}) if isinstance(_CONF.get("doc_search", {}), dict) else {}
DEFAULT_GLOBS = CFG.get("globs", _registry().instruction_files() + ["README.md", "docs/**/*.md"])
EXCLUDE = tuple(CFG.get("exclude", ["docs/agent-status/", "docs/open-questions.md", "docs/open-tasks.md"]))  # status files, master-only logs: noise


def db_path():
    """Path of the shared documentation index (docs.sqlite in the rag folder); creates the folder."""
    d = RAG_DIR
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "docs.sqlite")


def connect(timeout=30):
    """Open the index database (WAL mode) and create its tables on first use."""
    c = sqlite3.connect(db_path(), timeout=timeout)
    # 9.4.0: one index shared by the master and all agents: WAL lets searches read while another agent re-indexes
    c.execute("pragma journal_mode=wal")
    c.execute("create table if not exists files(path text primary key, mtime real, size int)")
    c.execute("create table if not exists chunks(id integer primary key, path text, l1 int, l2 int, heading text, text text)")
    c.execute("create index if not exists chunks_path on chunks(path)")
    c.execute("create virtual table if not exists fts using fts5(heading, text, content='chunks', content_rowid='id', tokenize='porter unicode61')")
    return c


def split_file(path):
    """yield (l1, l2, heading_path, text) chunks."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().split("\n")
    stack = []  # (level, title)
    cur_start, cur_head, buf = 1, os.path.basename(path), []
    in_code = False
    out = []

    def flush(end):
        """Close the section being collected at line END and add its chunks to the output."""
        txt = "\n".join(buf).strip("\n")
        if txt.strip():
            out.extend(pieces(cur_start, end, cur_head, txt))

    for i, ln in enumerate(lines, 1):
        if ln.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else re.match(r"^(#{1,6})\s+(.*\S)\s*$", ln)
        if m:
            flush(i - 1)
            lvl = len(m.group(1))
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, m.group(2)))
            cur_head = " > ".join(t for _, t in stack)
            cur_start, buf = i, [ln]
        else:
            buf.append(ln)
    flush(len(lines))
    return out


def pieces(l1, l2, head, txt):
    """Split one section into chunks of about CHUNK bytes (at blank lines when possible); returns (l1, l2, heading, text) tuples."""
    if len(txt) <= CHUNK * 1.4:
        return [(l1, l2, head, txt)]
    res, cur, cur_len, start = [], [], 0, l1
    for k, ln in enumerate(txt.split("\n")):
        cur.append(ln)
        cur_len += len(ln) + 1
        if cur_len >= CHUNK and (ln.strip() == "" or cur_len >= CHUNK * 1.4):
            res.append((start, l1 + k, head, "\n".join(cur)))
            start, cur, cur_len = l1 + k + 1, [], 0
    if "".join(cur).strip():
        res.append((start, l2, head, "\n".join(cur)))
    return res


def find_files(root, globs):
    """Relative paths of the files under ROOT matching GLOBS, minus the excluded folders and files, sorted."""
    seen = set()
    for g in globs:
        for p in glob.glob(os.path.join(root, g), recursive=True):
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if os.path.isfile(p) and not rel.startswith(EXCLUDE):
                seen.add(rel)
    return sorted(seen)


def cmd_index(a, quiet=False, paths=None, allow_path=None, timeout=30):
    """Index changed documents, optionally restricted to PATHS. Only a full scan advances last_index."""
    root = os.path.abspath(a.root)
    if PROJECTS and os.path.realpath(root) != find_project():
        sys.exit("index root must match the selected project")
    force_root = getattr(a, "force_root", False)
    if not force_root and _registry().is_home_or_parent(root):
        print(f"refused: {root} is the home directory or one of its ancestors. Pass --force-root to index it.", file=sys.stderr)
        sys.exit(2)
    from contextlib import closing
    with closing(connect(timeout=timeout)) as c:
        return _index_files(c, a, root, force_root, quiet, paths, allow_path)


def _index_files(c, a, root, force_root, quiet, paths, allow_path):
    """Apply a full or partial index update using the caller's open database."""
    # 9.4.0: the shared index belongs to one root; indexing another folder into it would drop every doc of the project
    c.execute("create table if not exists meta(k text primary key, v text)")
    had = c.execute("select v from meta where k='root'").fetchone()
    if had and os.path.normcase(os.path.realpath(had[0])) != os.path.normcase(os.path.realpath(root)) and not force_root:
        print(f"refused: the shared index {db_path()} belongs to {had[0]}, not {root}. Index that project, set SESSION_MASTER_RAG_DIR "
              f"for a separate index, or pass --force-root to replace it.", file=sys.stderr)
        sys.exit(2)
    stored = c.execute("select v from meta where k='globs'").fetchone()
    custom = bool(a.glob) or bool(stored and not getattr(a, "default_globs", False))  # a plain run keeps the globs of the last explicit run
    globs = a.glob or (json.loads(stored[0]) if custom else None) or DEFAULT_GLOBS
    files = find_files(root, globs)
    if paths is not None:
        files = [f for f in files if f in paths]
    t0 = time.time()
    c.execute("begin immediate")  # the old rows are read inside the write transaction: parallel runs do not index the same files twice
    known = {r[0]: r[1] for r in c.execute("select path, mtime from files")}
    n_new = n_chunks = 0
    reused = 0
    current = set()
    for rel in files:
        if allow_path and not allow_path(rel):
            continue
        current.add(rel)
        p = os.path.join(root, rel)
        mt = os.path.getmtime(p)
        if known.get(rel) == mt:
            reused += 1
            continue
        drop(c, rel)
        for l1, l2, head, txt in split_file(p):
            cur = c.execute("insert into chunks(path,l1,l2,heading,text) values(?,?,?,?,?)", (rel, l1, l2, head, txt))
            c.execute("insert into fts(rowid,heading,text) values(?,?,?)", (cur.lastrowid, head, txt))
            n_chunks += 1
        c.execute("insert or replace into files values(?,?,?)", (rel, mt, os.path.getsize(p)))
        n_new += 1
    removed = set(known) - current
    if paths is not None:
        removed.intersection_update(paths)
    if custom:	# a narrower --glob must not drop the other indexed files: remove only files that are gone from disk
        removed = {rel for rel in removed if (allow_path and not allow_path(rel)) or rel != rel.replace(os.sep, "/")
                   or not os.path.exists(os.path.join(root, rel))}
    for rel in removed:
        drop(c, rel)
        c.execute("delete from files where path=?", (rel,))
    c.execute("insert or replace into meta values('root', ?)", (root,))
    if paths is None:
        c.execute("insert or replace into meta values('last_index', ?)", (str(time.time()),))
    if custom:  # an explicit --glob set is remembered for the automatic refresh; without one the configured defaults apply
        c.execute("insert or replace into meta values('globs', ?)", (json.dumps(globs),))
    else:
        c.execute("delete from meta where k='globs'")
    c.commit()
    a.index_metrics = {"reused": reused, "changed": n_new, "removed": len(removed)}
    tot = c.execute("select count(*) from chunks").fetchone()[0]
    if quiet:
        return
    print(f"indexed {n_new}/{len(files)} files changed, +{n_chunks} chunks, total {tot} chunks, {time.time()-t0:.2f}s, db {os.path.getsize(db_path())//1024} KB")


def drop(c, rel):
    """Delete every chunk of the file REL from the chunk table and the full-text index."""
    for (i, h, t) in c.execute("select id, heading, text from chunks where path=?", (rel,)).fetchall():
        c.execute("insert into fts(fts,rowid,heading,text) values('delete',?,?,?)", (i, h, t))
    c.execute("delete from chunks where path=?", (rel,))


def fts_query(q):
    """Turn a question into an OR query of its significant words (stop words and one-letter parts dropped)."""
    words = re.findall(r"[^\W_][\w\-\.]*[^\W_]|[^\W_]", q)
    terms = []
    for w in words:
        parts = re.split(r"[_\-\.]", w)
        for p in parts:
            if p and p.lower() not in STOP and (len(p) > 1) and p.lower() not in terms:
                terms.append(p.lower())
    return " OR ".join('"%s"' % t for t in terms)


def search(c, q, k):
    """Return the K best chunks (path, l1, l2, heading, text, score) for the question Q, best first."""
    fq = fts_query(q)
    if not fq:
        return []
    return c.execute(
        "select c.path,c.l1,c.l2,c.heading,c.text,bm25(fts,6.0,1.0) s from fts join chunks c on c.id=fts.rowid "
        "where fts match ? order by s limit ?", (fq, k)).fetchall()


def cap(t, n, q=""):
    """cut to n chars; with a question: window of lines around the densest query-term lines."""
    if len(t) <= n:
        return t
    terms = [x.strip('"').lower() for x in fts_query(q).split(" OR ")] if q else []
    lines = t.split("\n")
    if terms:
        sc = [sum(1 for w in terms if w in l.lower()) for l in lines]
        # best window start: line index maximising score sum over a n-char window
        best, bi = -1, 0
        for i in range(len(lines)):
            tot, size, j = 0, 0, i
            while j < len(lines) and size + len(lines[j]) + 1 <= n:
                tot += sc[j]; size += len(lines[j]) + 1; j += 1
            if tot > best:
                best, bi = tot, i
        out, size, j = [], 0, bi
        while j < len(lines) and size + len(lines[j]) + 1 <= n:
            out.append(lines[j]); size += len(lines[j]) + 1; j += 1
        pre = "[...]\n" if bi > 0 else ""
        return pre + "\n".join(out) + ("\n[...cut, use: section FILE \"Heading\"]" if j < len(lines) else "")
    return t[:n].rstrip() + "\n[...cut, use: section FILE \"Heading\"]"


def ready(a):
    """Open the index for a search, allowing a read-only copy in restricted environments."""
    usage = _KL.load("smk_index_use", os.path.join(os.path.dirname(__file__), "index_use.py"), shared=True)
    return usage.query_connection(db_path(), connect, refresh_index, a)


def refresh_index(a, c):
    """Run a quiet incremental index when the last one is older than FRESH_SECONDS.

    The refresh reuses the root and globs of the last explicit `index`, so a custom --glob set is kept. It is skipped with
    `--no-index` and while the db was never built; a refresh that fails (locked db, missing root) is reported on stderr and
    the query runs on the existing index.
    """
    c.execute("create table if not exists meta(k text primary key, v text)")
    meta = dict(c.execute("select k, v from meta").fetchall())
    built = c.execute("select count(*) from files").fetchone()[0] > 0
    if built and time.time() - float(meta.get("last_index") or 0) > FRESH_SECONDS:
        root = meta.get("root") or PROJECT
        if os.path.isdir(root) and not _registry().is_home_or_parent(root):
            args = argparse.Namespace(root=root, glob=json.loads(meta["globs"]) if meta.get("globs") else None)
            cmd_index(args, quiet=True)
            a.index_metrics = args.index_metrics


def _helper_module():
    """Return helper_llm.py next to this script (loaded without writing bytecode), or None when it is missing or broken."""
    import importlib.util
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = _KL.spec("session_master_helper_llm", os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper_llm.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None
    finally:
        sys.dont_write_bytecode = prev


def helper_rerank(rows, question, k, use):
    """Return the best K of ROWS reranked by the optional helper LLM, or the first K in keyword order.

    USE is True (--helper: rerank even with helper_llm.search off), False (--no-helper) or None (the configuration decides). The
    helper is only loaded when "helper_llm" is configured or switched on by env; a short note on stderr says what happened.
    """
    if use is False or len(rows) < 2 or not (_CONF.get("helper_llm") or os.environ.get("SESSION_MASTER_HELPER_LLM")):
        return rows[:k]
    H = _helper_module()
    if H is None:
        return rows[:k]
    cfg = H.helper_config(_CONF, STATE)
    if use:
        cfg["search"] = True
    if H.search_mode(cfg) is None:
        return rows[:k]
    order, note = H.rerank(cfg, STATE, question, [H.doc_chunk_text(r[3], r[4]) for r in rows], tool="doc-search")
    if note:
        print("(" + note + ")", file=sys.stderr)
    return [rows[i] for i in order][:k] if order else rows[:k]


def helper_pool(k, use):
    """Return how many keyword results to fetch: K, or the helper's rerank_top_n when reranking may happen."""
    if use is False or not (_CONF.get("helper_llm") or os.environ.get("SESSION_MASTER_HELPER_LLM")):
        return k
    raw = _CONF.get("helper_llm")
    n = raw.get("rerank_top_n", 12) if isinstance(raw, dict) else 12
    return max(k, n if isinstance(n, int) and 2 <= n <= 100 else 12)


def cmd_q(a, c=None):
    """Print the sections best matching a.question (BM25, optionally reranked by the helper LLM); return the count."""
    c = c or ready(a)
    rows = helper_rerank(search(c, a.question, helper_pool(a.k, a.helper)), a.question, a.k, a.helper)
    if not rows:
        print("no match (run `index`?)")
    for path, l1, l2, head, txt, s in rows:
        print(f"## {head}  [{path}:{l1}-{l2}]")
        print(cap(txt, a.cap, a.question))
        print()
    return len(rows)


def cmd_section(a, c=None):
    """`section FILE HEADING`: print one section of a document (capped); returns the number of chunks printed."""
    c = c or ready(a)
    name = a.file.replace(os.sep, "/")	# the index holds "/" paths on every OS
    sql = "select path,l1,l2,heading,text from chunks where (path=? or path like ?) and lower(heading) %s lower(?) order by l1"
    rows = c.execute(sql % "=", (name, "%/" + name, a.heading)).fetchall()  # exact section path first, then substring
    if not rows:
        rows = c.execute(sql % "like", (name, "%/" + name, "%" + a.heading + "%")).fetchall()
    if not rows:
        print("no such section; try `toc FILE`")
        return 0
    first = rows[0][3]
    out = [r for r in rows if r[3] == first]
    print(f"## {first}  [{out[0][0]}:{out[0][1]}-{out[-1][2]}]")
    print(cap("\n".join(r[4] for r in out), a.cap))
    return len(out)


def cmd_toc(a, c=None):
    """`toc FILE`: print the headings of a document with their line ranges and sizes; returns the heading count."""
    c = c or ready(a)
    name = a.file.replace(os.sep, "/")
    rows = c.execute("select heading, min(l1), max(l2), sum(length(text)) from chunks where (path=? or path like ?) group by heading order by min(l1)",
                     (name, "%/" + name)).fetchall()
    for h, l1, l2, n in rows:
        print(f"{l1:>6}-{l2:<6} {n:>7}B  {h}")
    return len(rows)


def cmd_stats(a, c=None):
    """`stats`: print the index path, size, file count and chunk count."""
    c = c or ready(a)
    print(db_path(), os.path.getsize(db_path()) // 1024, "KB",
          c.execute("select count(*) from files").fetchone()[0], "files",
          c.execute("select count(*) from chunks").fetchone()[0], "chunks")


def _record_sqlite_metric(op, ms, ok=True, result_count=None, index_metrics=None):
    """Record timing and counts only; never persist the search text or returned documentation (nothing with SMK_SEARCH_NO_METRICS set)."""
    if os.environ.get("SMK_SEARCH_NO_METRICS"):
        return
    try:
        os.makedirs(STATE, exist_ok=True)
        mp = os.path.join(STATE, "sqlite-metrics.jsonl")
        try:
            rel = PC.posix_path(os.path.relpath(db_path(), STATE))
            if rel.startswith(".."):
                rel = os.path.basename(db_path())
        except Exception:
            rel = "rag/docs.sqlite"
        rec = {"ts": round(time.time(), 3), "db": rel, "tool": "doc-search", "op": str(op), "ms": round(float(ms), 3), "ok": bool(ok)}
        if PROJECTS:
            rec["project_id"] = PROJECTS.current()
        if os.environ.get("SESSION_MASTER_SEARCH_VIA"):
            rec["via"] = os.environ["SESSION_MASTER_SEARCH_VIA"][:16]
        if index_metrics is not None:
            rec["index"] = index_metrics
        if result_count is not None:
            rec["result_count"] = max(0, int(result_count))
        sf = PC.state_files()
        with sf.locked(mp, sf.HOOK_WAIT):  # parallel writers lose no line (Windows appends are not atomic)
            with open(mp, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            if os.path.getsize(mp) > 262144:
                with open(mp, encoding="utf-8", errors="replace") as f:
                    tail = f.readlines()[-1000:]
                tmp = "%s.%d.tmp" % (mp, os.getpid())
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(tail)
                PC.replace_atomic(tmp, mp)
    except Exception:
        pass


def parse_args(argv=None):
    """Resolve the command, arguments and defaults shared by CLI and dashboard searches."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("index"); p.add_argument("--root", default=PROJECT); p.add_argument("--glob", action="append"); p.add_argument("--default-globs", action="store_true"); p.add_argument("--force-root", action="store_true"); p.set_defaults(f=cmd_index)
    p = sp.add_parser("q"); p.add_argument("question"); p.add_argument("-k", type=int, default=3); p.add_argument("--cap", type=int, default=1500)
    p.add_argument("--helper", dest="helper", action="store_true", default=None, help="rerank with the helper LLM (helper_llm.enabled must be on)")
    p.add_argument("--no-helper", dest="helper", action="store_false", help="keyword order only"); p.set_defaults(f=cmd_q)
    p = sp.add_parser("section"); p.add_argument("file"); p.add_argument("heading"); p.add_argument("--cap", type=int, default=6000); p.set_defaults(f=cmd_section)
    p = sp.add_parser("toc"); p.add_argument("file"); p.set_defaults(f=cmd_toc)
    p = sp.add_parser("stats"); p.set_defaults(f=cmd_stats)
    for name in ("q", "section", "toc"):
        sp.choices[name].add_argument("--no-index", action="store_true", help="skip the automatic quick index before the query")
    return ap.parse_args(argv)


def main():
    """Parse the command line, run the subcommand and record its timing in sqlite-metrics.jsonl."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    a = parse_args()
    t0 = time.perf_counter()
    ok = False
    result_count = None
    try:
        # Search commands return only a count so telemetry measures yield without storing query or result text.
        if a.cmd == "index":
            result_count = a.f(a)
        else:
            from contextlib import closing
            with closing(ready(a)) as c:
                result_count = a.f(a, c)
        ok = True
    finally:
        _record_sqlite_metric(a.cmd, (time.perf_counter() - t0) * 1000.0, ok=ok,
                              result_count=result_count, index_metrics=getattr(a, "index_metrics", None))
    if a.cmd in ("q", "section", "toc") and not result_count:
        sys.exit(1)  # nothing found


if __name__ == "__main__":
    main()

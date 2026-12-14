#!/usr/bin/env python3
"""doc-search: section retrieval over markdown docs (SQLite FTS5, BM25, stdlib only, no server).

Replaces whole-doc Reads: returns only the top matching sections.
Part of the session-master kit 9.1.0. Generic: the root is the project folder ($SESSION_MASTER_PROJECT_DIR / $CLAUDE_PROJECT_DIR / $GEMINI_PROJECT_DIR / $CODEX_PROJECT_DIR, else the nearest folder with .git or
.claude above the current directory); works in any repo.

  doc-search.py index [--root DIR] [--glob PAT ...]      incremental by mtime (default root: the project)
  doc-search.py q "question" [-k 3] [--cap 1500]          top sections (heading path, file:lines, text)
  doc-search.py section FILE "Heading" [--cap N]          one section (heading substring, case-insensitive)
  doc-search.py toc FILE                                  headings with line numbers and sizes
  doc-search.py stats                                     db path, size, chunk count

Default indexed files: AGENTS.md, CLAUDE.md, README.md, docs/**/*.md except docs/agent-status/ and the questions/tasks files.
Configure in <project>/session-master-kit/session-master.json (or .claude/session-master.json): "doc_search": {"globs": ["docs/**/*.md", "AGENTS.md"], "exclude": ["docs/agent-status/"]}
(--glob on the command line overrides the globs). The root is also searched when `q`/`section` run from a sub folder.
DB: <state dir>/rag/docs.sqlite; state dir = $SESSION_MASTER_DIR / $CLAUDE_MASTER_DIR / $GEMINI_MASTER_DIR / $CODEX_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder
name> (the kit's state dir).
Run with `python3 -I`.
"""
import argparse, glob, json, os, re, sqlite3, sys, time

CHUNK = 1500  # soft split size for long sections (bytes)
STOP = set("a an and are as at be by do does for from how i in is it of on or the to what when where which who why with my we our you your can should this that there into use using need".split())


def _env_first(names):
    """10.8.1: first non-empty env var of NAMES (same order as providers.env_project_dir / env_state_dir)."""
    for k in names:
        v = os.environ.get(k)
        if v:
            return v
    return None


PROJECT_ENV = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR")
STATE_ENV = ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR")


def find_project():
    """Return the project root: the configured project directory, else the nearest parent holding `.git` or `.claude`, else the cwd."""
    p = _env_first(PROJECT_ENV)
    if p:
        return os.path.abspath(p)
    d = os.getcwd()
    while d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, ".git")) or os.path.isdir(os.path.join(d, ".claude")):	# .git is a FILE in a worktree
            return d
        d = os.path.dirname(d)
    return os.getcwd()


def main_repo(root):
    """9.4.0: a git worktree (`.git` file "gitdir: <main>/.git/worktrees/<name>") maps to its main checkout (shared index)."""
    try:
        with open(os.path.join(root, ".git"), encoding="utf-8") as f:
            g = f.read().strip()
        if g.startswith("gitdir:"):
            gd = os.path.normpath(os.path.join(root, g[7:].strip()))
            parts = gd.replace("\\", "/").split("/.git/worktrees/")
            if len(parts) == 2:
                return os.path.normpath(parts[0])
    except OSError:
        pass
    return root


PROJECT = main_repo(find_project())	# 9.4.0: worktree agents index and search the main checkout's shared index
def _load_kit_config(project, kit_dir):
    """Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers.py next to this script."""
    import importlib.util
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.load_config(project, kit_dir)
    except Exception:
        return {}
    finally:
        sys.dont_write_bytecode = prev

_CONF = _load_kit_config(PROJECT, os.path.join(PROJECT, "session-master-kit"))	# the kit folder's file wins over the older .claude/ location
STATE = _env_first(STATE_ENV) or (os.path.join(PROJECT, os.path.expanduser(_CONF["state_dir"])) if _CONF.get("state_dir") else
                                                 os.path.expanduser("~/.cache/claude-master/" + os.path.basename(PROJECT)))
RAG_DIR = os.environ.get("CLAUDE_RAG_DIR") or os.path.join(STATE, "rag")	# 9.4.0: ONE index shared by the master and every agent
CFG = _CONF.get("doc_search", {}) if isinstance(_CONF.get("doc_search", {}), dict) else {}
DEFAULT_GLOBS = CFG.get("globs", ["AGENTS.md", "CLAUDE.md", "README.md", "docs/**/*.md"])
EXCLUDE = tuple(CFG.get("exclude", ["docs/agent-status/", "docs/open-questions.md", "docs/open-tasks.md"]))  # status files, master-only logs: noise


def db_path():
    d = RAG_DIR
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "docs.sqlite")


def connect():
    c = sqlite3.connect(db_path(), timeout=30)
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
    seen = set()
    for g in globs:
        for p in glob.glob(os.path.join(root, g), recursive=True):
            rel = os.path.relpath(p, root)
            if os.path.isfile(p) and not rel.replace(os.sep, "/").startswith(EXCLUDE):
                seen.add(rel)
    return sorted(seen)


def cmd_index(a):
    root = os.path.abspath(a.root)
    c = connect()
    # 9.4.0: the shared index belongs to one root; indexing another folder into it would drop every doc of the project
    c.execute("create table if not exists meta(k text primary key, v text)")
    had = c.execute("select v from meta where k='root'").fetchone()
    if had and os.path.normcase(os.path.realpath(had[0])) != os.path.normcase(os.path.realpath(root)) and not getattr(a, "force_root", False):
        print(f"refused: the shared index {db_path()} belongs to {had[0]}, not {root}. Index that project, set CLAUDE_RAG_DIR "
              f"for a separate index, or pass --force-root to replace it.", file=sys.stderr)
        sys.exit(2)
    files = find_files(root, a.glob or DEFAULT_GLOBS)
    t0 = time.time()
    known = {r[0]: r[1] for r in c.execute("select path, mtime from files")}
    n_new = n_chunks = 0
    reused = 0
    for rel in files:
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
    removed = set(known) - set(files)
    for rel in removed:
        drop(c, rel)
        c.execute("delete from files where path=?", (rel,))
    c.execute("create table if not exists meta(k text primary key, v text)")
    c.execute("insert or replace into meta values('root', ?)", (root,))
    c.commit()
    a.index_metrics = {"reused": reused, "changed": n_new, "removed": len(removed)}
    tot = c.execute("select count(*) from chunks").fetchone()[0]
    print(f"indexed {n_new}/{len(files)} files changed, +{n_chunks} chunks, total {tot} chunks, {time.time()-t0:.2f}s, db {os.path.getsize(db_path())//1024} KB")


def drop(c, rel):
    for (i, h, t) in c.execute("select id, heading, text from chunks where path=?", (rel,)).fetchall():
        c.execute("insert into fts(fts,rowid,heading,text) values('delete',?,?,?)", (i, h, t))
    c.execute("delete from chunks where path=?", (rel,))


def fts_query(q):
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9_\-\.]*[A-Za-z0-9]|[A-Za-z0-9]", q)
    terms = []
    for w in words:
        parts = re.split(r"[_\-\.]", w)
        for p in parts:
            if p and p.lower() not in STOP and (len(p) > 1) and p.lower() not in terms:
                terms.append(p.lower())
    return " OR ".join('"%s"' % t for t in terms)


def search(c, q, k):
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


def ensure_index(a):
    """first use: build the index (and refresh it, 0.01 s when nothing changed) so q/section/toc never answer from an empty db."""
    class A: root = PROJECT; glob = None
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        args = A()
        cmd_index(args)
        a.index_metrics = args.index_metrics


def cmd_q(a):
    ensure_index(a)
    c = connect()
    rows = search(c, a.question, a.k)
    if not rows:
        print("no match (run `index`?)")
    for path, l1, l2, head, txt, s in rows:
        print(f"## {head}  [{path}:{l1}-{l2}]")
        print(cap(txt, a.cap, a.question))
        print()
    return len(rows)


def cmd_section(a):
    ensure_index(a)
    c = connect()
    rows = c.execute("select path,l1,l2,heading,text from chunks where path like ? and lower(heading) like ? order by l1",
                     ("%" + a.file, "%" + a.heading.lower() + "%")).fetchall()
    if not rows:
        print("no such section; try `toc FILE`")
        return 0
    first = rows[0][3]
    out = [r for r in rows if r[3] == first]
    print(f"## {first}  [{out[0][0]}:{out[0][1]}-{out[-1][2]}]")
    print(cap("\n".join(r[4] for r in out), a.cap))
    return len(out)


def cmd_toc(a):
    ensure_index(a)
    c = connect()
    rows = c.execute("select heading, min(l1), max(l2), sum(length(text)) from chunks where path like ? group by heading order by min(l1)",
                     ("%" + a.file,)).fetchall()
    for h, l1, l2, n in rows:
        print(f"{l1:>6}-{l2:<6} {n:>7}B  {h}")
    return len(rows)


def cmd_stats(a):
    c = connect()
    print(db_path(), os.path.getsize(db_path()) // 1024, "KB",
          c.execute("select count(*) from files").fetchone()[0], "files",
          c.execute("select count(*) from chunks").fetchone()[0], "chunks")


def _record_sqlite_metric(op, ms, ok=True, result_count=None, index_metrics=None):
    """Record timing and counts only; never persist the search text or returned documentation."""
    try:
        os.makedirs(STATE, exist_ok=True)
        mp = os.path.join(STATE, "sqlite-metrics.jsonl")
        try:
            rel = os.path.relpath(db_path(), STATE).replace("\\", "/")
            if rel.startswith(".."):
                rel = os.path.basename(db_path())
        except Exception:
            rel = "rag/docs.sqlite"
        rec = {"ts": round(time.time(), 3), "db": rel, "tool": "doc-search", "op": str(op), "ms": round(float(ms), 3), "ok": bool(ok)}
        if index_metrics is not None:
            rec["index"] = index_metrics
        if result_count is not None:
            rec["result_count"] = max(0, int(result_count))
        with open(mp, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        if os.path.getsize(mp) > 262144:
            with open(mp, encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-1000:]
            with open(mp, "w", encoding="utf-8") as f:
                f.writelines(tail)
    except Exception:
        pass


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("index"); p.add_argument("--root", default=PROJECT); p.add_argument("--glob", action="append"); p.add_argument("--force-root", action="store_true"); p.set_defaults(f=cmd_index)
    p = sp.add_parser("q"); p.add_argument("question"); p.add_argument("-k", type=int, default=3); p.add_argument("--cap", type=int, default=1500); p.set_defaults(f=cmd_q)
    p = sp.add_parser("section"); p.add_argument("file"); p.add_argument("heading"); p.add_argument("--cap", type=int, default=6000); p.set_defaults(f=cmd_section)
    p = sp.add_parser("toc"); p.add_argument("file"); p.set_defaults(f=cmd_toc)
    p = sp.add_parser("stats"); p.set_defaults(f=cmd_stats)
    a = ap.parse_args()
    t0 = time.perf_counter()
    ok = False
    result_count = None
    try:
        # Search commands return only a count so telemetry measures yield without storing query or result text.
        result_count = a.f(a)
        ok = True
    finally:
        _record_sqlite_metric(a.cmd, (time.perf_counter() - t0) * 1000.0, ok=ok,
                              result_count=result_count, index_metrics=getattr(a, "index_metrics", None))


if __name__ == "__main__":
    main()

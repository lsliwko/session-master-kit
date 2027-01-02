#!/usr/bin/env python3
"""doc-search: section retrieval over markdown docs (SQLite FTS5, BM25, stdlib only, no server).

Returns the top matching documentation sections. For source definitions and references, use code-search.py show NAME or refs NAME.
Root: --root, else $SESSION_MASTER_PROJECT_DIR or a provider alias, else the nearest directory with .git or a project-local provider folder, else the current directory.
Indexing the home directory or one of its ancestors requires --force-root.

  doc-search.py index [--root DIR] [--glob PAT ...]      incremental by timestamp, size and content (--default-globs restores the configured globs)
  doc-search.py q "question" [-k 3] [--cap 1500] [--hybrid|--no-hybrid]   top sections (heading path, file:lines, text)

  doc-search.py section FILE "Heading" [--cap N]          one section (heading substring, case-insensitive)
  doc-search.py toc FILE [-n 100]                         headings with line numbers and sizes
  doc-search.py tool TEXT [-k 8]                          find a tool by purpose
  doc-search.py usage PATH [-n 8]                         tool header and documented examples
  doc-search.py local ADAPTER TEXT [-k 10]                project-defined records
  doc-search.py stats                                     db path, size, chunk count
  doc-search.py keywords [--check] [--changed] [--project KEY|all] [PATH...]
                                                          .md and .txt files of docs/ without a good `Keywords:` line, as
                                                          path:line: warning: text (--check: exit 1 when one is listed;
                                                          --changed: only those changed in the last day or since the last check)
  doc-search.py vectors export PROJECT FILE               the cached vectors of one project's docs and code, for another computer
  doc-search.py vectors import FILE                       add the vectors of such a file (project key without a list: home)

q/section/toc first run a quiet incremental index when the last index is older than 15 s (~0.3 s; same root and globs as the
last explicit `index`); `--no-index` skips it. A db that was never built is not built automatically: run `index` once.

Default indexed files: AGENTS.md, CLAUDE.md, README.md, docs/**/*.md except docs/agent-status/ and the questions/tasks files.
Configure in <project>/session-master-kit/session-master-config.json (or .claude/session-master-config.json): "doc_search": {"globs": ["docs/**/*.md", "AGENTS.md"], "exclude": ["docs/agent-status/"]}
(--glob on the command line overrides the globs). The root is also searched when `q`/`section` run from a sub folder.
By default `q` uses keywords only (BM25), for speed: 0.10 s per search instead of 0.36 s, measured on a real project.
--hybrid adds cached local Ollama matches to one search when available. Set semantic_docs to true in general_settings to
embed docs in the background and add the matches to every search; --no-hybrid then gives BM25 alone.
To compare the top three hybrid and keyword results, request six with --hybrid -k 6. If a section helped, you can run the
printed command once with its result number, e.g. useful TOKEN 5 for the fifth section.
DB: .smk/db/docs.sqlite of the project, else <state dir>/rag/docs.sqlite; state dir = $SESSION_MASTER_DIR / $CLAUDE_MASTER_DIR / $GEMINI_MASTER_DIR / $CODEX_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder
name> (the kit's state dir).
Run with `python3 -I`.
"""
import argparse, glob, json, os, re, sqlite3, sys, time

from smk.base.errors import KitError
from smk import readers as READERS
from smk.base import platform_compat as PC
from smk.project import folders
from smk.search import catalog, copy_index, ignored, moved, paths, queries
try:
    import smk_kit_loader as _KL
except ImportError:
    import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DOCUMENT = READERS.get_reader("markdown")
FRESH_SECONDS = 15  # q/section/toc run a quiet incremental index first when the last index is older than this (--no-index skips)
STOP = set("a an and are as at be by do does for from how i in is it of on or the to what when where which who why with my we our you your can should this that there into use using need".split())


_PROVIDERS_MODULE = []


def _registry():
    """Return the providers registry (providers/__init__.py in the kit folder), executed once per process and reused."""
    if not _PROVIDERS_MODULE:
        _PROVIDERS_MODULE.append(_KL.providers(KIT_DIR))
    return _PROVIDERS_MODULE[0]


PROJECTS = _registry().project_registry(KIT_DIR)


def find_project():
    """Return the project root using the shared provider registry."""
    return PROJECTS.folder(PROJECTS.current()) if PROJECTS else _registry().find_project()


COPY = copy_index.target(find_project, KIT_DIR, PROJECTS, sys.argv if __name__ == "__main__" else None)	# SESSION_MASTER_SEARCH_COPY: index and search an agent's working copy
if __name__ == "__main__" and sys.argv[1:2] == ["keywords"]:	# opens no index; its own --project: `all` must exit 1 for any project
    from smk import project as smk_project
    from smk.search import doc_keywords
    record = smk_project.make(KIT_DIR)
    state = PROJECTS.state if PROJECTS else _registry().state_dir(record.path, record.config)
    raise KitError(code=doc_keywords.cli(sys.argv[2:], record, state))
if PROJECTS and __name__ == "__main__" and not COPY:
    PROJECTS.search_cli(os.path.join(KIT_DIR, "doc-search.py"), sys.argv)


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


PROJECT = COPY.main if COPY else main_repo(find_project())	# 9.4.0: worktree agents index and search the main checkout's shared index


def _load_kit_config(project, kit_dir):
    """Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py in the kit folder.

    The providers module is executed once per process and reused."""
    try:
        return _registry().load_config(project, kit_dir)
    except Exception:
        return {}

_CONF = PROJECTS.search_config(PROJECTS.current()) if PROJECTS else _load_kit_config(PROJECT, os.path.join(PROJECT, "session-master-kit"))	# the kit folder's file wins over the older .claude/ location
STATE = PROJECTS.state if PROJECTS else _registry().state_dir(PROJECT, _CONF)
RAG_DIR = PROJECTS.index(PROJECTS.current()) if PROJECTS else folders.index_folder(PROJECT, STATE)	# 9.4.0: ONE index shared by the master and every agent
CFG = _CONF.get("doc_search", {}) if isinstance(_CONF.get("doc_search", {}), dict) else {}
DEFAULT_GLOBS = CFG.get("globs", _registry().instruction_files() + list(DOCUMENT.GLOBS))
EXCLUDE = tuple(CFG.get("exclude", ["docs/agent-status/", "docs/open-questions.md", "docs/open-tasks.md"]))  # status files, master-only logs: noise
LISTS = None	# pattern of the project's own lists and history copy, left out whatever "exclude" says
if (_CONF.get("tooling") or {}).get("project_history"):
    from smk import project as smk_project
    LISTS = smk_project.folders.list_excludes(PROJECTS.current() if PROJECTS else "home", smk_project.make(KIT_DIR))


_BUILD = None  # T1431: the new database while the index of a moved project is rebuilt


def db_path(project=False):
    """Return the configured documentation index or the shared docs.sqlite and create its parent (in copy mode the copy's own
    index unless PROJECT is true)."""
    if _BUILD and not project:
        return _BUILD
    if COPY and not project:
        return COPY.db("docs")
    key = PROJECTS.current() if PROJECTS else "home"
    path = paths.indexes(PROJECT, _CONF, RAG_DIR, PROJECTS, key)["doc"]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    return path


def connect(timeout=30, force=False):
    """Open the index database (WAL mode) and create its tables on first use; another program's database is refused unless FORCE."""
    c = sqlite3.connect(db_path(), timeout=timeout)
    try:
        have = {r[0] for r in c.execute("select name from sqlite_master")}
        foreign = moved.owner_problem(c, "doc")
        if foreign and not force:  # before WAL mode and the tables: both would change the other program's file
            raise KitError(f"refused: {db_path()} is not this kit's index ({foreign}). Set SESSION_MASTER_RAG_DIR for a separate "
                           f"index, or pass --force-root to replace it.", code=2)
        # 9.4.0: one index shared by the master and all agents: WAL lets searches read while another agent re-indexes
        if not have:
            moved.mark(c, "doc")
        c.execute("pragma journal_mode=wal")
        if not {"files", "chunks", "chunks_path", "fts"} <= have:  # a complete index needs no write lock
            c.execute("begin immediate")  # all or nothing: an interrupted creation leaves an empty database
            for statement in moved.SCHEMA["doc"].split(";"):
                c.execute(statement)
            c.commit()
    except BaseException:
        c.close()	# an open handle stops Windows from moving a damaged file aside
        raise
    return c


def find_files(root, globs):
    """Relative paths of the files under ROOT matching GLOBS, minus the excluded folders and files, sorted."""
    seen = set()
    lead = COPY.lead if COPY else ""
    skipped = ignored.skipper(root, COPY)
    for g in (COPY.rebase(globs) if COPY else globs):
        for p in glob.glob(os.path.join(glob.escape(root), g), recursive=True):
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if not (lead + rel).startswith(EXCLUDE) and not (LISTS and re.search(LISTS, lead + rel)) and folders.TEMP not in rel.split("/") and not skipped(rel) and os.path.isfile(p):	# the disk is asked last: most status files are left out by name
                seen.add(rel)
    return sorted(seen)


def cmd_index(a, quiet=False, paths=None, timeout=30):
    """Index changed documents, optionally restricted to PATHS. Only a full scan advances last_index."""
    root = COPY.folder if COPY else os.path.abspath(a.root)
    if PROJECTS and not COPY and os.path.normcase(os.path.realpath(root)) != os.path.normcase(find_project()):	# the registry folder is lower case on Windows
        raise KitError("index root must match the selected project")
    force_root = getattr(a, "force_root", False)
    if not force_root and _registry().is_home_or_parent(root):
        raise KitError(f"refused: {root} is the home directory or one of its ancestors. Pass --force-root to index it.", code=2)
    moved.require_readable(root)  # T1431
    if paths is None and not force_root and _rebuild_moved(lambda: cmd_index(a, quiet, None, timeout)):  # T1431
        return
    from contextlib import closing
    with closing(connect(timeout=timeout, force=force_root)) as c:
        return _index_files(c, a, root, force_root, quiet, paths)


def parser_sig():
    """Fingerprint the Markdown reader and the code that stores its chunks."""
    package = os.path.join(KIT_DIR, "smk", "readers")
    return catalog.parser_signature(__file__, os.path.join(package, "base.py"), os.path.join(package, "markdown.py"))


def config_sig():
    """Signature of the settings an index was made with; a change rebuilds it."""
    return json.dumps([DEFAULT_GLOBS, EXCLUDE, CFG] + ([LISTS] if LISTS else []), sort_keys=True)


def _index_files(c, a, root, force_root, quiet, paths):
    """Apply a full or partial index update using the caller's open database."""
    # 9.4.0: the shared index belongs to one root; indexing another folder into it would drop every doc of the project
    c.execute("begin immediate")
    c.execute(moved.META)
    meta = dict(c.execute("select k, v from meta"))
    root = os.path.realpath(root)
    had = meta.get("root")
    same_root = had and os.path.normcase(os.path.realpath(had)) == os.path.normcase(root)
    if had and not same_root and not force_root:
        raise KitError(f"refused: the shared index {db_path()} belongs to {had}, not {root}. Index that project, set SESSION_MASTER_RAG_DIR "
              f"for a separate index, or pass --force-root to replace it.", code=2)
    moved.mark(c, "doc")
    stored = json.loads(meta["globs"]) if same_root and meta.get("globs") else None
    custom = a.glob or (None if getattr(a, "default_globs", False) else stored)
    globs = custom or DEFAULT_GLOBS
    sig = config_sig()
    psig = parser_sig()
    rebuild = not same_root or meta.get("config") != sig or meta.get("parser_sig") != psig
    if paths is not None and (rebuild or custom != stored):
        raise ValueError("full scan required after a root, configuration or parser change")
    catalog.ensure_file_stamps(c)
    if rebuild:
        c.execute("insert into fts(fts) values('delete-all')")
        c.execute("delete from chunks")
        c.execute("delete from files")
    files = find_files(root, globs)
    if paths is not None:
        files = [f for f in files if f in paths]
    t0 = time.time()
    known = dict(c.execute("select path, stamp from files"))
    snapshot = catalog.Snapshot(c, getattr(a, "quick", False), rebuild)
    n_new = n_chunks = 0
    reused = 0
    current = set()
    for rel in files:
        current.add(rel)
        p = os.path.join(root, rel)
        try:
            found = os.stat(p)
        except OSError:
            found = None  # gone meanwhile: the open below reports it
        if snapshot.unchanged(rel, found, "", known.get(rel)):
            reused += 1
            continue
        with open(p, encoding="utf-8", errors="replace") as stream:
            stat = os.fstat(stream.fileno())
            text = stream.read()
        stamp = catalog.file_stamp(stat, text.encode())
        if catalog.same_content(known.get(rel), stamp, bool(COPY)):
            snapshot.record(rel, found, "", known.get(rel))
            reused += 1
            continue
        drop(c, rel)
        source = READERS.Source(rel, text)
        for l1, l2, head, txt in DOCUMENT.parse(source).chunks:
            cur = c.execute("insert into chunks(path,l1,l2,heading,text) values(?,?,?,?,?)", (rel, l1, l2, head, txt))
            c.execute("insert into fts(rowid,heading,text) values(?,?,?)", (cur.lastrowid, head, txt))
            n_chunks += 1
        c.execute("insert or replace into files values(?,?,?,?)", (rel, stat.st_mtime, stat.st_size, stamp))
        snapshot.record(rel, found, "", stamp)
        n_new += 1
    removed = set(known) - current
    if paths is not None:
        removed.intersection_update(paths)
    if custom:	# a narrower --glob must not drop the other indexed files: remove only files that are gone from disk
        skipped = ignored.skipper(root, COPY)	# .smk-ignore counts for every choice of files
        removed = {rel for rel in removed if rel != rel.replace(os.sep, "/") or skipped(rel)
                   or not os.path.exists(os.path.join(root, rel))}
    for rel in removed:
        drop(c, rel)
        c.execute("delete from files where path=?", (rel,))
    c.execute("insert or replace into meta values('root', ?)", (root,))
    c.execute("insert or replace into meta values('config', ?)", (sig,))
    c.execute("insert or replace into meta values('parser_sig', ?)", (psig,))
    if paths is None:
        c.execute("insert or replace into meta values('last_index', ?)", (str(time.time()),))
    if custom:  # an explicit --glob set is remembered for the automatic refresh; without one the configured defaults apply
        c.execute("insert or replace into meta values('globs', ?)", (json.dumps(globs),))
    else:
        c.execute("delete from meta where k='globs'")
    a.index_metrics = {"reused": reused, "changed": n_new, "removed": len(removed)}
    catalog.update(c, root, PROJECTS.current() if PROJECTS else "home", catalog.settings(CFG, True),
                   paths, a.index_metrics, snapshot, COPY)
    snapshot.finish(paths is None)
    c.commit()
    tot = c.execute("select count(*) from chunks").fetchone()[0]
    if quiet:
        return
    print(f"indexed {n_new}/{len(files)} files changed, +{n_chunks} chunks, total {tot} chunks, {PC.format_seconds(time.time()-t0)}, db {os.path.getsize(db_path())//1024} KB")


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


def copy_prepare():
    """Copy mode, first use: seed the copy index from the project's index, then index the copy."""
    if copy_index.built(COPY.db("docs")):
        return
    with PC.state_files().locked(COPY.db("docs") + ".seed", 300):	# one first call makes the index, others wait for it
        if not copy_index.built(COPY.db("docs")):
            _copy_first()


def _copy_first():
    """Take the project's index over into the copy and index what differs."""
    t0 = time.time()
    from contextlib import closing
    with closing(connect()):
        pass
    taken = copy_index.seed(COPY, "docs", db_path(True), COPY.db("docs"),
                            lambda meta: meta.get("parser_sig") == parser_sig() and meta.get("config") == config_sig())
    args = argparse.Namespace(root=COPY.folder, glob=None)
    cmd_index(args, quiet=True)
    print(f"copy index {COPY.folder}: {taken} files from the project index, {args.index_metrics['changed']} read, "
          f"{PC.format_seconds(time.time() - t0)}", file=sys.stderr)


def _rebuild_moved(build, refusal=None):
    """T1431: replace the index of a project whose folder changed, by BUILD() into a new database (see moved.rebuild)."""
    if not PROJECTS or COPY or _BUILD:
        return False
    if moved.foreign(db_path(), lambda c: moved.owner_problem(c, "doc")):
        refusal = refusal or "not this kit's index"

    def into(new):
        global _BUILD
        _BUILD = new
        try:
            build()
        finally:
            _BUILD = None
    return moved.rebuild(PROJECTS, lambda: _registry().project_registry(KIT_DIR), db_path(), into, refusal)


def ready(a):
    """Open the index for a search, allowing a read-only copy in restricted environments."""
    if COPY:
        copy_prepare()
    if PROJECTS and getattr(a, "cmd", None) != "stats":  # T1431: never answer from another folder's index
        args = argparse.Namespace(root=PROJECTS.folder(PROJECTS.current()), glob=None)
        _rebuild_moved(lambda: cmd_index(args, quiet=True), "--no-index" if getattr(a, "no_index", False) else None)
    from smk.search import index_use
    usage = sys.modules.setdefault("smk_index_use", index_use)
    c = usage.query_connection(db_path(), connect, refresh_index, a)
    if c is not None and PROJECTS and not COPY and getattr(a, "cmd", None) != "stats":
        moved.pin(PROJECTS, c)  # checked and read in one snapshot: a rebuild after this is not seen
    return c


def refresh_index(a, c):
    """Run a quiet incremental index when the last one is older than FRESH_SECONDS.

    The refresh reuses the root and globs of the last explicit `index`, so a custom --glob set is kept. It is skipped with
    `--no-index` and while the db was never built; a refresh that fails (locked db, missing root) is reported on stderr and
    the query runs on the existing index.
    """
    c.execute(moved.META)
    meta = dict(c.execute("select k, v from meta").fetchall())
    built = "last_index" in meta or "catalog" in meta or c.execute("select 1 from files limit 1").fetchone()
    if built and time.time() - float(meta.get("last_index") or 0) > FRESH_SECONDS:
        root = meta.get("root") or PROJECT
        if os.path.isdir(root) and not _registry().is_home_or_parent(root):
            args = argparse.Namespace(root=root, glob=None, quick=True)
            cmd_index(args, quiet=True)
            a.index_metrics = args.index_metrics


def cmd_q(a, c=None):
    """Print matching sections and return their count for CLI, MCP and REST callers."""
    c = c or ready(a)
    keyword = search(c, a.question, a.k)
    rows = keyword[:a.k]
    if a.hybrid is not False:
        from smk.search import doc_hybrid
        home = PROJECTS.folder("home") if PROJECTS else PROJECT
        rows = doc_hybrid.rank(c, a.question, a.k, keyword, project=home, config=_CONF, state=STATE, force=bool(a.hybrid))[1]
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
    # Match the few file paths first, so the chunks come from the path index instead of a scan of every chunk
    sql = ("select path,l1,l2,heading,text from chunks where path in (select path from files where %s) "
           "and lower(heading) %s lower(?) %s order by path, l1, id")
    literal = lambda text: text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = []
    # The file with exactly this path goes before files which only end so; in each the exact section path, then a part of it
    for where, path in (("path=?", name), ("path like ? escape '\\'", "%/" + literal(name))):
        rows = (c.execute(sql % (where, "=", ""), (path, a.heading)).fetchall()
                or c.execute(sql % (where, "like", "escape '\\'"), (path, "%" + literal(a.heading) + "%")).fetchall())
        if rows:
            break
    if not rows:
        print("no such section; try `toc FILE`")
        return 0
    first = rows[0][3]
    out = [r for r in rows if r[3] == first and r[0] == rows[0][0]]  # one file only, the others are named
    others = sorted({r[0] for r in rows if r[3] == first} - {rows[0][0]})
    print(f"## {first}  [{out[0][0]}:{out[0][1]}-{out[-1][2]}]")
    print(cap("\n".join(r[4] for r in out), a.cap))
    if others:
        print("same section in: " + ", ".join(others[:10]))
    return len(out)


def cmd_toc(a, c=None):
    """`toc FILE`: print the headings of a document with their line ranges and sizes; returns the heading count."""
    c = c or ready(a)
    name = a.query
    rows = c.execute("select path, heading, min(l1), max(l2), sum(length(text)) from chunks "
                     "where path=? or substr(path,-length(?)-1)='/' || ? group by path,heading order by path,min(l1) limit ?",
                     (name, name, name, a.n)).fetchall()
    for _, h, l1, l2, n in rows:
        print(f"{l1:>6}-{l2:<6} {n:>7}B  {h[:512]}")
    return len(rows)


def cmd_catalog(a, c):
    """Search the selected project's configured sources."""
    return catalog.search(a, c, COPY.folder if COPY else PROJECT, PROJECTS.current() if PROJECTS else "home", catalog.settings(CFG, True))


def cmd_stats(a, c=None):
    """`stats`: print the index path, size, file count and chunk count."""
    c = c or ready(a)
    print(db_path(), os.path.getsize(db_path()) // 1024, "KB",
          c.execute("select count(*) from files").fetchone()[0], "files",
          c.execute("select count(*) from chunks").fetchone()[0], "chunks")


def cmd_vectors(a):
    """`vectors export|import`: move cached vectors between computers (see vector_share); returns the number of vectors."""
    from smk.search import vector_share
    if COPY:
        raise KitError("vectors belong to a project, not to a working copy: unset SESSION_MASTER_SEARCH_COPY", code=2)
    home = PROJECTS.folder("home") if PROJECTS else PROJECT
    return vector_share.command(a, project=home, config=PROJECTS.search_config("home") if PROJECTS else _CONF,
                                state=STATE, rag=RAG_DIR, projects=PROJECTS)


def _record_sqlite_metric(op, ms, ok=True, result_count=None, index_metrics=None):
    """Record timing, counts and the agent job only; never persist the search text or returned documentation (nothing with SMK_SEARCH_NO_METRICS set)."""
    if os.environ.get("SMK_SEARCH_NO_METRICS"):
        return
    try:
        os.makedirs(STATE, exist_ok=True)
        mp = os.path.join(STATE, "sqlite-metrics.jsonl")
        rel = paths.metric_name(db_path(), STATE, "doc", RAG_DIR)
        rec = {"ts": round(time.time(), 3), "db": rel, "tool": "doc-search", "op": str(op), "ms": round(float(ms), 3), "ok": bool(ok)}
        if PROJECTS:
            rec["project_id"] = PROJECTS.current()
        if os.environ.get("SMK_AGENT_JOB"):
            rec["agent"] = os.environ["SMK_AGENT_JOB"][:120]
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
            PC.trim_jsonl_by_kind(mp)
    except Exception:
        pass


def parse_args(argv=None):
    """Resolve the command, arguments and defaults shared by CLI and MCP searches."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("index"); p.add_argument("--root", default=PROJECT); p.add_argument("--glob", action="append"); p.add_argument("--default-globs", action="store_true"); p.add_argument("--force-root", action="store_true"); p.add_argument("--quick", action="store_true", help=argparse.SUPPRESS); p.set_defaults(f=cmd_index)
    p = sp.add_parser("q"); p.add_argument("question"); p.add_argument("-k", type=int, default=3); p.add_argument("--cap", type=int, default=1500)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--hybrid", dest="hybrid", action="store_true", default=None, help="add cached local semantic matches to this search, also with semantic_docs off")
    mode.add_argument("--no-hybrid", dest="hybrid", action="store_false", help="keyword order only"); p.set_defaults(f=cmd_q)
    p = sp.add_parser("section"); p.add_argument("file"); p.add_argument("heading"); p.add_argument("--cap", type=int, default=6000); p.set_defaults(f=cmd_section)
    queries.add(sp, "toc", cmd_toc, queries.MAX_LIMIT)
    for name, default in (("tool", 8), ("usage", 8), ("local", 10)):
        queries.add(sp, name, cmd_catalog, default)
    p = sp.add_parser("stats"); p.set_defaults(f=cmd_stats)
    ways = sp.add_parser("vectors").add_subparsers(dest="action", required=True)
    p = ways.add_parser("export"); p.add_argument("project"); p.add_argument("file")
    p = ways.add_parser("import"); p.add_argument("file")
    sp.choices["vectors"].set_defaults(f=cmd_vectors)
    for name in queries.QUERY_OPS["docs"]:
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
            if COPY:
                copy_prepare()
            result_count = a.f(a)
        elif a.cmd == "vectors":	# opens no index of its own
            result_count = a.f(a)
        else:
            from contextlib import closing
            with closing(ready(a)) as c:
                result_count = a.f(a, c)
        ok = True
    except sqlite3.OperationalError as ex:
        if a.cmd != "index" or (getattr(ex, "sqlite_errorcode", 0) & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        print("another index is running")
    finally:
        _record_sqlite_metric(a.cmd, (time.perf_counter() - t0) * 1000.0, ok=ok,
                              result_count=result_count, index_metrics=getattr(a, "index_metrics", None))
    if a.cmd in queries.QUERY_OPS["docs"] and not result_count:
        raise KitError(code=1)  # nothing found


if __name__ == "__main__":
    main()
